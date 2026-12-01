# ruff: noqa: E501
"""My Agentic: several Gmail and several Microsoft accounts (personal Outlook.com too) beside
IMAP ones, connected and removed one by one, and the AI orchestrating them: one resolver for
"work gmail" / "outlook" / an address, every inbox checked at once, short ids that carry their
account, replies from the account the email is in, a default sending account, and only the
owner ever using any of it.

Google, Microsoft, the IMAP server and SMTP are fakes; nothing real is called."""

import base64
import re
from email import message_from_bytes
from email import policy as email_policy
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from agentic.assistants import gmail
from agentic.core.db import SessionLocal
from agentic.core.security import hash_password
from agentic.inbox import service
from agentic.inbox.service import Account, InboxError
from agentic.microsoft import app as ms_app
from agentic.microsoft import graph
from agentic.models import Agent, Branch, Membership, MicrosoftAccount, Task, User, Workspace

from .conftest import csrf
from .test_agents import llm, office, temporal  # noqa: F401  (fixtures)
from .test_microsoft import ms_query
from .test_mine_inbox_whatsapp import _imap_account, box, sent  # noqa: F401  (fixtures)
from .test_p63_microsoft_signin import configure, sso  # noqa: F401  (fixtures)

GMAIL_GRANTED = (
    "openid https://www.googleapis.com/auth/userinfo.email "
    "https://www.googleapis.com/auth/gmail.modify https://www.googleapis.com/auth/gmail.compose"
)
WORK_GMAIL, HOME_GMAIL = "fitri.work@gmail.com", "fitri.home@gmail.com"
PERSONAL_MS = {
    "id": "oid-personal",
    "mail": "fitri@outlook.com",
    "userPrincipalName": "fitri@outlook.com",
}


# ---------------------------------------------------------------- a fake Google


def _gmsg(
    mid: str, thread: str, sender: str, subject: str, body: str, unread: bool, at_ms: int
) -> dict:
    headers = [
        {"name": "From", "value": sender},
        {"name": "To", "value": "me"},
        {"name": "Subject", "value": subject},
        {"name": "Message-ID", "value": f"<{mid}@mail.example.com>"},
    ]
    return {
        "id": mid,
        "threadId": thread,
        "snippet": body[:60],
        "labelIds": ["INBOX", *(["UNREAD"] if unread else [])],
        "internalDate": str(at_ms),
        "payload": {
            "headers": headers,
            "mimeType": "multipart/alternative",
            "parts": [
                {
                    "mimeType": "text/plain",
                    "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
                }
            ],
        },
    }


class GoogleHub:
    """Google sign-in (the code is the address chosen on Google's screen) and each Gmail
    mailbox, told apart by the bearer token."""

    def __init__(self) -> None:
        self.boxes: dict[str, list[dict]] = {
            WORK_GMAIL: [
                _gmsg(
                    "w1",
                    "t-w1",
                    "Billing <billing@vendor.example.com>",
                    "Invoice INV-77",
                    "Please pay invoice INV-77 by Friday.",
                    True,
                    1764300000000,
                )
            ],
            HOME_GMAIL: [
                _gmsg(
                    "h1",
                    "t-h1",
                    "Mum <mum@family.example.com>",
                    "Family dinner",
                    "Dinner on Sunday?",
                    True,
                    1764200000000,
                )
            ],
        }
        self.drafts: list[tuple[str, dict, str]] = []  # (mailbox, MIME, thread)
        self.sent: list[tuple[str, dict, str]] = []
        self.auth_params: list[dict] = []

    def handler(self, r: httpx.Request) -> httpx.Response:
        path = r.url.path
        if r.url.host == "oauth2.googleapis.com" and path == "/token":
            form = parse_qs(r.content.decode())
            if form.get("grant_type") == ["authorization_code"]:
                who = form["code"][0]
                return httpx.Response(
                    200,
                    json={
                        "access_token": f"at:{who}",
                        "refresh_token": f"rt:{who}",
                        "expires_in": 3600,
                        "scope": GMAIL_GRANTED,
                    },
                )
            who = form["refresh_token"][0].removeprefix("rt:")
            return httpx.Response(200, json={"access_token": f"at:{who}", "expires_in": 3600})
        if r.url.host == "oauth2.googleapis.com" and path == "/revoke":
            return httpx.Response(200)
        who = r.headers["authorization"].split("at:", 1)[1]
        base = "/gmail/v1/users/me"
        mine = self.boxes.setdefault(who, [])
        if path == f"{base}/profile":
            return httpx.Response(200, json={"emailAddress": who})
        if path == f"{base}/messages" and r.method == "GET":
            q = r.url.params.get("q", "")
            words = [w for w in q.lower().split() if not w.startswith("is:")]
            rows = [
                m for m in mine
                if ("is:unread" not in q or "UNREAD" in m["labelIds"])
                and all(w in (m["snippet"] + m["payload"]["headers"][2]["value"]).lower() for w in words)
            ]  # fmt: skip
            return httpx.Response(
                200, json={"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in rows]}
            )
        if path.startswith(f"{base}/messages/") and r.method == "GET":
            mid = path.rsplit("/", 1)[1]
            got = next((m for m in mine if m["id"] == mid), None)
            return (
                httpx.Response(200, json=got) if got else httpx.Response(404, json={"error": "nf"})
            )
        if path in (f"{base}/drafts", f"{base}/messages/send") and r.method == "POST":
            import json as _json

            body = _json.loads(r.content)
            msg = body.get("message") or body
            mime = message_from_bytes(
                base64.urlsafe_b64decode(msg["raw"]), policy=email_policy.default
            )
            (self.drafts if path.endswith("drafts") else self.sent).append(
                (who, mime, msg.get("threadId", ""))
            )
            return httpx.Response(200, json={"id": f"d{len(self.drafts)}", "message": {"id": "x"}})
        return httpx.Response(404, json={"error": f"unexpected {r.method} {path}"})


@pytest.fixture
def google():
    g = GoogleHub()
    gmail.transport = httpx.MockTransport(g.handler)
    yield g
    gmail.transport = None


async def connect_gmail(c, g: GoogleHub, address: str) -> dict:
    r = await c.post("/api/integrations/google/connect", json={}, headers=csrf(c))
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["url"]).query)
    g.auth_params.append(q)
    r = await c.get(
        "/api/integrations/google/callback", params={"state": q["state"][0], "code": address}
    )
    assert r.status_code == 303, r.text
    u = urlparse(r.headers["location"])
    return {"path": u.path, **{k: v[0] for k, v in parse_qs(u.query).items()}}


async def connect_ms(c, *, mail_only: bool = False) -> tuple[dict, dict]:
    r = await c.post(
        "/api/integrations/microsoft/connect",
        json={"another": True, "mail_only": mail_only},
        headers=csrf(c),
    )
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["url"]).query)
    r = await c.get(
        "/api/integrations/microsoft/callback", params={"state": q["state"][0], "code": "good-code"}
    )
    return ms_query(r), q


async def configure_google(c) -> None:
    r = await c.put(
        "/api/integrations/google",
        json={"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "GOCSPX-secret"},
        headers=csrf(c),
    )
    assert r.status_code == 200, r.text


async def accounts(c) -> list[dict]:
    r = await c.get("/api/inbox/accounts")
    assert r.status_code == 200, r.text
    return r.json()["accounts"]


# ---------------------------------------------------------------- a fake Outlook


class OutlookHub:
    """Graph for each connected Microsoft mailbox (by its address)."""

    def __init__(self) -> None:
        self.boxes: dict[str, list[dict]] = {
            "owner@example.com": [
                {
                    "id": "AAMkAGI2THVSAAA-board-1",
                    "conversationId": "conv-1",
                    "subject": "Board meeting",
                    "from": {
                        "emailAddress": {"name": "Chair", "address": "chair@board.example.com"}
                    },
                    "toRecipients": [
                        {"emailAddress": {"name": "", "address": "owner@example.com"}}
                    ],
                    "receivedDateTime": "2026-11-29T02:00:00Z",
                    "isRead": False,
                    "bodyPreview": "Agenda attached",
                    "body": {"contentType": "text", "content": "The agenda for Monday."},
                }
            ]
        }
        self.calls: list[tuple] = []

    def for_account(self):
        hub = self

        class G:
            def __init__(self, email: str) -> None:
                self.email = email

            async def folder_messages(self, folder, top=25, skip=0, unread_only=False, query=""):
                rows = hub.boxes.get(self.email, []) if folder == "inbox" else []
                rows = [
                    m
                    for m in rows
                    if (not unread_only or not m["isRead"])
                    and query.lower() in (m["subject"] + m["bodyPreview"]).lower()
                ]
                return rows[skip : skip + top]

            async def get_message(self, mid, body=True, body_type="html"):
                got = next((m for m in hub.boxes.get(self.email, []) if m["id"] == mid), None)
                if got is None:
                    from agentic.microsoft.errors import MicrosoftError

                    raise MicrosoftError("not found", 404)
                return got

            async def create_reply_draft(self, mid, body, reply_all=False):
                hub.calls.append(("reply", self.email, mid, body))
                return {"id": "rd1"}

            async def create_forward_draft(self, mid, to, body):
                hub.calls.append(("forward", self.email, mid, to, body))
                return {"id": "fd1"}

            async def create_draft(self, to, subject, body, cc=None):
                hub.calls.append(("new", self.email, list(to), subject, body))
                return {"id": "nd1"}

            async def send_draft(self, draft_id):
                hub.calls.append(("send", self.email, draft_id))

        async def for_account(_db, acct):
            return G(acct.email)

        return for_account


# ---------------------------------------------------------------- connecting


async def test_several_gmail_and_microsoft_accounts_connect_and_go_one_by_one(
    client, llm, temporal, sso, google
):
    await office(client)
    # Not set up yet: the page says so, and the setup card has the exact redirect URIs.
    r = await client.get(
        "/api/inbox/setup",
        headers={"x-forwarded-proto": "https", "x-forwarded-host": "my.oriondesk.space"},
    )
    assert r.status_code == 200, r.text
    st = r.json()
    assert st["google"]["configured"] is False and st["microsoft"]["configured"] is False
    assert st["can_configure"] is True
    assert st["google"]["redirect_uris"] == [
        "https://my.oriondesk.space/api/integrations/google/callback"
    ]
    assert st["microsoft"]["redirect_uris"] == [
        "https://my.oriondesk.space/api/integrations/microsoft/callback"
    ]
    assert "https://www.googleapis.com/auth/gmail.compose" in st["google"]["scopes"]
    assert {"Mail.ReadWrite", "Mail.Send", "offline_access", "User.Read"} <= set(
        st["microsoft"]["personal_scopes"]
    )

    await configure(client)
    await configure_google(client)

    # The first Microsoft account from the Inbox ("another") is still the main one.
    got, _ = await connect_ms(client)
    assert got["path"] == "/inbox" and got["ms"] == "connected"
    # A personal Outlook.com one: mail and calendar only (no Teams scopes).
    sso.me = PERSONAL_MS
    got, q = await connect_ms(client, mail_only=True)
    assert got["ms"] == "connected"
    assert q["scope"][0] == ms_app.MAIL_SCOPES and q["prompt"] == ["select_account"]
    async with SessionLocal() as db:
        rows = (
            await db.scalars(select(MicrosoftAccount).order_by(MicrosoftAccount.created_at))
        ).all()
        assert [(a.email, a.is_primary, bool((a.prefs or {}).get("mail_only"))) for a in rows] == [
            ("owner@example.com", True, False),
            ("fitri@outlook.com", False, True),
        ]

    # Two Gmail accounts: Google lets her pick the account each time.
    assert (await connect_gmail(client, google, WORK_GMAIL))["google"] == "connected"
    assert (await connect_gmail(client, google, HOME_GMAIL))["google"] == "connected"
    assert all("select_account" in q["prompt"][0] for q in google.auth_params)
    # The same Gmail again: reconnected, not a second row.
    await connect_gmail(client, google, WORK_GMAIL)

    accts = await accounts(client)
    assert [(a["provider"], a["email"], a["primary"]) for a in accts] == [
        ("microsoft", "owner@example.com", True),
        ("microsoft", "fitri@outlook.com", False),
        ("google", WORK_GMAIL, False),
        ("google", HOME_GMAIL, False),
    ]
    assert all(a["label"] == "" for a in accts)  # shown by their address, never "Gmail" twice
    assert [a["service"] for a in accts] == ["microsoft365", "outlook", "gmail", "gmail"]

    # A name and the default sender, from the page.
    home = next(a for a in accts if a["email"] == HOME_GMAIL)
    r = await client.patch(
        f"/api/inbox/accounts/{home['key']}",
        json={"label": "Home", "default": True},
        headers=csrf(client),
    )
    assert r.status_code == 200, r.text
    after = {a["email"]: a for a in r.json()["accounts"]}
    assert after[HOME_GMAIL]["label"] == "Home" and after[HOME_GMAIL]["primary"] is True
    assert after["owner@example.com"]["primary"] is False

    # Removing the main Microsoft account leaves the others; the personal one becomes main.
    main = next(a for a in accts if a["email"] == "owner@example.com")
    r = await client.delete(
        f"/api/inbox/accounts/{main['key']}",
        headers={"content-type": "application/json", **csrf(client)},
    )
    assert r.status_code == 204, r.text
    async with SessionLocal() as db:
        rows = (await db.scalars(select(MicrosoftAccount))).all()
        assert [(a.email, a.is_primary) for a in rows] == [("fitri@outlook.com", True)]
    # Removing the default Gmail: its name and the default choice go with it.
    r = await client.delete(
        f"/api/inbox/accounts/{home['key']}",
        headers={"content-type": "application/json", **csrf(client)},
    )
    assert r.status_code == 204
    left = await accounts(client)
    assert [a["email"] for a in left] == ["fitri@outlook.com", WORK_GMAIL]
    assert [a["primary"] for a in left] == [True, False]


# ---------------------------------------------------------------- the resolver


def _acct(
    key: str, provider: str, email: str, label: str = "", service_: str = "", **kw
) -> Account:
    return Account(
        key=key,
        provider=provider,
        email=email,
        label=label,
        status="ok",
        primary=kw.get("primary", False),
        can_send=kw.get("can_send", True),
        service=service_,
    )


ACCTS = [
    _acct("ms:1", "microsoft", "fitri@company.example.com", "", "microsoft365", primary=True),
    _acct("ms:2", "microsoft", "fitri@outlook.com", "", "outlook"),
    _acct("g:1", "google", WORK_GMAIL, "", "gmail"),
    _acct("g:2", "google", HOME_GMAIL, "Family", "gmail"),
    _acct("x:1", "imap", "fitri@yahoo.com", "", "yahoo", can_send=False),
]


def _key(raw, **kw) -> str:
    return service.resolve(ACCTS, raw, **kw).key


def test_one_resolver_names_accounts_like_the_owner_does():
    assert _key("") == "ms:1" and _key("default") == "ms:1"  # the default one
    assert _key("g:2") == "g:2"
    assert _key(HOME_GMAIL.upper()) == "g:2"  # exact address
    assert _key("family") == "g:2"  # the owner's name for it
    assert _key("work gmail") == "g:1"  # words: provider + part of the address
    assert _key("my home gmail") == "g:2"
    assert _key("outlook.com") == "ms:2"
    assert _key("personal outlook") == "ms:2"
    assert _key("hotmail") == "ms:2"  # the only personal Microsoft one
    assert _key("work outlook") == "ms:1"
    assert _key("microsoft 365") == "ms:1" and _key("office") == "ms:1"
    assert _key("yahoo") == "x:1"
    assert _key("fitri@company") == "ms:1"  # part of an address
    with pytest.raises(InboxError) as e:
        _key("gmail")  # two Gmail accounts: ask which
    assert e.value.code == "ambiguous_account"
    text = e.value.message.render()
    assert WORK_GMAIL in text and HOME_GMAIL in text and "Family" in text
    with pytest.raises(InboxError) as e:
        _key("outlook")  # work Microsoft 365 and a personal Outlook.com
    assert e.value.code == "ambiguous_account"
    with pytest.raises(InboxError) as e:
        _key("icloud")
    assert e.value.code == "account_not_found" and "fitri@yahoo.com" in e.value.message.render()
    # The default sender is one that can send.
    only_imap = [ACCTS[4], ACCTS[2]]
    assert service.resolve(only_imap, "", sending=True).key == "g:1"
    with pytest.raises(InboxError):
        service.resolve([], "gmail")


# ---------------------------------------------------------------- the AI


async def _owner_agent() -> tuple[Agent, Workspace, str]:
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        owner = await db.scalar(select(Membership.user_id).where(Membership.role == "owner"))
        branch = await db.scalar(select(Branch).where(Branch.workspace_id == ws.id))
        agent = Agent(
            workspace_id=ws.id,
            branch_id=branch.id,
            name="My AI",
            role="Assistant",
            slug="my-ai-mail",
            owner_user_id=owner,
            private=True,
        )
        db.add(agent)
        await db.commit()
        return agent, ws, owner


def _id_of(out: str, subject: str) -> str:
    block = out.split(subject, 1)[1]
    return re.search(r"id=(m[0-9a-z]{8})", block).group(1)


async def test_the_ai_checks_every_inbox_and_replies_from_the_right_account(
    client, llm, temporal, sso, google, box, sent, monkeypatch
):
    from agentic.agents.inbox_tools import INBOX_TOOLS
    from agentic.agents.tools import TOOLS, ToolContext

    await office(client)
    await configure(client)
    await configure_google(client)
    await connect_ms(client)  # owner@example.com, Microsoft 365
    await connect_gmail(client, google, WORK_GMAIL)
    await connect_gmail(client, google, HOME_GMAIL)
    await _imap_account(client)  # me@example.com over IMAP, named "Work"
    outlook = OutlookHub()
    monkeypatch.setattr(graph, "for_account", outlook.for_account())
    assert TOOLS["inbox_account_settings"].default_mode == "allow"
    by = {t.name: t for t in INBOX_TOOLS}
    agent, ws, owner = await _owner_agent()

    async with SessionLocal() as db:
        ws = await db.get(Workspace, ws.id)
        agent = await db.get(Agent, agent.id)
        ctx = ToolContext(db=db, agent=agent, workspace=ws, task=None, person=owner)

        out = await by["inbox_accounts"].handler(ctx, {})
        assert "4 email account(s)" in out
        assert "owner@example.com | Microsoft 365 | default for sending" in out
        assert f"{WORK_GMAIL} | Gmail" in out and '"Work" me@example.com | IMAP (cpanel)' in out

        # No account named: every inbox at once, each email with its account and short id.
        out = await by["inbox_check"].handler(ctx, {})
        for subject in ("Board meeting", "Invoice INV-77", "Family dinner", "Quote please"):
            assert subject in out, out
        assert "in all 4 accounts" in out and "<<<" in out and "no tables" in out
        assert f"account: {WORK_GMAIL}" in out and "account: Work (me@example.com)" in out
        assert "AAMk" not in out  # Outlook's long ids never reach the model

        # One account by the owner's words.
        out = await by["inbox_check"].handler(ctx, {"account": "home gmail", "unread_only": True})
        assert "Family dinner" in out and "Invoice" not in out and f"in {HOME_GMAIL}" in out
        out = await by["inbox_check"].handler(ctx, {"account": "gmail"})
        assert out.startswith("Error: More than one account matches gmail") and HOME_GMAIL in out

        # "Which account got the invoice?": a search over every account says where.
        out = await by["inbox_search"].handler(ctx, {"query": "invoice"})
        assert "Invoice INV-77" in out and f"account: {WORK_GMAIL}" in out
        assert "Board meeting" not in out and "Family dinner" not in out
        inv = _id_of(out, "Invoice INV-77")

        out = await by["inbox_read"].handler(ctx, {"id": inv})
        assert "Please pay invoice INV-77" in out and f"Email in {WORK_GMAIL} [Gmail]" in out

        # A reply drafts in the account the email is in, in its thread.
        out = await by["inbox_draft"].handler(
            ctx, {"mode": "reply", "reply_to_id": inv, "body": "Paid today."}
        )
        assert out.startswith(f"Saved in the Drafts of {WORK_GMAIL}"), out
        who, mime, thread = google.drafts[-1]
        assert (who, thread) == (WORK_GMAIL, "t-w1")
        assert (
            mime["To"] == "billing@vendor.example.com" and mime["Subject"] == "Re: Invoice INV-77"
        )
        assert mime["From"] == WORK_GMAIL and mime["In-Reply-To"] == "<w1@mail.example.com>"

        # "Reply to that from my Outlook": a new Outlook email to the sender, the original quoted.
        out = await by["inbox_draft"].handler(
            ctx, {"mode": "reply", "reply_to_id": inv, "body": "From work.", "account": "outlook"}
        )
        assert (
            "Drafts of owner@example.com" in out
            and f"the email it answers is in {WORK_GMAIL}" in out
        )
        kind, mailbox, to, subject, body = outlook.calls[-1]
        assert (kind, mailbox, to, subject) == (
            "new",
            "owner@example.com",
            ["billing@vendor.example.com"],
            "Re: Invoice INV-77",
        )
        assert "From work." in body and "Please pay invoice" in body

        # An Outlook email is answered by Outlook itself (its own reply draft).
        board = _id_of(
            await by["inbox_check"].handler(ctx, {"account": "owner@example.com"}), "Board meeting"
        )
        out = await by["inbox_draft"].handler(
            ctx, {"mode": "reply", "reply_to_id": board, "body": "I will attend."}
        )
        assert outlook.calls[-1][:3] == ("reply", "owner@example.com", "AAMkAGI2THVSAAA-board-1")

        # A new email with no account named goes from the default (the main Microsoft one)...
        out = await by["inbox_send"].handler(
            ctx, {"mode": "new", "to": ["a@b.example.com"], "subject": "Hi", "body": "Hello"}
        )
        assert out == "Sent from owner@example.com." and outlook.calls[-1] == (
            "send",
            "owner@example.com",
            "nd1",
        )

        # ...until the owner names another default ("send from my home gmail from now on").
        out = await by["inbox_account_settings"].handler(
            ctx, {"account": HOME_GMAIL, "label": "Home", "default_for_sending": True}
        )
        assert out == f'{HOME_GMAIL}: now called "Home"; new mail now goes out from it by default.'
        out = await by["inbox_send"].handler(
            ctx, {"mode": "new", "to": ["a@b.example.com"], "subject": "Hi", "body": "Hello again"}
        )
        assert out == f"Sent from Home ({HOME_GMAIL})."
        assert google.sent[-1][0] == HOME_GMAIL
        # "send this from fitri.work@...": the named account sends.
        out = await by["inbox_send"].handler(
            ctx,
            {
                "mode": "new",
                "to": ["a@b.example.com"],
                "subject": "Hi",
                "body": "x",
                "account": "fitri.work@",
            },
        )
        assert out == f"Sent from {WORK_GMAIL}." and google.sent[-1][0] == WORK_GMAIL
        # The IMAP one without a name match: its own label works too.
        quote = _id_of(await by["inbox_check"].handler(ctx, {"account": "work"}), "Quote please")
        out = await by["inbox_draft"].handler(
            ctx, {"mode": "reply", "reply_to_id": quote, "body": "On it."}
        )
        assert out.startswith("Saved in the Drafts of Work (me@example.com)")
        assert box.appended[-1][0] == "Drafts" and not sent

        out = await by["inbox_read"].handler(ctx, {"id": "mzzzzzzzz"})
        assert out.startswith("Error: That email id is unknown or too old")

    accts = {a["email"]: a for a in await accounts(client)}
    assert accts[HOME_GMAIL]["label"] == "Home" and accts[HOME_GMAIL]["primary"] is True


async def test_only_the_owner_uses_the_mail_tools(client, llm, temporal, box):
    from agentic.agents.inbox_tools import INBOX_TOOLS
    from agentic.agents.tools import ToolContext

    await office(client)
    await _imap_account(client)
    by = {t.name: t for t in INBOX_TOOLS}
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        owner = await db.scalar(select(Membership.user_id).where(Membership.role == "owner"))
        branch = await db.scalar(select(Branch).where(Branch.workspace_id == ws.id))
        u = User(email="staff@example.com", name="Staff", password_hash=hash_password("x" * 12))
        db.add(u)
        await db.flush()
        db.add(Membership(workspace_id=ws.id, user_id=u.id, role="staff", branch_id=branch.id))
        shared = Agent(
            workspace_id=ws.id,
            branch_id=branch.id,
            name="Office AI",
            role="Assistant",
            slug="office-ai",
        )
        mine = Agent(
            workspace_id=ws.id,
            branch_id=branch.id,
            name="My AI",
            role="Assistant",
            slug="my-ai-2",
            owner_user_id=owner,
            private=True,
        )
        db.add_all([shared, mine])
        await db.flush()
        given = Task(
            workspace_id=ws.id,
            branch_id=branch.id,
            title="Check mail",
            brief="",
            assignee_agent_id=shared.id,
            created_by=f"user:{u.id}",
            status="running",
        )
        office_work = Task(
            workspace_id=ws.id,
            branch_id=branch.id,
            title="Rule",
            brief="",
            assignee_agent_id=mine.id,
            created_by="system",
            status="running",
        )
        mine_task = Task(
            workspace_id=ws.id,
            branch_id=branch.id,
            title="Mine",
            brief="",
            assignee_agent_id=mine.id,
            created_by=f"user:{owner}",
            status="running",
        )
        db.add_all([given, office_work, mine_task])
        await db.commit()

        refused = [
            ToolContext(
                db=db, agent=shared, workspace=ws, task=None, person=u.id
            ),  # a member chatting
            ToolContext(
                db=db, agent=mine, workspace=ws, task=None, person=u.id
            ),  # with the owner's own AI
            ToolContext(db=db, agent=shared, workspace=ws, task=given),  # work a member gave
            ToolContext(db=db, agent=mine, workspace=ws, task=office_work),  # the office's own work
        ]
        for ctx in refused:
            for name, args in (
                ("inbox_accounts", {}),
                ("inbox_check", {}),
                ("inbox_search", {"query": "quote"}),
                ("inbox_read", {"id": "mabcdefgh", "account": "me@example.com"}),
                (
                    "inbox_draft",
                    {"mode": "new", "to": ["x@y.example.com"], "subject": "s", "body": "b"},
                ),
                ("inbox_account_settings", {"account": "work", "label": "Mine"}),
            ):
                out = await by[name].handler(ctx, args)
                assert out.startswith("Error: Only the owner"), (name, out)

        allowed = [
            ToolContext(db=db, agent=shared, workspace=ws, task=None, person=owner),
            ToolContext(db=db, agent=mine, workspace=ws, task=None, person=owner),
            ToolContext(db=db, agent=mine, workspace=ws, task=mine_task),
        ]
        for ctx in allowed:
            assert "Quote please" in await by["inbox_check"].handler(ctx, {})

    # WhatsApp guests never get these tools (runtime.TURN_DENY holds every private tool).
    from agentic.agents import runtime

    assert {t.name for t in INBOX_TOOLS} <= runtime.private_tools()
