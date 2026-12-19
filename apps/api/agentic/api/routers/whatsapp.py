"""WhatsApp channel (P16): connect the office number (WAHA or Meta Cloud API), watch its
status and login QR, send a test, and receive messages through signed webhooks."""

import contextlib
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...channels import deliver, wa_bot, wa_watch, whatsapp
from ...core import crypto
from ...core.config import settings
from ...core.db import SessionLocal, get_db
from ...core.ids import new_id
from ...core.security import can
from ...i18n import tr
from ...models import Channel, ChannelLink
from ...services import audit
from ...workflows import whatsapp_workflows
from ..deps import Principal, api_error, require

router = APIRouter(prefix="/api", tags=["whatsapp"])
log = logging.getLogger("agentic.api.whatsapp")


class WhatsAppIn(BaseModel):
    provider: str = Field(pattern="^(waha|meta)$")
    name: str | None = Field(default=None, max_length=120)
    # WAHA
    base_url: str | None = Field(default=None, max_length=300)
    api_key: str | None = Field(default=None, max_length=300)
    session: str | None = Field(default=None, max_length=60, pattern=r"^[A-Za-z0-9_-]+$")
    # Meta
    phone_number_id: str | None = Field(default=None, max_length=60)
    token: str | None = Field(default=None, max_length=1000)
    app_secret: str | None = Field(default=None, max_length=200)
    template: str | None = Field(default=None, max_length=120)
    template_lang: str | None = Field(default=None, max_length=12)


def _cfg(ch: Channel) -> whatsapp.Config:
    return whatsapp.Config.load(crypto.decrypt(ch.config_enc, f"channel:{ch.id}"))


def _save(ch: Channel, cfg: whatsapp.Config) -> None:
    ch.config_enc = crypto.encrypt(cfg.dump(), f"channel:{ch.id}")


def waha_hook(ch_id: str) -> str:
    return f"{settings.internal_api_url.rstrip('/')}/api/whatsapp/hook/waha/{ch_id}"


def meta_hook(ch_id: str) -> str:
    return f"{settings.public_url.rstrip('/')}/api/whatsapp/hook/meta/{ch_id}"


async def _wa_channel(db: AsyncSession, principal: Principal, channel_id: str) -> Channel:
    ch = await db.get(Channel, channel_id)
    if ch is None or ch.workspace_id != principal.workspace_id or ch.kind != "whatsapp":
        raise api_error(status.HTTP_404_NOT_FOUND, "channel_not_found", "That channel is not here.")
    return ch


STATE_FRESH = timedelta(minutes=5)  # a stored WORKING older than this is checked again


async def refresh_state(db: AsyncSession, ch: Channel, *, force: bool = False) -> dict[str, Any]:
    """The stored channel state, re-checked with the gateway when it may be wrong.

    Status webhooks can be lost (WAHA reports WORKING while the api is still starting), so
    a stored state that is not WORKING, or is older than STATE_FRESH, is asked for again.
    """
    state = dict(ch.state or {})
    checked = state.get("checked_at")
    fresh = (
        state.get("status") == "WORKING"
        and checked
        and datetime.now(UTC) - datetime.fromisoformat(checked) < STATE_FRESH
    )
    if fresh and not force:
        return state
    cfg = _cfg(ch)
    st = await _status(ch, cfg, with_qr=False)
    if st["status"] == "UNREACHABLE" and state.get("status"):
        return state  # the gateway is restarting: keep what we knew
    state.update(
        status=st["status"],
        provider=cfg.provider,
        checked_at=datetime.now(UTC).isoformat(),
        **({"number": st["number"]} if st.get("number") else {}),
    )
    ch.state = state
    await db.commit()
    if cfg.provider == "waha" and st["status"] == "WORKING":
        try:  # a lost webhook may also mean an old webhook config
            await whatsapp.waha_ensure_webhook(cfg, waha_hook(ch.id))
        except Exception:  # noqa: BLE001 - next check tries again
            log.info("could not update the WAHA webhook for %s", ch.id)
    return state


async def _status(ch: Channel, cfg: whatsapp.Config, with_qr: bool = True) -> dict[str, Any]:
    """Live state: connected or not, the number, and the QR while waiting to be scanned."""
    out: dict[str, Any] = {
        "provider": cfg.provider,
        "status": "UNKNOWN",
        "number": None,
        "qr": None,
    }
    try:
        if cfg.provider == "waha":
            st = await whatsapp.waha_status(cfg)
            out["status"] = st["status"]
            me = st.get("me") or {}
            out["number"] = (me.get("id") or "").split("@")[0] or None
            out["display"] = me.get("pushName")
            if with_qr and st["status"] == "SCAN_QR_CODE":
                try:  # the code can be between two refreshes: the next poll gets it
                    out["qr"] = await whatsapp.waha_qr(cfg)
                except whatsapp.WhatsAppError:
                    out["qr"] = None
        else:
            info = await whatsapp.meta_check(cfg)
            out["status"] = "WORKING"
            out["number"] = whatsapp.digits(info.get("display_phone_number", "")) or None
            out["display"] = info.get("verified_name")
    except whatsapp.WhatsAppError as e:
        out["status"], out["error"] = "FAILED", str(e)[:300]
    except Exception as e:  # noqa: BLE001 - the gateway is down or unreachable
        out["status"] = "UNREACHABLE"
        out["error"] = (
            f"Could not reach {'WAHA' if cfg.provider == 'waha' else 'Meta'}: "
            f"{e.__class__.__name__}"
        )
    return out


@router.post("/channels/whatsapp", status_code=status.HTTP_201_CREATED)
async def add_whatsapp(
    body: WhatsAppIn,
    principal: Principal = Depends(require("channels.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if await db.scalar(
        select(Channel.id).where(
            Channel.workspace_id == principal.workspace_id, Channel.kind == "whatsapp"
        )
    ):
        raise api_error(
            status.HTTP_409_CONFLICT, "exists", "WhatsApp is already connected. Remove it first."
        )
    cid = new_id("ch")
    if body.provider == "waha":
        cfg = whatsapp.Config(
            provider="waha",
            base_url=(body.base_url or settings.waha_url).strip(),
            api_key=(body.api_key or settings.waha_api_key).strip(),
            session=body.session or "default",
            webhook_secret=secrets.token_urlsafe(32),
        )
    else:
        if not (body.phone_number_id and body.token and body.app_secret):
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "missing",
                "The Meta Cloud API needs the phone number id, a permanent token and "
                "the app secret.",
            )
        cfg = whatsapp.Config(
            provider="meta",
            phone_number_id=body.phone_number_id.strip(),
            token=body.token.strip(),
            app_secret=body.app_secret.strip(),
            verify_token=secrets.token_urlsafe(18),
            template=(body.template or "").strip(),
            template_lang=(body.template_lang or "en").strip(),
        )
    ch = Channel(
        id=cid,
        workspace_id=principal.workspace_id,
        kind="whatsapp",
        name=body.name or ("WhatsApp (WAHA)" if cfg.provider == "waha" else "WhatsApp Business"),
        config_enc="",
        state={"provider": cfg.provider},
        enabled=True,
    )
    _save(ch, cfg)
    db.add(ch)
    await db.commit()
    st: dict[str, Any] = {}
    if cfg.provider == "waha":
        try:
            await whatsapp.waha_start(cfg, waha_hook(cid))
        except Exception as e:  # noqa: BLE001 - saved anyway; the page shows the error and a retry
            ch.state = {**ch.state, "last_error": f"Could not start the WAHA session: {e}"[:300]}
            await db.commit()
    st = await _status(ch, cfg)
    ch.state = {**ch.state, "number": st.get("number"), "status": st["status"]}
    await db.commit()
    return {"id": ch.id, **st}


@router.get("/channels/{channel_id}/whatsapp")
async def whatsapp_status(
    channel_id: str,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch = await _wa_channel(db, principal, channel_id)
    cfg = _cfg(ch)
    manage = can(principal.role, "channels.manage")
    st = await _status(ch, cfg, with_qr=manage)
    if cfg.provider == "waha" and st["status"] == "WORKING":
        try:  # sessions made by an older version listen to fewer events
            await whatsapp.waha_ensure_webhook(cfg, waha_hook(ch.id))
        except Exception:  # noqa: BLE001 - next status check tries again
            log.info("could not update the WAHA webhook for %s", ch.id)
    if st["status"] != "UNREACHABLE":  # keep the stored state in step with what we saw
        ch.state = {
            **(ch.state or {}),
            "status": st["status"],
            "provider": cfg.provider,
            "checked_at": datetime.now(UTC).isoformat(),
            **({"number": st["number"]} if st.get("number") else {}),
        }
        await db.commit()
    out = {**st, "id": ch.id, "name": ch.name, "enabled": ch.enabled}
    if not manage:
        # P92: the office number to link to once it works; the gateway and its errors are for
        # whoever runs the channels.
        out.pop("error", None)
        out["provider"] = None
        if out.get("status") != "WORKING":
            out["number"] = None
    if manage:
        out["webhook_url"] = waha_hook(ch.id) if cfg.provider == "waha" else meta_hook(ch.id)
        if cfg.provider == "meta":
            out["verify_token"] = cfg.verify_token
            out["template"] = cfg.template
        else:
            out["base_url"], out["session"] = cfg.base_url, cfg.session
            out["gateway"] = await gateway_info(cfg) if st["status"] != "UNREACHABLE" else None
            out["watch"] = wa_watch.summary(ch.state)
    return out


async def gateway_info(cfg: whatsapp.Config) -> dict[str, Any] | None:
    """My Agentic: the WAHA version, and whether it is old enough to start failing. Never
    holds up a status answer: a gateway slower than 3 s says nothing this time."""
    import asyncio

    try:
        v = await asyncio.wait_for(whatsapp.waha_version(cfg), timeout=3)
    except Exception:  # noqa: BLE001 - slow or down: unknown
        v = None
    if not v:
        return None
    age = whatsapp.version_age_months(v["version"])
    return {**v, "age_months": age, "outdated": age is not None and age >= whatsapp.OUTDATED_MONTHS}


def _fresh_watch(ch: Channel, status_now: str, *, scanning: bool) -> None:
    """A person acted on the session: the watchdog starts counting again (no stale notice).
    `scanning`: a new QR is on its way, so its SCAN_QR_CODE is not a logout."""
    import time

    state = {
        k: v
        for k, v in (ch.state or {}).items()
        if k not in ("w_tries", "w_next", "w_recent", "w_told", "needs_scan", "restarts")
    }
    state.update(w_status=status_now, w_since=time.time())
    if scanning:
        state["w_was_working"] = False
    ch.state = state


async def _session_out(db: AsyncSession, ch: Channel, cfg: whatsapp.Config) -> dict[str, Any]:
    out = await _status(ch, cfg)
    if out["status"] != "UNREACHABLE":
        ch.state = {
            **(ch.state or {}),
            "status": out["status"],
            "checked_at": datetime.now(UTC).isoformat(),
            **({"number": out["number"]} if out.get("number") else {}),
        }
    await db.commit()
    return out


@router.post("/channels/{channel_id}/whatsapp/restart")
async def whatsapp_restart(
    channel_id: str,
    principal: Principal = Depends(require("channels.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """My Agentic: restart the session on its current login (no new QR). Answers at once;
    the page polls the status while it comes back."""
    ch = await _wa_channel(db, principal, channel_id)
    cfg = _cfg(ch)
    if cfg.provider != "waha":
        raise api_error(
            status.HTTP_400_BAD_REQUEST, "not_waha", "Only WAHA sessions are started here."
        )
    try:
        now = (await whatsapp.waha_status(cfg))["status"]
        if now == "MISSING":
            await whatsapp.waha_start(cfg, waha_hook(ch.id), recover=False)
        elif now == "STARTING":
            await whatsapp.waha_kick(cfg)
        else:
            try:
                await whatsapp.waha_restart(cfg)
            except whatsapp.WhatsAppError:
                await whatsapp.waha_kick(cfg)
    except Exception as e:  # noqa: BLE001
        raise api_error(status.HTTP_502_BAD_GATEWAY, "waha_failed", f"WAHA: {e}"[:300]) from e
    _fresh_watch(ch, "STARTING", scanning=False)
    await audit.record(
        db, principal.workspace_id, principal.actor, "whatsapp.session_restarted", target=ch.id
    )
    return await _session_out(db, ch, cfg)


@router.post("/channels/{channel_id}/whatsapp/reconnect")
async def whatsapp_reconnect(
    channel_id: str,
    principal: Principal = Depends(require("channels.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """My Agentic: drop the login and start fresh: a new QR code for the phone to scan."""
    ch = await _wa_channel(db, principal, channel_id)
    cfg = _cfg(ch)
    if cfg.provider != "waha":
        raise api_error(
            status.HTTP_400_BAD_REQUEST, "not_waha", "Only WAHA sessions are started here."
        )
    try:
        with contextlib.suppress(whatsapp.WhatsAppError):
            await whatsapp.waha_logout(cfg)
        await whatsapp.waha_start(cfg, waha_hook(ch.id), recover=False)
    except Exception as e:  # noqa: BLE001
        raise api_error(status.HTTP_502_BAD_GATEWAY, "waha_failed", f"WAHA: {e}"[:300]) from e
    _fresh_watch(ch, "STARTING", scanning=True)
    await audit.record(
        db, principal.workspace_id, principal.actor, "whatsapp.session_reconnected", target=ch.id
    )
    return await _session_out(db, ch, cfg)


@router.post("/channels/{channel_id}/whatsapp/start")
async def whatsapp_start(
    channel_id: str,
    principal: Principal = Depends(require("channels.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch = await _wa_channel(db, principal, channel_id)
    cfg = _cfg(ch)
    if cfg.provider != "waha":
        raise api_error(
            status.HTTP_400_BAD_REQUEST, "not_waha", "Only WAHA sessions are started here."
        )
    try:
        started = await whatsapp.waha_start(cfg, waha_hook(ch.id))
    except Exception as e:  # noqa: BLE001
        raise api_error(status.HTTP_502_BAD_GATEWAY, "waha_failed", f"WAHA: {e}"[:300]) from e
    out = await _status(ch, cfg)
    # P115: a FAILED session was recovered; `rescan` = its login was dead, scan the new QR.
    out["rescan"] = bool(started.get("rescan"))
    _fresh_watch(ch, out["status"], scanning=out["rescan"])
    if out["status"] == "WORKING":
        ch.state = {**(ch.state or {}), "status": "WORKING", "restarts": 0}
    await db.commit()
    return out


@router.post("/channels/{channel_id}/whatsapp/logout")
async def whatsapp_logout(
    channel_id: str,
    principal: Principal = Depends(require("channels.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch = await _wa_channel(db, principal, channel_id)
    cfg = _cfg(ch)
    if cfg.provider == "waha":
        try:
            await whatsapp.waha_logout(cfg)
        except Exception as e:  # noqa: BLE001
            raise api_error(status.HTTP_502_BAD_GATEWAY, "waha_failed", f"WAHA: {e}"[:300]) from e
    return await _status(ch, cfg)


@router.post("/channels/{channel_id}/whatsapp/test")
async def whatsapp_test(
    channel_id: str,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Send a test message to my own linked WhatsApp."""
    ch = await _wa_channel(db, principal, channel_id)
    link = await db.scalar(
        select(ChannelLink).where(
            ChannelLink.channel_id == ch.id, ChannelLink.user_id == principal.user.id
        )
    )
    if link is None:
        raise api_error(status.HTTP_400_BAD_REQUEST, "not_linked", "Link your WhatsApp first.")
    did = await deliver.queue_whatsapp(
        db,
        ch,
        link.chat_id,
        "✅ " + tr("Test from {url}: WhatsApp works.", url=settings.public_url),
        kind="test",
    )
    state = "pending"
    if did:
        try:
            state = await deliver.deliver(db, did)
        except deliver.Retry as e:
            return {"state": "retrying", "error": str(e)}
    return {"state": state}


# ---------------------------------------------------------------- webhooks (no login; signed)


# P29: a signed WAHA event older than this (or from the future) is not acted on: a replayed
# capture can not make the office answer again (within it, wa_bot's 7-day dedupe key does).
REPLAY_WINDOW = timedelta(days=1)
CLOCK_SKEW = timedelta(minutes=5)


def _fresh(payload: dict) -> bool:
    """WAHA puts the event time (ms) in the signed body; events without one pass."""
    raw = payload.get("timestamp")
    if not isinstance(raw, int | float) or raw <= 0:
        return True
    at = datetime.fromtimestamp(raw / 1000 if raw > 1e11 else raw, UTC)
    now = datetime.now(UTC)
    return now - REPLAY_WINDOW <= at <= now + CLOCK_SKEW


async def _answer(
    channel_id: str, items: list[whatsapp.Inbound], background: BackgroundTasks
) -> None:
    """P29: each message goes to a durable workflow (it survives an API restart); only when
    Temporal is unreachable is it answered in this process, in the background."""
    later = [m for m in items if not await whatsapp_workflows.start(channel_id, m)]
    if later:
        background.add_task(_handle_later, channel_id, later)


async def _handle_later(channel_id: str, items: list[whatsapp.Inbound]) -> None:
    async with SessionLocal() as db:
        ch = await db.get(Channel, channel_id)
        if ch is None or not ch.enabled:
            return
        for msg in items:
            try:
                await wa_bot.handle(db, ch, msg)
            except Exception:  # noqa: BLE001 - one bad message must not drop the rest
                log.warning("whatsapp message failed on %s", channel_id, exc_info=True)


@router.post("/whatsapp/hook/waha/{channel_id}")
async def waha_webhook(
    channel_id: str, request: Request, background: BackgroundTasks
) -> dict[str, bool]:
    body = await request.body()
    async with SessionLocal() as db:
        ch = await db.get(Channel, channel_id)
        if ch is None or ch.kind != "whatsapp":
            raise api_error(status.HTTP_404_NOT_FOUND, "channel_not_found", "No such channel.")
        cfg = _cfg(ch)
        if cfg.provider != "waha" or not whatsapp.verify_waha(
            cfg, body, request.headers.get("x-webhook-hmac")
        ):
            raise api_error(status.HTTP_401_UNAUTHORIZED, "bad_signature", "Signature mismatch.")
        payload = json.loads(body or b"{}")
        if payload.get("event") == "session.status":
            new = ((payload.get("payload") or {}).get("status")) or "UNKNOWN"
            ch.state = {
                **(ch.state or {}),
                "status": new,
                "checked_at": datetime.now(UTC).isoformat(),
            }
            await db.commit()
    if not _fresh(payload):
        log.warning("stale or replayed WAHA event on %s ignored", channel_id)
        return {"ok": True}
    items = whatsapp.parse_waha(payload)
    if items:
        await _answer(channel_id, items, background)  # answer the gateway at once
    return {"ok": True}


@router.get("/whatsapp/hook/meta/{channel_id}")
async def meta_verify(
    channel_id: str,
    mode: str = Query(alias="hub.mode", default=""),
    token: str = Query(alias="hub.verify_token", default=""),
    challenge: str = Query(alias="hub.challenge", default=""),
) -> Response:
    async with SessionLocal() as db:
        ch = await db.get(Channel, channel_id)
        cfg = _cfg(ch) if ch is not None and ch.kind == "whatsapp" else None
    if cfg is None or mode != "subscribe" or not secrets.compare_digest(token, cfg.verify_token):
        return PlainTextResponse("forbidden", status_code=403)
    return PlainTextResponse(challenge)


@router.post("/whatsapp/hook/meta/{channel_id}")
async def meta_webhook(
    channel_id: str, request: Request, background: BackgroundTasks
) -> dict[str, bool]:
    body = await request.body()
    async with SessionLocal() as db:
        ch = await db.get(Channel, channel_id)
        if ch is None or ch.kind != "whatsapp":
            raise api_error(status.HTTP_404_NOT_FOUND, "channel_not_found", "No such channel.")
        cfg = _cfg(ch)
    if cfg.provider != "meta" or not whatsapp.verify_meta(
        cfg, body, request.headers.get("x-hub-signature-256")
    ):
        raise api_error(status.HTTP_401_UNAUTHORIZED, "bad_signature", "Signature mismatch.")
    items = whatsapp.parse_meta(json.loads(body or b"{}"))
    if items:
        await _answer(channel_id, items, background)
    return {"ok": True}
