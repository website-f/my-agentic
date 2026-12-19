"""The WhatsApp (WAHA) session watchdog.

P115 (19 Nov 2026) restarted dropped sessions on the 10-minute liveness round, twice at most.
My Agentic (19 Dec 2026, the session FAILED for days: WhatsApp answered every connect with a
stream error 503 and each restart hung in STARTING; an outdated WAHA was the cause) watches
every POLL seconds from the worker (run(), one worker at a time through a valkey lock):

- WORKING: all is well; the counters and any notice reset.
- STARTING for more than STUCK_STARTING seconds: stopped and started again ("kicked").
- FAILED or STOPPED: restarted; MISSING (the gateway lost the session): created and started.
  Not given up on: the waits between tries grow (BACKOFF: 1, 2, 5, 10, 10... minutes).
- TROUBLE_AFTER tries within WINDOW: the owner hears it once (app, Telegram, email) with what
  usually fixes it: an out-of-date gateway (its version is in the notice; update WAHA), or a
  phone that was logged out (Reconnect on the WhatsApp page shows a new QR code).
- SCAN_QR_CODE after it had been connected: WhatsApp logged the phone out. Only the phone can
  fix that, so nothing is restarted; the owner is told.
- The gateway not answering for UNREACHABLE_TELL seconds: the owner is told.

decide() is the whole policy, without any I/O (tests call it directly). Logging out (dropping
a login) is never done here: that is a person's decision (Reconnect on the page).
"""

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from ..i18n import Msg
from ..models import Channel, Workspace
from . import whatsapp

log = logging.getLogger(__name__)

POLL = 60  # seconds between looks
STUCK_STARTING = 90  # seconds a session may say STARTING before it is kicked
BACKOFF = (60, 120, 300, 600)  # seconds before the 2nd, 3rd, 4th... try (then every 10 min)
WINDOW = 1800  # tries counted for the notice: the last 30 minutes
TROUBLE_AFTER = 3  # tries within WINDOW before the owner hears about it
UNREACHABLE_TELL = 900  # the gateway silent this long: the owner hears about it
LOCK = "wa:watch:lock"
DOWN = ("FAILED", "STOPPED")

# Kept for older callers and notes: the watchdog no longer stops trying after this many.
MAX_RESTARTS = 2


@dataclass
class Step:
    action: str = "none"  # none | restart | kick | start
    tell: str = ""  # "" | scan | trouble | unreachable


def decide(state: dict[str, Any], status: str, now: float) -> tuple[Step, dict[str, Any]]:
    """What to do about a session seen in `status` at `now` (epoch seconds), and the channel
    state to keep. Only the w_* keys, needs_scan and restarts are the watchdog's own."""
    s = dict(state)
    if s.get("w_status") != status:
        s["w_status"], s["w_since"] = status, now
    since = float(s["w_since"]) if s.get("w_since") is not None else now
    recent = [float(t) for t in s.get("w_recent") or [] if now - float(t) < WINDOW]
    step = Step()

    if status == "WORKING":
        for k in ("w_tries", "w_next", "w_told", "needs_scan"):
            s.pop(k, None)
        s["w_was_working"] = True
        s["restarts"] = 0
        recent = []
    elif status == "UNREACHABLE":
        if now - since >= UNREACHABLE_TELL and s.get("w_told") != "unreachable":
            step.tell = "unreachable"
    elif status == "SCAN_QR_CODE":
        if s.get("w_was_working"):
            s["needs_scan"] = True
            if s.get("w_told") != "scan":
                step.tell = "scan"
    elif status in (*DOWN, "MISSING") or (status == "STARTING" and now - since >= STUCK_STARTING):
        if now >= float(s.get("w_next") or 0):
            step.action = (
                "start" if status == "MISSING" else "kick" if status == "STARTING" else "restart"
            )
            tries = int(s.get("w_tries") or 0) + 1
            s["w_tries"] = s["restarts"] = tries
            s["w_next"] = now + BACKOFF[min(tries - 1, len(BACKOFF) - 1)]
            recent.append(now)
            if status == "STARTING":
                s["w_since"] = now  # give the kicked session its own STUCK_STARTING
        if len(recent) >= TROUBLE_AFTER and s.get("w_told") not in ("trouble", "scan"):
            step.tell = "trouble"
    s["w_recent"] = recent
    if step.tell:
        s["w_told"] = step.tell
    return step, s


def _today(ws: Workspace | None) -> str:
    from ..teams.budget import periods

    return periods(ws.timezone if ws else "Asia/Kuala_Lumpur").day


async def _notify(db: AsyncSession, ch: Channel, kind: str, title: Msg, body: Msg) -> list[str]:
    """Everyone who manages channels (the owner) hears it, once a day per channel and kind."""
    from . import deliver  # late: deliver imports the agents

    ws = await db.get(Workspace, ch.workspace_id)
    return await deliver.notify_people(
        db,
        ch.workspace_id,
        title,
        body,
        "/whatsapp",
        dedupe=f"wa-{kind}:{ch.id}:{_today(ws)}",
        perm="channels.manage",
        event="approvals",
    )


async def _tell(db: AsyncSession, ch: Channel, number: str, why: Msg) -> list[str]:
    """P115's notice: the phone has to scan a new code."""
    return await _notify(
        db,
        ch,
        "down",
        Msg("The office WhatsApp is disconnected"),
        Msg(
            "{why} Open Channels and press Start the session: it reconnects, or shows a new QR "
            "code to scan with the office phone ({number}).",
            why=why,
            number=number or "?",
        ),
    )


async def gateway_note(cfg: whatsapp.Config) -> tuple[str, bool]:
    """("WAHA 2026.12.1", outdated?) for a notice; ("", False) when the gateway does not say."""
    try:
        v = await whatsapp.waha_version(cfg)
    except Exception:  # noqa: BLE001
        v = None
    if not v:
        return "", False
    age = whatsapp.version_age_months(v["version"])
    return f"WAHA {v['version']}", age is not None and age >= whatsapp.OUTDATED_MONTHS


async def _tell_trouble(
    db: AsyncSession, ch: Channel, cfg: whatsapp.Config, status: str, tries: int
) -> list[str]:
    version, old = await gateway_note(cfg)
    hint = (
        Msg(
            "The WhatsApp gateway ({version}) is out of date: WhatsApp refuses old versions. "
            "Update WAHA (pull the newest devlikeapro/waha image and restart it); the phone "
            "stays logged in.",
            version=version,
        )
        if old
        else Msg(
            "The WhatsApp gateway may be out of date (update WAHA: pull the newest "
            "devlikeapro/waha image and restart it). If WhatsApp logged the phone out, press "
            "Reconnect on the WhatsApp page and scan the new QR code."
        )
    )
    return await _notify(
        db,
        ch,
        "trouble",
        Msg("WhatsApp keeps failing to connect"),
        Msg(
            "The session is {status} and {n} restarts in the last 30 minutes did not bring it "
            "back. {hint}",
            status=status,
            n=tries,
            hint=hint,
        ),
    )


async def _act(cfg: whatsapp.Config, ch: Channel, action: str) -> None:
    if action == "kick":
        await whatsapp.waha_kick(cfg)
    elif action == "start":
        from ..api.routers.whatsapp import waha_hook  # late: the router imports this package

        await whatsapp.waha_start(cfg, waha_hook(ch.id), recover=False)
    else:
        try:
            await whatsapp.waha_restart(cfg)
        except whatsapp.WhatsAppError as e:
            if e.status != 404:
                raise
            await whatsapp.waha_kick(cfg)


async def watch(db: AsyncSession, now: float | None = None) -> dict[str, int]:
    """One look at every enabled WAHA channel."""
    out = {"wa_checked": 0, "wa_restarted": 0, "wa_down": 0}
    ids: list[str] = []
    rows = (
        await db.scalars(
            select(Channel).where(Channel.kind == "whatsapp", Channel.enabled.is_(True))
        )
    ).all()
    for ch in rows:
        try:
            from .deliver import channel_token

            cfg = whatsapp.Config.load(channel_token(ch))
        except Exception:  # noqa: BLE001 - a channel we cannot read is not ours to fix
            log.warning("WhatsApp channel %s: settings unreadable", ch.id)
            continue
        if cfg.provider != "waha":
            continue
        try:
            st = await whatsapp.waha_status(cfg)
            status = str(st["status"])
        except Exception:  # noqa: BLE001 - the gateway is down: counted, told after a while
            status = "UNREACHABLE"
        out["wa_checked"] += 1
        state: dict[str, Any] = dict(ch.state or {})
        step, state = decide(state, status, now if now is not None else time.time())
        if step.action != "none":
            try:
                await _act(cfg, ch, step.action)
                out["wa_restarted"] += 1
                log.info("WhatsApp %s: %s (%s)", ch.id, step.action, status)
            except Exception:  # noqa: BLE001
                log.warning("WhatsApp %s: %s failed", ch.id, step.action, exc_info=True)
        if step.tell:
            number = str(state.get("number") or "")
            try:
                if step.tell == "scan":
                    ids += await _tell(
                        db,
                        ch,
                        number,
                        Msg(
                            "WhatsApp logged the office phone out (the linked device was removed)."
                        ),
                    )
                elif step.tell == "trouble":
                    ids += await _tell_trouble(
                        db, ch, cfg, status, len(state.get("w_recent") or [])
                    )
                else:
                    ids += await _notify(
                        db,
                        ch,
                        "unreachable",
                        Msg("The WhatsApp gateway is not answering"),
                        Msg(
                            "WAHA has not answered for 15 minutes, so WhatsApp messages are not "
                            "coming in. Check that the WAHA container is running."
                        ),
                    )
                out["wa_down"] += 1
            except Exception:  # noqa: BLE001 - a notice never breaks the round
                log.warning("could not tell about WhatsApp %s", ch.id, exc_info=True)
        if status != "UNREACHABLE":
            state["status"] = status
        state["checked_at"] = datetime.now(UTC).isoformat()
        ch.state = state
        flag_modified(ch, "state")
        await db.commit()
    if ids:
        from .deliver import start

        await start(ids)
    return out


async def tick() -> dict[str, int]:
    """watch() once, unless another worker looked within the last POLL seconds."""
    from ..core.db import SessionLocal
    from ..core.valkey import valkey

    if not await valkey().set(LOCK, "1", nx=True, ex=max(10, POLL - 5)):
        return {}
    async with SessionLocal() as db:
        return await watch(db)


async def run(stop: asyncio.Event) -> None:
    """The worker's loop (workflows/worker.py)."""
    while not stop.is_set():
        try:
            await tick()
        except Exception:  # noqa: BLE001 - valkey or the database briefly away
            log.warning("WhatsApp watch tick failed", exc_info=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=POLL)


def summary(state: dict[str, Any] | None) -> dict[str, Any]:
    """The watchdog's view for the page: tries, notice given, needs a scan."""
    s = state or {}
    return {
        "tries": int(s.get("w_tries") or 0),
        "recent": len(s.get("w_recent") or []),
        "told": s.get("w_told") or None,
        "needs_scan": bool(s.get("needs_scan")),
        "next_at": (
            datetime.fromtimestamp(float(s["w_next"]), UTC).isoformat() if s.get("w_next") else None
        ),
    }
