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

    async def start_post(url, lang="en", comments_max=300):
        calls["post"] = (url, lang, comments_max)
        return {"id": 41, "status": "queued", "eta_s": 150}

    async def start_topic(query, topic_id=None, days=30, lang="en"):
        calls["topic"] = (query, topic_id, days, lang)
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
