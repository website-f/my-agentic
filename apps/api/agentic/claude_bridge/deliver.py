"""A finished Claude Code job's answer, posted into the chat that asked for it.

WhatsApp (the conversation is a WhatsApp chat, wa_bot.send_to_session): a short message, and
for a long answer its beginning plus the full text as a .md file in Files ("Claude Code").
The web chat: the whole answer as an assistant message (a very long one also as a file).
"""

import logging
import re
from datetime import UTC, datetime
from typing import Any

from ..core.db import SessionLocal

log = logging.getLogger("agentic.claude_bridge")

FOLDER = "Claude Code"
WA_MAX = 1500  # longer answers go to WhatsApp as their beginning + the full .md file
WEB_MAX = 30_000


def _mins(job: dict[str, Any]) -> str:
    start = job.get("started") or job.get("claimed_at") or job.get("created")
    end = job.get("finished") or start
    if not start:
        return ""
    secs = max(0, int(end - start))
    return f"{secs} s" if secs < 60 else f"{round(secs / 60)} min"


def head(text: str, limit: int) -> str:
    """The beginning of a long answer, cut at a paragraph or line when possible."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in ("\n\n", "\n", ". "):
        at = cut.rfind(sep)
        if at > limit // 2:
            return cut[:at].rstrip()
    return cut.rstrip()


def message(job: dict[str, Any], limit: int | None = None) -> tuple[str, bool]:
    """(the text, whether it was shortened)."""
    where = job.get("folder") or "?"
    took = _mins(job)
    if job.get("status") == "done":
        top = f"✅ Claude Code finished in {where}" + (f" ({took})" if took else "") + ":"
        body = (job.get("result") or "").strip() or "(no text in its answer)"
    elif job.get("status") == "expired":
        top = f"⚠️ Claude Code did not run in {where}: the laptop was away for a day."
        body = "Ask again when the laptop is on."
    else:
        top = f"⚠️ Claude Code could not finish in {where}" + (f" ({took})" if took else "") + "."
        body = (job.get("error") or "").strip() or "No reason was given."
        if job.get("result"):
            body += "\n\n" + str(job["result"]).strip()
    short = body if limit is None else head(body, limit)
    cut = short != body
    foot = f"\n\n(job {job['id']}; ask to continue it in the same folder to follow up)"
    if cut:
        foot = "\n\n...the full answer is in the attached file." + foot
    return f"{top}\n\n{short}{foot}", cut


def _name(job: dict[str, Any]) -> str:
    base = re.sub(r"[^\w\- ]+", " ", str(job.get("folder") or "")).strip()
    base = base.replace("  ", " ")[-60:] or "answer"
    return f"Claude Code - {base} - {job['id']}.md"


async def save_md(db: Any, job: dict[str, Any]) -> Any:
    from ..documents import service as doc_service
    from ..models import Agent

    agent = await db.get(Agent, job["agent"]) if job.get("agent") else None
    body = (
        f"# Claude Code: {job.get('folder')}\n\n"
        f"**Asked:** {job.get('prompt')}\n\n---\n\n{job.get('result') or job.get('error') or ''}\n"
    )
    f = await doc_service.create_file(
        db,
        workspace_id=job["ws"],
        name=_name(job),
        data=body.encode("utf-8"),
        mime="text/markdown",
        created_by=f"agent:{agent.id}" if agent else "system",
        branch_id=agent.branch_id if agent else None,
        agent_id=agent.id if agent else None,
        source="generated",
        folder=FOLDER,
        source_path=f"claude code job {job['id']}",
        owner_user_id=job.get("user"),
        status="ready",
    )
    await db.commit()
    return f


async def deliver(job: dict[str, Any]) -> str:
    """Post the job's outcome where it was asked. Returns "whatsapp", "web" or "" (nowhere:
    a job with no chat). A WhatsApp chat's conversation keeps the answer too."""
    from ..channels import wa_bot
    from ..models import AgentMessage, ChatSession

    sid = job.get("session")
    if not sid:
        return ""
    async with SessionLocal() as db:
        session = await db.get(ChatSession, sid)
        if session is None:
            return ""
        where, md = "web", None
        if (session.title or "").startswith(wa_bot.SESSION_PREFIX):
            text, cut = message(job, WA_MAX)
            md = await save_md(db, job) if cut else None
            if await wa_bot.send_to_session(db, job["ws"], sid, text, [md] if md else []):
                where = "whatsapp"
        # Kept in the conversation too, so a follow-up question there knows the answer.
        text, cut = message(job, WEB_MAX)
        if cut:
            md = md or await save_md(db, job)
            text += f"\n\nFile: {md.name} ({md.id})"
        db.add(
            AgentMessage(
                workspace_id=job["ws"],
                agent_id=job.get("agent") or session.agent_id,
                session_id=sid,
                role="assistant",
                content=text,
                meta={"claude_code_job": job["id"]},
                created_at=datetime.now(UTC),
            )
        )
        await db.commit()
        return where


async def deliver_all(jobs: list[dict[str, Any]]) -> None:
    for job in jobs:
        try:
            await deliver(job)
        except Exception:  # noqa: BLE001 - one chat that cannot be reached must not stop others
            log.warning("could not deliver Claude Code job %s", job.get("id"), exc_info=True)
