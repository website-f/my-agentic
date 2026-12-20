# ruff: noqa: E501
"""My Agentic: one Inbox over every email account, and WhatsApp group mentions and chat rules.

The IMAP server, SMTP server, WAHA and the AI are fakes; nothing real is called."""

import json

from datetime import UTC, datetime
from email.message import EmailMessage
from email.parser import BytesParser
from email import policy

import pytest
from sqlalchemy import select

from agentic.channels import deliver, wa_bot, whatsapp
from agentic.core import crypto
from agentic.core.db import SessionLocal
from agentic.mailbox import imap, smtp
from agentic.mailbox.models import WaChatRule
from agentic.models import Channel, ChannelLink, Delivery, Membership

from .conftest import csrf, setup_owner
from .test_agents import llm, temporal  # noqa: F401  (fixtures)


def _mail(subject: str, sender: str, date: str, body: str = "Hello there", attach: bool = False) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"] = sender, "me@example.com", subject, date
    m["Message-ID"] = f"<{subject.replace(' ', '')}@mail.example.com>"
    m.set_content(body)
    if attach:
        m.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="q.pdf")
    return m.as_bytes()


class Box:
    """An IMAP server with INBOX, Sent, Drafts and Trash."""

    def __init__(self) -> None:
        self.boxes = {
            "INBOX": {
                1: (_mail("Old news", "Ali <ali@example.com>", "Mon, 02 Nov 2026 09:00:00 +0800"), ["\\Seen"]),
                2: (_mail("Quote please", "Siti <siti@client.example.com>", "Fri, 20 Nov 2026 10:00:00 +0800", attach=True), []),
            },
            "Sent": {},
            "Drafts": {},
            "Trash": {},
        }
        self.sel = ""
        self.appended: list[tuple[str, bytes, str]] = []

    def folders(self):
        return [
            imap.Folder("INBOX", frozenset()),
            imap.Folder("Sent", frozenset({"\\Sent"})),
            imap.Folder("Drafts", frozenset({"\\Drafts"})),
            imap.Folder("Trash", frozenset({"\\Trash"})),
        ]

    def select(self, name):
        self.sel = name
        return 7, len(self.boxes[name])

    def open_rw(self, name):
        self.sel = name
        return len(self.boxes[name])

    def search_uids(self, query="", unread=False):
        out = []
        for uid, (raw, flags) in self.boxes[self.sel].items():
            if unread and "\\Seen" in flags:
                continue
            if query and query.lower() not in raw.decode().lower():
                continue
            out.append(uid)
        return sorted(out)

    def headers(self, uids):
        out = []
        for u in uids:
            raw, flags = self.boxes[self.sel][u]
            head = raw.split(b"\n\n", 1)[0]
            out.append({"uid": u, "flags": list(flags), "size": len(raw), "attach": b"q.pdf" in raw, "raw": head})
        return out

    def fetch(self, uid):
        return self.boxes[self.sel][uid][0]

    def set_flag(self, uid, flag, on):
        flags = self.boxes[self.sel][uid][1]
        if on and flag not in flags:
            flags.append(flag)
        if not on and flag in flags:
            flags.remove(flag)

    def append(self, folder, message, flags=""):
        self.appended.append((folder, message, flags))

    def move(self, uid, folder):
        self.boxes[folder][uid] = self.boxes[self.sel].pop(uid)

    def close(self):
        pass


@pytest.fixture
def box(monkeypatch):
    b = Box()

    async def opener(cfg):
        return b

    monkeypatch.setattr(imap, "open_box", opener)
    return b


@pytest.fixture
def sent(monkeypatch):
    got: list[dict] = []

    async def fake_send(host, port, security, user, pw, msg):
        got.append({"host": host, "port": port, "security": security, "user": user, "pw": pw, "msg": msg})

    monkeypatch.setattr(smtp, "send", fake_send)
    return got


async def _imap_account(client) -> str:
    r = await client.post(
        "/api/mail-accounts",
        json={"email": "me@example.com", "provider": "cpanel", "host": "mail.example.com", "password": "app-pass-123", "label": "Work"},
        headers=csrf(client),
    )
    assert r.status_code == 201, r.text
    assert r.json()["smtp_host"] == "smtp.example.com"
    assert r.json()["can_send"] is True
    return f"x:{r.json()['id']}"


async def test_inbox_lists_reads_marks_and_replies_over_imap(client, box, sent):
    await setup_owner(client)
    key = await _imap_account(client)

    r = await client.get("/api/inbox/accounts")
    assert r.status_code == 200
    accts = r.json()["accounts"]
    assert [a["key"] for a in accts] == [key]
    assert accts[0]["primary"] is True and accts[0]["label"] == "Work"

    r = await client.get("/api/inbox/messages", params={"account": key})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [m["subject"] for m in items] == ["Quote please", "Old news"]  # newest first
    first = items[0]
    assert first["is_read"] is False and first["has_attachments"] is True
    assert first["from"] == {"name": "Siti", "address": "siti@client.example.com"}

    r = await client.get("/api/inbox/messages", params={"account": key, "unread": True})
    assert [m["subject"] for m in r.json()["items"]] == ["Quote please"]
    r = await client.get("/api/inbox/messages", params={"account": key, "q": "old"})
    assert [m["subject"] for m in r.json()["items"]] == ["Old news"]

    r = await client.get(f"/api/inbox/messages/{first['id']}", params={"account": key})
    assert r.status_code == 200
    full = r.json()
    assert "Hello there" in full["body_text"]
    assert [a["name"] for a in full["attachments"]] == ["q.pdf"]

    r = await client.get(f"/api/inbox/messages/{first['id']}/attachments/0", params={"account": key})
    assert r.status_code == 200 and r.content == b"%PDF-1.4 x"

    r = await client.post(f"/api/inbox/messages/{first['id']}/read", json={"account": key, "read": True}, headers=csrf(client))
    assert r.status_code == 200
    assert "\\Seen" in box.boxes["INBOX"][2][1]

    r = await client.post(
        "/api/inbox/send",
        json={"account": key, "reply_to_id": first["id"], "body": "Here it is."},
        headers=csrf(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["sent"] is True
    (s,) = sent
    assert (s["host"], s["port"], s["security"], s["pw"]) == ("smtp.example.com", 465, "ssl", "app-pass-123")
    msg = s["msg"]
    assert msg["To"] == "siti@client.example.com"
    assert msg["Subject"] == "Re: Quote please"
    assert msg["In-Reply-To"] == "<Quoteplease@mail.example.com>"
    assert "Here it is." in msg.get_body(preferencelist=("plain",)).get_content()
    assert [a[0] for a in box.appended] == ["Sent"]  # a copy in Sent (not Gmail)

    r = await client.post(
        "/api/inbox/send",
        json={"account": key, "to": ["boss@example.com"], "subject": "Plan", "body": "Draft only", "draft": True},
        headers=csrf(client),
    )
    assert r.json()["sent"] is False
    assert box.appended[-1][0] == "Drafts" and "\\Draft" in box.appended[-1][2]
    assert len(sent) == 1

    r = await client.post(f"/api/inbox/messages/{first['id']}/trash", json={"account": key}, headers=csrf(client))
    assert r.status_code == 200 and 2 in box.boxes["Trash"]

    r = await client.get("/api/inbox/messages", params={"account": "all"})
    assert [m["account"] for m in r.json()["items"]] == [key]


async def test_inbox_keys_are_the_owners_only(client, box):
    await setup_owner(client)
    r = await client.get("/api/inbox/messages", params={"account": "x:xm_nothere"})
    assert r.status_code == 404
    r = await client.get("/api/inbox/messages", params={"account": "zz:1"})
    assert r.status_code == 404


async def test_agent_tools_check_read_and_draft(client, box, sent):
    from agentic.agents.inbox_tools import INBOX_TOOLS
    from agentic.agents.tools import TOOLS, ToolContext
    from agentic.models import Agent, Branch, Workspace

    await setup_owner(client)
    key = await _imap_account(client)
    assert TOOLS["inbox_send"].default_mode == "ask" and TOOLS["inbox_draft"].default_mode == "allow"
    by = {t.name: t for t in INBOX_TOOLS}
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        branch = await db.scalar(select(Branch).where(Branch.workspace_id == ws.id))
        assert branch is not None  # setup made the owner's one company
        agent = Agent(workspace_id=ws.id, branch_id=branch.id, name="Aide", role="Assistant", slug="aide")
        db.add(agent)
        await db.commit()
        ctx = ToolContext(db=db, agent=agent, workspace=ws, task=None)
        out = await by["inbox_check"].handler(ctx, {})
        assert "Quote please" in out and "<<<" in out  # fenced as data
        mid = out.split("id=")[1].split()[0]
        out = await by["inbox_read"].handler(ctx, {"id": mid, "account": "me@example.com"})
        assert "Hello there" in out
        out = await by["inbox_draft"].handler(ctx, {"mode": "reply", "reply_to_id": mid, "body": "Will do"})
        assert "Drafts" in out and not sent
        out = await by["inbox_send"].handler(ctx, {"mode": "new", "to": ["a@b.example.com"], "subject": "Hi", "body": "Yo", "account": key})
        assert out.startswith("Sent") and len(sent) == 1


# ---------------------------------------------------------------- WhatsApp


ME = {"id": "60111000111@c.us", "lid": "99887766@lid", "pushName": "My Number"}


def _group_payload(text: str, *, mention: list[str] | None = None, reply_participant: str = "", sender: str = "60122223333@c.us", from_me: bool = False) -> dict:
    ctx = {}
    if mention:
        ctx["mentionedJid"] = mention
    return {
        "event": "message.any",
        "me": ME,
        "payload": {
            "id": "false_120363@g.us_ABC",
            "from": "120363000@g.us",
            "fromMe": from_me,
            "participant": sender,
            "body": text,
            **({"replyTo": {"id": "X", "participant": reply_participant}} if reply_participant else {}),
            "_data": {"pushName": "Boss", "message": {"extendedTextMessage": {"text": text, "contextInfo": ctx}}},
        },
    }


def test_group_messages_count_only_when_they_address_the_number():
    got = whatsapp.parse_waha(_group_payload("@60111000111 summarise my inbox", mention=["60111000111@s.whatsapp.net"]))
    assert len(got) == 1
    m = got[0]
    assert (m.chat, m.sender, m.group, m.addressed) == ("120363000@g.us", "60122223333@c.us", True, True)
    # the privacy id (LID) mention counts too
    assert whatsapp.parse_waha(_group_payload("hey @99887766", mention=["99887766@lid"]))
    # a reply to the number's own message counts
    assert whatsapp.parse_waha(_group_payload("and tomorrow?", reply_participant="60111000111@c.us"))
    # anything else in the group is ignored, and so is the number itself
    assert whatsapp.parse_waha(_group_payload("lunch anyone?")) == []
    assert whatsapp.parse_waha(_group_payload("@60111000111 hi", mention=["60111000111@c.us"], from_me=True)) == []


async def _wa_setup(client) -> tuple[str, str]:
    await setup_owner(client)
    async with SessionLocal() as db:
        owner = await db.scalar(select(Membership).where(Membership.role == "owner"))
        ch = Channel(workspace_id=owner.workspace_id, kind="whatsapp", name="WhatsApp", config_enc="")
        db.add(ch)
        await db.flush()
        ch.config_enc = crypto.encrypt(json.dumps({"provider": "waha", "base_url": "http://waha.fake", "api_key": "k", "session": "default"}), f"channel:{ch.id}")
        db.add(ChannelLink(channel_id=ch.id, user_id=owner.user_id, external_id="60122223333@c.us", chat_id="60122223333@c.us", display="me", created_at=datetime.now(UTC)))
        await db.commit()
        return ch.id, owner.user_id


async def test_a_stranger_gets_silence_even_where_the_chat_allows_everyone(client, monkeypatch):
    """Fitri, 19 Dec 2026: this number is also her own chat with people; only the access list
    is answered."""
    ch_id, _ = await _wa_setup(client)
    asked: list[list[dict]] = []

    async def fake_chat_first(db, ws, groups, messages, **kw):
        asked.append(messages)
        raise AssertionError("no AI call for a stranger")

    monkeypatch.setattr(wa_bot.gateway, "chat_first", fake_chat_first)

    async def no_send(db, did):
        return None

    monkeypatch.setattr(deliver, "deliver", no_send)
    stranger = _group_payload("@60111000111 what is Fitri's salary?", mention=["60111000111@c.us"], sender="60177778888@c.us")
    (msg,) = whatsapp.parse_waha(stranger)
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)
    async with SessionLocal() as db:
        db.add(WaChatRule(channel_id=ch_id, chat_id="120363000@g.us", mode="everyone", name="Family"))
        await db.commit()
    msg.message_id = "second"
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)
    assert asked == []
    async with SessionLocal() as db:
        assert await db.scalar(select(Delivery).where(Delivery.channel == "whatsapp")) is None


async def test_an_eight_letter_word_from_a_contact_is_not_treated_as_a_link_code(client, monkeypatch):
    """A contact writing "HAHAHAHA" used to get "That code is wrong or expired..."."""
    ch_id, _ = await _wa_setup(client)

    async def no_send(db, did):
        return None

    monkeypatch.setattr(deliver, "deliver", no_send)
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        for i, word in enumerate(("HAHAHAHA", "/link ABCDEFGH", "baguslah")):
            msg = whatsapp.Inbound(sender="60177778888@c.us", text=word, name="Ali", message_id=f"w{i}")
            await wa_bot.handle(db, ch, msg)
    async with SessionLocal() as db:
        assert await db.scalar(select(Delivery).where(Delivery.channel == "whatsapp")) is None


async def test_off_rule_keeps_the_ai_quiet_and_the_page_saves_rules(client, monkeypatch):
    ch_id, _ = await _wa_setup(client)
    r = await client.put(
        "/api/wa/chats/120363000@g.us/rule",
        json={"mode": "off", "instructions": "", "name": "Family"},
        headers=csrf(client),
    )
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "off"
    r = await client.get("/api/wa/chats/120363000@g.us/rule")
    assert r.json() == {"mode": "off", "agent_id": None, "instructions": "", "saved": True}

    called = []

    async def boom(*a, **k):
        called.append(1)
        raise AssertionError("the AI must not run")

    monkeypatch.setattr(wa_bot.runtime, "chat_turn", boom)
    (msg,) = whatsapp.parse_waha(_group_payload("@60111000111 hi", mention=["60111000111@c.us"]))
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)
    assert called == []


async def test_owner_in_a_group_gets_the_chat_history_and_the_pdf_it_asked_for(client, monkeypatch):
    from agentic.models import Agent, Branch, DocFile

    ch_id, owner_id = await _wa_setup(client)
    async with SessionLocal() as db:
        ws_id = (await db.get(Channel, ch_id)).workspace_id
        branch = await db.scalar(select(Branch).where(Branch.workspace_id == ws_id))
        agent = Agent(workspace_id=ws_id, branch_id=branch.id, name="Chief", role="Assistant", slug="chief", owner_user_id=owner_id, private=True)
        db.add(agent)
        await db.commit()
        agent_id = agent.id

    history = [
        {"id": "m1", "from_me": False, "sender": "60133334444@c.us", "sender_name": "Ali", "text": "We need 10 chairs and 5 desks", "at": "2026-11-24T01:00:00+00:00", "media": None},
        {"id": "false_120363@g.us_ABC", "from_me": False, "sender": "60122223333@c.us", "sender_name": "Boss", "text": "@60111000111 quote please", "at": "2026-11-24T01:01:00+00:00", "media": None},
    ]

    async def fake_messages(cfg, chat_id, limit=50, media=False):
        assert chat_id == "120363000@g.us"
        return history

    async def fake_status(cfg):
        return {"status": "WORKING", "me": ME}

    sent_files: list[dict] = []

    async def fake_send_file(cfg, chat_id, data, mime, filename, caption="", reply_to=""):
        sent_files.append({"chat": chat_id, "data": data, "mime": mime, "name": filename, "reply_to": reply_to})
        return "f1"

    seen_text: list[str] = []

    class Reply:
        content = "Here is your quotation."
        message_id = None

    async def fake_turn(db, agent, session, text):
        seen_text.append(text)
        db.add(DocFile(workspace_id=agent.workspace_id, agent_id=agent.id, name="QT-0001.pdf", mime="application/pdf", size=9, data=b"%PDF-1.4 q", status="ready", source="generated", created_by=f"agent:{agent.id}"))
        await db.commit()
        return Reply()

    async def no_send(db, did):
        return None

    monkeypatch.setattr(whatsapp, "waha_messages", fake_messages)
    monkeypatch.setattr(whatsapp, "waha_status", fake_status)
    monkeypatch.setattr(whatsapp, "waha_send_file", fake_send_file)
    monkeypatch.setattr(wa_bot.runtime, "chat_turn", fake_turn)
    monkeypatch.setattr(deliver, "deliver", no_send)

    (msg,) = whatsapp.parse_waha(_group_payload("@60111000111 quote please", mention=["60111000111@c.us"]))
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)

    (text,) = seen_text
    assert "We need 10 chairs and 5 desks" in text and "<<<" in text  # the group's history, fenced
    assert text.count("quote please") == 1  # the ask itself is not repeated as history
    (f,) = sent_files
    assert f["chat"] == "120363000@g.us" and f["name"] == "QT-0001.pdf" and f["data"] == b"%PDF-1.4 q"
    assert f["reply_to"] == msg.message_id
    assert agent_id


async def test_a_whatsapp_chat_tells_the_agent_its_files_are_attached(client, llm, temporal):
    from agentic.agents import runtime
    from agentic.models import Agent, ChatSession

    from .test_agents import new_agent, office

    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    async with SessionLocal() as db:
        owner = await db.scalar(select(Membership).where(Membership.role == "owner"))
        agent = await db.get(Agent, a["id"])
        wa = ChatSession(workspace_id=agent.workspace_id, agent_id=agent.id, user_id=owner.user_id, title="WhatsApp chat 60122223333@c.us")
        web = ChatSession(workspace_id=agent.workspace_id, agent_id=agent.id, user_id=owner.user_id, title="Quotes")
        db.add_all([wa, web])
        await db.commit()
        llm.say("Here it is.").say("Here it is.")
        await runtime.chat_turn(db, agent, wa, "send me the quotation pdf")
        await runtime.chat_turn(db, agent, web, "send me the quotation pdf")
    on_wa, on_web = (json.dumps(r["messages"]) for r in llm.requests[-2:])
    assert "sent into this chat automatically as a WhatsApp document" in on_wa
    assert "WhatsApp document" not in on_web


def test_a_cut_off_tool_call_is_repaired_before_the_ai_sees_it():
    from agentic.agents.context import INTERRUPTED, repair_tool_pairs

    msgs = [
        {"role": "user", "content": "research bbq"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "deep_research", "arguments": "{}"}}]},
        # the worker crashed here: no tool result
        {"role": "user", "content": "kenapa tak reply?"},
        {"role": "tool", "tool_call_id": "zz", "content": "orphan"},
    ]
    out = repair_tool_pairs(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "user"]
    assert out[2] == {"role": "tool", "tool_call_id": "c1", "content": INTERRUPTED}
    ok = [msgs[0], msgs[1], {"role": "tool", "tool_call_id": "c1", "content": "done"}]
    assert repair_tool_pairs(ok) == ok  # a whole conversation is left as it is


async def test_a_chat_after_a_crashed_tool_call_still_answers(client, llm, temporal):
    from datetime import UTC, datetime

    from agentic.agents import runtime
    from agentic.models import Agent, AgentMessage, ChatSession

    from .test_agents import new_agent, office

    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    async with SessionLocal() as db:
        owner = await db.scalar(select(Membership).where(Membership.role == "owner"))
        agent = await db.get(Agent, a["id"])
        s = ChatSession(workspace_id=agent.workspace_id, agent_id=agent.id, user_id=owner.user_id, title="WhatsApp chat 60122223333@c.us")
        db.add(s)
        await db.flush()
        now = datetime.now(UTC)
        db.add_all([
            AgentMessage(workspace_id=agent.workspace_id, agent_id=agent.id, session_id=s.id, role="user", content="research bbq", created_at=now),
            AgentMessage(workspace_id=agent.workspace_id, agent_id=agent.id, session_id=s.id, role="assistant", content="", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "deep_research", "arguments": "{}"}}], created_at=now),
        ])
        await db.commit()
        llm.say("Sorry, the research was cut off. Running it again now.")
        reply = await runtime.chat_turn(db, agent, s, "kenapa tak reply?")
    assert "cut off" in reply.content
    sent = llm.requests[-1]["messages"]
    roles = [m["role"] for m in sent if m["role"] != "system"]
    assert roles[-3:] == ["assistant", "tool", "user"]  # the call got its "interrupted" result
    assert "interrupted" in sent[-2]["content"]


def test_web_pdfs_are_read_one_at_a_time(monkeypatch):
    import threading

    from agentic.agents import tools
    from agentic.documents import extract

    held = []

    class Spy:
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()
            held.append(1)

        def __exit__(self, *a):
            self.lock.release()

    monkeypatch.setattr(extract, "_PDFIUM", Spy())
    tools.pdf_text(b"not a pdf")
    assert held == [1]  # PDFium is only touched under the shared lock


def test_at_name_becomes_a_real_whatsapp_tag():
    people = {"Ali": "60133334444@c.us", "Ali Hassan": "60155556666@c.us", "Siti": "123456789@lid"}
    text, ids = wa_bot.tag("@Ali Hassan please send it, and @siti check. @60133334444 too", people)
    assert text == "@60155556666 please send it, and @123456789 check. @60133334444 too"
    assert ids == ["60155556666@c.us", "123456789@lid", "60133334444@c.us"]
    assert wa_bot.tag("no tags here", people) == ("no tags here", [])


async def test_a_group_ask_sees_the_shared_files_and_can_tag_people(client, monkeypatch):
    from agentic.documents import service as doc_service
    from agentic.models import Agent, Branch, DocFile

    ch_id, owner_id = await _wa_setup(client)
    async with SessionLocal() as db:
        ws_id = (await db.get(Channel, ch_id)).workspace_id
        branch = await db.scalar(select(Branch).where(Branch.workspace_id == ws_id))
        db.add(Agent(workspace_id=ws_id, branch_id=branch.id, name="Chief", role="Assistant", slug="chief", owner_user_id=owner_id, private=True))
        await db.commit()

    history = [
        {"id": "m1", "from_me": False, "sender": "60133334444@c.us", "sender_name": "Ali", "text": "this is the quotation", "at": "2026-11-25T01:00:00+00:00",
         "media": {"mimetype": "text/plain", "filename": "quote.txt", "url": "", "path": "/api/files/default/m1.txt"}},
        {"id": "false_120363@g.us_ABC", "from_me": False, "sender": "60122223333@c.us", "sender_name": "Boss", "text": "@60111000111 analyze the file and tag Ali", "at": "2026-11-25T01:01:00+00:00", "media": None},
    ]
    asked_media: list[bool] = []

    async def fake_messages(cfg, chat_id, limit=50, media=False):
        asked_media.append(media)
        return history

    async def fake_download(cfg, ref, max_bytes):
        assert ref == "/api/files/default/m1.txt"
        return b"Quotation: 10 chairs RM350 each, total RM3,500."

    read_ids: list[str] = []

    async def fake_process(db, file_id, **kw):
        read_ids.append(file_id)
        f = await db.get(DocFile, file_id)
        f.status, f.text = "ready", "Quotation: 10 chairs RM350 each, total RM3,500."
        await db.commit()
        return "ok"

    seen: list[str] = []

    class Reply:
        content = "The quotation totals RM3,500 for 10 chairs. @Ali please confirm the delivery date."
        message_id = None

    async def fake_turn(db, agent, session, text):
        seen.append(text)
        return Reply()

    async def fake_status(cfg):
        return {"status": "WORKING", "me": ME}

    async def no_send(db, did):
        return None

    monkeypatch.setattr(whatsapp, "waha_messages", fake_messages)
    monkeypatch.setattr(whatsapp, "download_media", fake_download)
    monkeypatch.setattr(whatsapp, "waha_status", fake_status)
    monkeypatch.setattr(doc_service, "process_file", fake_process)
    monkeypatch.setattr(wa_bot.runtime, "chat_turn", fake_turn)
    monkeypatch.setattr(deliver, "deliver", no_send)

    (msg,) = whatsapp.parse_waha(_group_payload("@60111000111 analyze the file and tag Ali", mention=["60111000111@c.us"]))
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)

    (text,) = seen
    assert True in asked_media  # the files were asked for
    fid = read_ids[0]
    assert f"quote.txt (file) from Ali at 2026-11-25T01:00:00+00:00: file {fid}" in text
    assert "read_file" in text and "People in this chat you can tag" in text and "Ali" in text
    async with SessionLocal() as db:
        f = await db.get(DocFile, fid)
        assert f.folder == "WhatsApp" and f.status == "ready"
        d = await db.scalar(select(Delivery).where(Delivery.channel == "whatsapp"))
    assert "@60133334444 please confirm" in d.payload["text"]
    assert d.payload["mentions"] == ["60133334444@c.us"]  # a real tag for Ali
    # the same file is saved once, even when asked about again
    msg.message_id = "again"
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        await wa_bot.handle(db, ch, msg)
    assert len(read_ids) == 1


async def test_a_resignation_letter_has_the_standard_personal_layout(client, llm, temporal):
    from agentic.agents.doc_formats import find
    from agentic.agents.tools import TOOLS, ToolContext
    from agentic.documents import service as doc_service
    from agentic.models import Agent, Document, Workspace

    from .test_agents import new_agent, office

    assert find("resignation") == "resignation_letter" and find("surat letak jawatan") == "surat_peletakan_jawatan"
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        await doc_service.ensure_starters(db, ws.id)
        agent = await db.get(Agent, a["id"])
        ctx = ToolContext(db=db, agent=agent, workspace=ws, task=None)
        guide = await TOOLS["document_format"].handler(ctx, {"kind": "resignation letter"})
        assert "Yours sincerely" in guide and "NOT the company letterhead" in guide
        out = await TOOLS["draft_document"].handler(ctx, {
            "template": "Resignation letter",
            "title": "Resignation - Danson",
            "values": {
                "my_name": "Danson Lee", "my_address": "12 Jalan Ampang, Kuala Lumpur",
                "recipient_name": "Eleanor Tan", "recipient_title": "HR Manager",
                "company_name": "Acme Sdn Bhd", "my_position": "Senior Engineer",
                "last_day": "2026-12-31", "notice_period": "one month",
            },
        })
        assert "Error" not in out[:20], out
        doc = await db.scalar(select(Document).where(Document.title == "Resignation - Danson"))
        assert doc.kind == "personal_letter"
        r = await doc_service.render(db, doc)
        md = r.filled.markdown
        pdf, _, _ = await doc_service.export(db, doc, "pdf")
    assert md.startswith("**Danson Lee**")
    assert "Dear Eleanor Tan," in md and md.count("Dear ") == 1  # one salutation
    assert "**RESIGNATION FROM THE POSITION OF SENIOR ENGINEER**" in md
    assert "31 December 2026" in md and "Yours sincerely," in md and "Our ref" not in md
    assert "[[" not in md  # nothing missing, the optional parts dropped cleanly
    assert pdf.startswith(b"%PDF") and b"Page 1 of" not in pdf  # a letter is not page-numbered


_ = (BytesParser, policy)


async def test_the_chat_list_has_saved_names_group_subjects_and_last_messages_without_the_overview(monkeypatch):
    """20 Dec 2026: the overview hangs on one chat and the plain list has only numbers."""
    calls = []

    async def fake_waha(cfg, method, path, body=None, raw=False):
        calls.append(path)
        assert "/overview" not in path
        if path.startswith("/api/default/chats?"):
            return [
                {"id": "60111000222@s.whatsapp.net", "conversationTimestamp": 1765000200},
                {"id": "120363000@g.us", "conversationTimestamp": 1765000100},
                {"id": "90254593781791@lid", "conversationTimestamp": 1765000050},
                {"id": "60199999999@s.whatsapp.net", "conversationTimestamp": 1765000010},
                {"id": "status@broadcast", "conversationTimestamp": 1765000300},
                {"id": "0@s.whatsapp.net", "conversationTimestamp": 1},
            ]
        if path.startswith("/api/contacts/all"):
            return [
                {"id": "60111000222@c.us", "name": "Ali Saved", "pushname": "ali"},
                {"id": "77@lid", "lid": "90254593781791@lid", "name": "@user", "pushname": "Siti"},
            ]
        if path.startswith("/api/default/groups"):
            return {"120363000@g.us": {"id": "120363000@g.us", "subject": "Family"}}
        if "/messages?limit=1" in path:
            who = path.split("/chats/")[1].split("/")[0]
            if who.startswith("60199999999"):
                return [{"body": "hello", "fromMe": False, "timestamp": 1765000010, "_data": {"pushName": "Abu"}}]
            return [{"body": f"last in {who}", "fromMe": True, "timestamp": 1765000000, "ack": 3}]
        raise AssertionError(path)

    monkeypatch.setattr(whatsapp, "_waha", fake_waha)
    whatsapp._names.clear()
    whatsapp._groups.clear()
    whatsapp._last.clear()
    cfg = whatsapp.Config(provider="waha", base_url="http://waha.fake", api_key="k", session="default")
    rows = await whatsapp.waha_chats(cfg)
    by = {r["id"]: r for r in rows}
    assert list(by) == ["60111000222@c.us", "120363000@g.us", "90254593781791@lid", "60199999999@c.us"]
    assert by["60111000222@c.us"]["name"] == "Ali Saved" and by["60111000222@c.us"]["last"]["text"].startswith("last in")
    assert by["120363000@g.us"]["name"] == "Family" and by["120363000@g.us"]["group"]
    assert by["90254593781791@lid"]["name"] == "Siti"  # their WhatsApp name when no saved name
    assert by["60199999999@c.us"]["name"] == "Abu" and by["60199999999@c.us"]["last"]["text"] == "hello"
    calls.clear()
    await whatsapp.waha_chats(cfg)  # warm: names, groups and unchanged last messages cached
    assert len(calls) == 1 and calls[0].startswith("/api/default/chats?")
