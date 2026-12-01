# ruff: noqa: E501
"""My Agentic: Grey Pulse social-media reports (post and topic) started from a chat, with the
estimated time at once and the PDF posted into the same chat when Pulse finishes."""

import pytest
from sqlalchemy import select

from agentic.agents.tools import TOOLS, ToolContext
from agentic.channels import wa_bot
from agentic.core.config import settings
from agentic.core.db import SessionLocal
from agentic.core.valkey import valkey
from agentic.models import Agent, AgentMessage, ChatSession, DocFile, User, Workspace
from agentic.pulse import client as pulse_client
from agentic.pulse import watch

from .test_agents import llm, new_agent, office, temporal  # noqa: F401

FB = "https://www.facebook.com/share/1CD6vwjZRp/"


@pytest.fixture
def pulse(monkeypatch):
    monkeypatch.setattr(settings, "pulse_url", "https://pulse.fake")
    monkeypatch.setattr(settings, "pulse_api_key", "pk_test")
    calls = {}

    async def start_post(url, lang="en", comments_max=300, refresh=False):
        calls["post"] = (url, lang, comments_max)
        calls["refresh"] = refresh
        if calls.get("reuse_ready") and not refresh:
            return {"id": 26, "status": "ready", "title": "Analisis hantaran: Dato Contoh - 28 November 2026", "reused": True, "age_s": 7300}
        if calls.get("reuse_live") and not refresh:
            return {"id": 27, "status": "building", "reused": True, "age_s": 30, "eta_s": 60}
        return {"id": 41, "status": "queued", "eta_s": 150, "reused": False}

    async def start_topic(query, topic_id=None, days=30, lang="en", refresh=False):
        calls["topic"] = (query, topic_id, days, lang)
        if calls.get("topic_ready") and not refresh:
            return {"product_id": 50, "topic_id": 9, "topic_name": "Banjir Kelantan", "status": "ready", "reused": True, "age_s": 600, "eta_s": 0, "days": 30}
        return {"product_id": 42, "topic_id": 9, "topic_name": "Banjir Kelantan", "created_topic": True, "eta_s": 5400, "status": "queued", "note": "Collecting first."}

    monkeypatch.setattr(pulse_client, "start_post_report", start_post)
    monkeypatch.setattr(pulse_client, "start_topic_report", start_topic)
    return calls


async def _ctx(db, agent_id: str, session_id: str | None = None) -> ToolContext:
    ws = await db.scalar(select(Workspace))
    agent = await db.get(Agent, agent_id)
    return ToolContext(db=db, agent=agent, workspace=ws, task=None, session_id=session_id)


async def _session(db, agent_id: str, title: str = "Chat") -> str:
    ws = await db.scalar(select(Workspace))
    user = await db.scalar(select(User))
    s = ChatSession(workspace_id=ws.id, agent_id=agent_id, user_id=user.id, title=title)
    db.add(s)
    await db.commit()
    return s.id


def test_links_and_estimated_times():
    text = f"analyze this post {FB}. also https://vt.tiktok.com/ZSabc/ and https://example.com/x"
    assert pulse_client.social_links(text) == [FB, "https://vt.tiktok.com/ZSabc/"]
    assert pulse_client.social_links("https://youtu.be/abc and https://x.com/a/status/1")
    assert pulse_client.eta_text(150) == "about 2 minutes" and pulse_client.eta_text(40) == "about 1 minute"
    assert pulse_client.eta_text(5400) == "about 1 hour 30 minutes" and pulse_client.eta_text(None) == "a few minutes"
    assert pulse_client.eta_seconds({"eta_s": 90}) == 90 and pulse_client.eta_seconds({"remaining_s": 30}) == 30


async def test_a_post_link_starts_a_pulse_report_and_tells_the_estimated_time(client, llm, temporal, pulse):
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    await valkey().delete(watch.KEY)
    async with SessionLocal() as db:
        sid = await _session(db, a["id"])
        ctx = await _ctx(db, a["id"], sid)
        out = await TOOLS["social_media_report"].handler(ctx, {"url": f"tolong analisa {FB}", "lang": "ms"})
        assert "report 41" in out and "about 2 minutes" in out and "do not fetch the link another way" in out
        assert pulse["post"] == (FB, "ms", 300)
        waiting = await watch.pending()
        assert waiting[41]["session"] == sid and waiting[41]["agent"] == a["id"]

        out = await TOOLS["social_topic_report"].handler(ctx, {"topic": "banjir kelantan", "days": 7})
        assert "NEW topic" in out and "about 1 hour 30 minutes" in out and "Collecting first." in out
        assert pulse["topic"] == ("banjir kelantan", None, 7, "en")
        assert 42 in await watch.pending()
        assert (await TOOLS["social_media_report"].handler(ctx, {"url": "https://example.com/a"})).startswith("Error: give the link")

        # plain fetching of a social link is turned over to Pulse
        assert "social_media_report" in await TOOLS["web_fetch"].handler(ctx, {"url": FB})
    await valkey().delete(watch.KEY)


async def test_without_a_pulse_key_the_tools_say_so(client, llm, temporal, monkeypatch):
    monkeypatch.setattr(settings, "pulse_api_key", "")
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    async with SessionLocal() as db:
        ctx = await _ctx(db, a["id"])
        assert "not connected" in await TOOLS["social_media_report"].handler(ctx, {"url": FB})


async def test_a_finished_report_is_saved_and_posted_into_the_chat(client, llm, temporal, pulse, monkeypatch):
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    await valkey().delete(watch.KEY)
    sent = []

    async def to_wa(db, ws_id, session_id, text, files):
        sent.append((session_id, text, [f.name for f in files]))
        return session_id.endswith("wa")  # never: the web chat path below

    monkeypatch.setattr(wa_bot, "send_to_session", to_wa)
    states = {41: {"status": "building", "title": "Post analysis: Dato Nik Amar"}}

    async def report(rid):
        return states[rid]

    async def pdf(rid):
        return b"%PDF-1.4 fake"

    monkeypatch.setattr(pulse_client, "report", report)
    monkeypatch.setattr(pulse_client, "pdf", pdf)
    async with SessionLocal() as db:
        sid = await _session(db, a["id"])
        ws = await db.scalar(select(Workspace))
    await watch.add(ws.id, a["id"], sid, 41, "Post analysis", 150)
    assert await watch.tick() == 0 and 41 in await watch.pending()  # still building

    states[41] = {"status": "ready", "title": "Post analysis: Dato Nik Amar"}
    assert await watch.tick() == 1 and 41 not in await watch.pending()
    assert sent and sent[0][2] == ["Post analysis - Dato Nik Amar.pdf"]
    async with SessionLocal() as db:
        f = await db.scalar(select(DocFile).where(DocFile.folder == "Pulse reports"))
        assert f is not None and f.mime == "application/pdf" and f.agent_id == a["id"]
        msg = await db.scalar(select(AgentMessage).where(AgentMessage.session_id == sid, AgentMessage.role == "assistant"))
        assert "is ready" in msg.content and f.id in msg.content

    # a failed report says why
    states[43] = {"status": "failed", "error": "the post is private or removed"}
    await watch.add(ws.id, a["id"], sid, 43, "Post analysis", 150)
    assert await watch.tick() == 1
    assert "private or removed" in sent[-1][1]
    await valkey().delete(watch.KEY)


async def test_send_to_session_only_for_whatsapp_conversations(client, llm, temporal):
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    async with SessionLocal() as db:
        ws = await db.scalar(select(Workspace))
        sid = await _session(db, a["id"], "Planning")
        assert await wa_bot.send_to_session(db, ws.id, sid, "hello", []) is False
        sid = await _session(db, a["id"], "WhatsApp chat 60123@c.us")
        assert await wa_bot.send_to_session(db, ws.id, sid, "hello", []) is False  # no WhatsApp channel here


def test_the_topic_report_is_the_owners_and_the_post_report_is_for_assistant_access():
    from agentic.agents import runtime

    assert "social_topic_report" in runtime.private_tools()
    assert "social_media_report" not in runtime.private_tools()


async def test_the_same_post_or_topic_again_gives_the_existing_report_at_once(client, llm, temporal, pulse, monkeypatch):
    o = await office(client)
    a = await new_agent(client, o, "Chief", "Management")
    await valkey().delete(watch.KEY)
    fetched = []

    async def pdf(rid):
        fetched.append(rid)
        return b"%PDF-1.4 old report"

    monkeypatch.setattr(pulse_client, "pdf", pdf)
    async with SessionLocal() as db:
        sid = await _session(db, a["id"])
        ctx = await _ctx(db, a["id"], sid)
        pulse["reuse_ready"] = True
        out = await TOOLS["social_media_report"].handler(ctx, {"url": FB})
        assert "already has this report" in out and "2 hours ago" in out and "NOT run again" in out
        fid = out.split("file ")[1].split(".")[0]
        f = await db.get(DocFile, fid)
        assert f.folder == "Pulse reports" and f.agent_id == a["id"] and fetched == [26]
        assert await wa_bot._attached(sid) == [fid]  # handed to the WhatsApp answer, named or not
        assert 26 not in await watch.pending() and pulse["refresh"] is False
        # asked a third time: the same file from Files, no download
        out = await TOOLS["social_media_report"].handler(ctx, {"url": FB})
        assert fid in out and fetched == [26]
        # an update is asked for: a new run
        out = await TOOLS["social_media_report"].handler(ctx, {"url": FB, "refresh": True})
        assert "started the post analysis" in out and pulse["refresh"] is True and 41 in await watch.pending()
        # one still being built is followed, not started again
        pulse["reuse_ready"], pulse["reuse_live"] = False, True
        out = await TOOLS["social_media_report"].handler(ctx, {"url": FB})
        assert "already making this report" in out and 27 in await watch.pending()
        # a topic with a ready report
        pulse["topic_ready"] = True
        out = await TOOLS["social_topic_report"].handler(ctx, {"topic": "banjir kelantan"})
        assert "already has this report" in out and "last 30 days" in out and fetched[-1] == 50
    await valkey().delete(watch.KEY)


def test_age_text():
    assert pulse_client.age_text(30) == "just now" and pulse_client.age_text(600) == "10 minutes ago"
    assert pulse_client.age_text(7300) == "2 hours ago" and pulse_client.age_text(3 * 86400) == "3 days ago"


async def test_a_file_a_tool_hands_over_goes_with_the_answer_even_when_the_reply_does_not_name_it(client, monkeypatch):
    """The bug of 28 Nov: an existing Pulse PDF (made in an earlier turn) was not attached in a group because the
    AI's reply named it by title, not by id."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from agentic.channels import whatsapp
    from agentic.documents import service as doc_service
    from agentic.models import Channel

    from .test_mine_inbox_whatsapp import _wa_setup

    ch_id, _ = await _wa_setup(client)
    sent = []

    async def fake_file(cfg, chat, data, mime, name, reply_to=""):
        sent.append((chat, name))

    monkeypatch.setattr(whatsapp, "waha_send_file", fake_file)
    async with SessionLocal() as db:
        ch = await db.get(Channel, ch_id)
        agent = SimpleNamespace(id="ag_none")  # this turn made no file of its own
        old = await doc_service.create_file(db, workspace_id=ch.workspace_id, name="Analisis hantaran.pdf", data=b"%PDF-1.4 x", mime="application/pdf", created_by="system", status="ready")
        await db.commit()
        since = datetime.now(UTC)
        reply = "The PDF report is attached here: Analisis hantaran"
        assert await wa_bot._send_files(db, ch, "120363@g.us", agent, since, reply, "", "cs_x") == 0  # the old bug
        await wa_bot.attach("cs_x", old.id)
        assert await wa_bot._send_files(db, ch, "120363@g.us", agent, since, reply, "", "cs_x") == 1
        assert sent == [("120363@g.us", "Analisis hantaran.pdf")]
        assert await wa_bot._send_files(db, ch, "120363@g.us", agent, since, reply, "", "cs_x") == 0  # once only


def test_highlights_from_a_post_report_and_from_a_summary_block():
    post = {"lang": "en", "data": {
        "author": {"named": True, "name": "Public Page"},
        "text": {"one_line": "Mixed reactions, more opposition.", "claims": ["Parliament may dissolve in December."], "risks": ["1 hateful comment."]},
        "stats": {"n": 100, "sent": {"pos": 38, "neu": 26, "neg": 36}, "stance": {"support": 38, "oppose": 46},
                  "engagement": {"comments": 400}, "themes": [{"label": "Prayers and hope", "n": 30}, {"label": "Party support", "n": 20}]},
    }}
    hl = pulse_client.highlights(post)
    assert "By: Public Page" in hl and "100 of 400 comments read" in hl and "38% positive" in hl
    assert "1. Prayers and hope (30%)" in hl and "support 38%, oppose 46%" in hl and hl.endswith("The full report is in the PDF.")
    brief = {"lang": "ms", "data": {"summary": {"headline": "Sentimen bercampur", "sentiment": {"positive": "40%", "neutral": "30%", "negative": "30%"},
                                                "top_themes": [{"name": "Harga", "share": "25%"}], "key_points": ["Isu harga paling banyak"], "risk": "Rendah"}}}
    hb = pulse_client.highlights(brief)
    assert "*Ringkasnya:* Sentimen bercampur" in hb and "1. Harga (25%)" in hb and "Laporan penuh dalam PDF." in hb
    assert pulse_client.highlights({"data": {}}) == ""


def test_highlights_read_pulse_summary_v2_with_counts_reactions_and_engagement():
    rep = {"lang": "en", "data": {"summary": {
        "kind": "post", "author": "Malay Mail", "headline": "Mostly critical.",
        "sentiment": {"base": 53, "positive": {"n": 2, "pct": 4}, "neutral": {"n": 11, "pct": 21}, "negative": {"n": 40, "pct": 75}},
        "engagement": {"likes": 195, "comments": 87, "shares": 8, "views": 0}, "reactions": {"haha": 114, "like": 72, "anger": 4},
        "top_themes": [{"name": "Seat allocation", "share": 32}], "key_points": ["6 comments ask questions."], "risk": "Low."}}}
    hl = pulse_client.highlights(rep)
    assert "By: Malay Mail" in hl and "195 reactions · 87 comments · 8 shares" in hl
    assert "(53 of 87 comments read): 👍 4% positive" in hl and "👎 75% negative" in hl and "😆 114 👍 72 😡 4" in hl
    assert "1. Seat allocation (32%)" in hl and "• 6 comments ask questions." in hl
