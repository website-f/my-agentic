"""Wait for Grey Pulse reports and post each finished PDF into the chat that asked for it.

A tool that starts a report calls add(); the worker runs run() (every POLL seconds, one
delivery per report even with several workers: a short valkey lock per report). The PDF is kept
in Files (folder "Pulse reports") and sent as a WhatsApp document, or posted into the web chat.
"""

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any

from ..core.db import SessionLocal
from ..core.valkey import valkey
from . import client

log = logging.getLogger("agentic.pulse.watch")

KEY = "pulse:watch"
POLL = 20
FOLDER = "Pulse reports"
MIN_WAIT = 15 * 60
MAX_WAIT = 12 * 3600


async def add(
    workspace_id: str,
    agent_id: str,
    session_id: str | None,
    report_id: int,
    label: str,
    eta: float | None,
    person: str | None = None,
) -> None:
    now = time.time()
    wait = min(MAX_WAIT, max(MIN_WAIT, (eta or 0) * 3))
    await valkey().hset(
        KEY,
        str(int(report_id)),
        json.dumps(
            {
                "ws": workspace_id,
                "agent": agent_id,
                "session": session_id,
                "label": label,
                "person": person,
                "started": now,
                "deadline": now + wait,
            }
        ),
    )


async def pending() -> dict[int, dict[str, Any]]:
    raw = await valkey().hgetall(KEY)
    out = {}
    for k, v in raw.items():
        try:
            out[int(k)] = json.loads(v)
        except (ValueError, TypeError):
            await valkey().hdel(KEY, k)
    return out


def _name(title: str, rid: int) -> str:
    base = re.sub(
        r'[\\/:*?"<>|\x00-\x1f]+', "-", (title or f"Pulse report {rid}").replace(": ", " - ")
    ).strip()[:140]
    return base if base.lower().endswith(".pdf") else f"{base}.pdf"


async def _post(w: dict[str, Any], text: str, file_id: str | None) -> None:
    """Into the WhatsApp chat of the conversation, else into the web conversation itself."""
    from ..channels import wa_bot
    from ..models import AgentMessage, DocFile

    async with SessionLocal() as db:
        files = []
        if file_id:
            f = await db.get(DocFile, file_id)
            files = [f] if f is not None else []
        if w.get("session") and await wa_bot.send_to_session(
            db, w["ws"], w["session"], text, files
        ):
            return
        if w.get("session"):
            body = text + (f"\n\nFile: {files[0].name} ({files[0].id})" if files else "")
            db.add(
                AgentMessage(
                    workspace_id=w["ws"],
                    agent_id=w["agent"],
                    session_id=w["session"],
                    role="assistant",
                    content=body,
                    created_at=datetime.now(UTC),
                )
            )
            await db.commit()


async def save_pdf(w: dict[str, Any], rid: int, title: str, data: bytes) -> str:
    from ..documents import service as doc_service
    from ..models import Agent

    async with SessionLocal() as db:
        agent = await db.get(Agent, w["agent"])
        f = await doc_service.create_file(
            db,
            workspace_id=w["ws"],
            name=_name(title, rid),
            data=data,
            mime="application/pdf",
            created_by=f"agent:{w['agent']}",
            branch_id=agent.branch_id if agent else None,
            agent_id=w["agent"],
            source="generated",
            folder=FOLDER,
            source_path=f"grey pulse report {rid}",
            owner_user_id=w.get("person") or (agent.owner_user_id if agent else None),
            status="ready",
        )
        await db.commit()
        return f.id


async def check(rid: int, w: dict[str, Any]) -> str:
    """One look at a report: 'waiting', 'delivered', 'failed' or 'expired'."""
    try:
        rep = await client.report(rid)
    except client.PulseError as e:
        if time.time() > w["deadline"]:
            await _post(w, f"⚠️ {w['label']}: I lost track of the Grey Pulse report ({e}).", None)
            return "expired"
        return "waiting"
    status = str(rep.get("status") or "")
    title = str(rep.get("title") or w["label"])
    if status == "ready":
        data = await client.pdf(rid)
        fid = await save_pdf(w, rid, title, data)
        mins = max(1, round((time.time() - w["started"]) / 60))
        try:
            hl = client.highlights(await client.report_full(rid))
        except client.PulseError:
            hl = ""
        head = f"✅ *{title}* is ready (Grey Pulse, {mins} min)."
        await _post(w, f"{head}\n\n{hl}" if hl else f"{head} The full report is in the PDF.", fid)
        return "delivered"
    if status in ("failed", "cancelled"):
        why = rep.get("error") or status
        await _post(w, f"⚠️ {w['label']}: Grey Pulse could not finish the report: {why}", None)
        return "failed"
    if time.time() > w["deadline"]:
        await _post(
            w,
            f"⏳ {w['label']}: Grey Pulse is still working on it (report {rid}, {status}). "
            "Ask me for its status later.",
            None,
        )
        return "expired"
    return "waiting"


async def tick() -> int:
    """Look at every waiting report once. Returns how many were finished (any outcome)."""
    done = 0
    for rid, w in (await pending()).items():
        if not await valkey().set(f"{KEY}:lock:{rid}", "1", nx=True, ex=180):
            continue
        try:
            outcome = await check(rid, w)
        except Exception:  # noqa: BLE001 - one bad report must not stop the others
            log.warning("pulse report %s: delivery failed", rid, exc_info=True)
            outcome = "waiting" if time.time() < w["deadline"] else "expired"
        finally:
            await valkey().delete(f"{KEY}:lock:{rid}")
        if outcome != "waiting":
            await valkey().hdel(KEY, str(rid))
            done += 1
    return done


async def run(stop: asyncio.Event) -> None:
    while not stop.is_set():
        if client.configured():
            try:
                await tick()
            except Exception:  # noqa: BLE001 - valkey or the database briefly away
                log.warning("pulse watch tick failed", exc_info=True)
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL)
        except TimeoutError:
            pass
