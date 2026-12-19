"""My Agentic: the WhatsApp page, chatting as the connected number (WAHA), and where the AI
answers.

GET  /api/wa/status                          the number: connected?, its id, my linked phones
GET  /api/wa/chats?limit=&offset=            newest chats first, each with its AI rule
GET  /api/wa/chats/{chat}/messages?limit=&before=   a chat's newest messages (oldest first);
                                             before (unix seconds): older ones
POST /api/wa/chats/{chat}/messages           send as the number ({text, reply_to})
POST /api/wa/chats/{chat}/media?name=&caption=&reply_to=   send a photo, video or file (the
                                             raw bytes, X-File-Type; like POST /api/files)
GET  /api/wa/chats/{chat}/messages/{id}/media   a message's photo/video/file, from WAHA
POST /api/wa/chats/{chat}/seen               mark it read
GET  /api/wa/chats/{chat}/rule               when the AI answers there
PUT  /api/wa/chats/{chat}/rule               {mode: off|me|everyone, agent_id, instructions, name}
POST /api/wa/chats/{chat}/ai                 draft a reply / summarize the chat (nothing is sent)

Only the owner uses this (single user). Messages typed here carry the invisible mark, so the
number's own AI never answers them.
"""

import mimetypes
import re
from collections import OrderedDict
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...channels import deliver, whatsapp
from ...core.db import get_db
from ...core.fence import fence
from ...core.security import can
from ...mailbox.models import WaChatRule, WaMember
from ...models import Agent, Channel, ChannelLink
from ...services import audit
from ..deps import Principal, api_error, ensure_allowance, require

router = APIRouter(prefix="/api/wa", tags=["whatsapp-chats"])


async def _channel(db: AsyncSession, principal: Principal) -> tuple[Channel, whatsapp.Config]:
    rows = (
        await db.scalars(
            select(Channel)
            .where(
                Channel.workspace_id == principal.workspace_id,
                Channel.kind == "whatsapp",
                Channel.enabled.is_(True),
            )
            .order_by(Channel.created_at)
        )
    ).all()
    for ch in rows:
        cfg = whatsapp.Config.load(deliver.channel_token(ch))
        if cfg.provider == "waha":
            return ch, cfg
    raise api_error(
        status.HTTP_409_CONFLICT,
        "no_whatsapp",
        "Connect WhatsApp first (Settings > Channels > WhatsApp, scan the QR code).",
    )


def _wa_fail(e: Exception) -> Exception:
    if isinstance(e, whatsapp.WhatsAppError) and e.status == 404:
        return api_error(status.HTTP_404_NOT_FOUND, "not_found", "That chat was not found.")
    return api_error(
        status.HTTP_502_BAD_GATEWAY,
        "whatsapp_error",
        "WhatsApp did not answer: {why}",
        why=str(e)[:200],
    )


def _rule_out(r: WaChatRule | None) -> dict[str, Any]:
    if r is None:
        return {"mode": "me", "agent_id": None, "instructions": "", "saved": False}
    return {
        "mode": r.mode,
        "agent_id": r.agent_id,
        "instructions": r.instructions,
        "saved": True,
    }


@router.get("/status")
async def wa_status(
    principal: Principal = Depends(require("read")), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    try:
        ch, cfg = await _channel(db, principal)
    except Exception:  # noqa: BLE001 - not connected is an answer, not an error
        return {
            "connected": False,
            "channel_id": None,
            "status": "MISSING",
            "me": None,
            "links": [],
            "gateway": None,
            "watch": None,
            "can_manage": can(principal.role, "channels.manage"),
        }
    try:
        st = await whatsapp.waha_status(cfg)
    except Exception:  # noqa: BLE001
        st = {"status": "UNREACHABLE", "me": None}
    from ...channels import wa_watch
    from .whatsapp import gateway_info

    gateway = None
    if st["status"] != "UNREACHABLE":
        try:
            gateway = await gateway_info(cfg)
        except Exception:  # noqa: BLE001 - the version is a nicety
            gateway = None
    links = (
        await db.scalars(
            select(ChannelLink).where(
                ChannelLink.channel_id == ch.id, ChannelLink.user_id == principal.user.id
            )
        )
    ).all()
    return {
        "connected": st["status"] == "WORKING",
        "channel_id": ch.id,
        "status": st["status"],
        "me": st.get("me"),
        "links": [{"id": x.id, "number": x.external_id.split("@")[0]} for x in links],
        # My Agentic: the gateway's version (an old one stops connecting) and the watchdog
        "gateway": gateway,
        "watch": wa_watch.summary(ch.state),
        "can_manage": can(principal.role, "channels.manage"),
    }


@router.get("/chats")
async def chats(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=5000),
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch, cfg = await _channel(db, principal)
    try:
        rows = await whatsapp.waha_chats(cfg, limit, offset)
    except Exception as e:  # noqa: BLE001
        raise _wa_fail(e) from e
    rules = {
        r.chat_id: r
        for r in (await db.scalars(select(WaChatRule).where(WaChatRule.channel_id == ch.id))).all()
    }
    for c in rows:
        c["ai"] = _rule_out(rules.get(c["id"]))["mode"]
    return {"chats": rows, "next": offset + len(rows) if len(rows) >= limit else None}


@router.get("/chats/{chat_id}/messages")
async def messages(
    chat_id: str,
    limit: int = Query(default=60, ge=1, le=200),
    before: int | None = Query(default=None, ge=1, le=10_000_000_000),
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _, cfg = await _channel(db, principal)
    try:
        rows = await whatsapp.waha_messages(cfg, chat_id, limit, before=before)
    except Exception as e:  # noqa: BLE001
        raise _wa_fail(e) from e
    return {"messages": rows, "more": len(rows) >= limit}


class SendIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    reply_to: str = Field(default="", max_length=200)


@router.post("/chats/{chat_id}/messages")
async def send(
    chat_id: str,
    body: SendIn,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch, cfg = await _channel(db, principal)
    try:
        mid = await whatsapp.waha_send(cfg, chat_id, body.text, body.reply_to)
    except Exception as e:  # noqa: BLE001
        raise _wa_fail(e) from e
    await audit.record(
        db, principal.workspace_id, principal.actor, "whatsapp.sent", target=chat_id[:200]
    )
    await db.commit()
    return {"id": mid}


def _too_large(kind: str) -> Exception:
    return api_error(
        status.HTTP_413_CONTENT_TOO_LARGE,
        "file_too_large",
        "That file is too large to send on WhatsApp (up to {mb} MB).",
        mb=whatsapp.media_limit(kind) // (1024 * 1024),
    )


@router.post("/chats/{chat_id}/media")
async def send_media(
    chat_id: str,
    request: Request,
    name: str = Query(default="file", min_length=1, max_length=200),
    caption: str = Query(default="", max_length=1000),
    reply_to: str = Query(default="", max_length=200),
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """A photo (sent as a photo, re-encoded when large), a video, or any other file (sent as
    a document), as the number. The body is the file's bytes; X-File-Type its type."""
    import asyncio

    ch, cfg = await _channel(db, principal)
    mime = request.headers.get("x-file-type", "")[:120].split(";")[0].strip().lower()
    mime = mime or "application/octet-stream"
    kind = whatsapp.media_kind(mime)
    limit = max(whatsapp.media_limit(kind), whatsapp.MAX_DOCUMENT)
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise _too_large(kind)
    if not data:
        raise api_error(status.HTTP_400_BAD_REQUEST, "empty_file", "That file is empty.")
    raw, filename = bytes(data), name.strip().replace("/", "_").replace("\\", "_")[:200]
    if kind == "image":
        try:
            raw, mime, filename = await asyncio.to_thread(
                whatsapp.prepare_photo, raw, mime, filename
            )
        except ValueError:
            kind = "document"  # not readable as a photo here (a HEIC, say): sent as a file
    if len(raw) > (whatsapp.MAX_IMAGE if kind == "image" else whatsapp.media_limit(kind)):
        raise _too_large(kind)
    try:
        mid, sent = await whatsapp.waha_send_media(
            cfg, chat_id, raw, mime, filename, caption.strip(), reply_to, kind=kind
        )
    except Exception as e:  # noqa: BLE001
        raise _wa_fail(e) from e
    await audit.record(
        db,
        principal.workspace_id,
        principal.actor,
        "whatsapp.sent",
        target=chat_id[:200],
        after={"kind": sent, "size": len(raw), "name": filename[:120]},
    )
    await db.commit()
    return {"id": mid, "kind": sent}


# A message's file, as the page shows it. WAHA's file addresses are internal (and need its
# key), so the bytes come through here; a small in-process cache serves the repeats and the
# byte ranges a video player asks for.
PROXY_MAX = 64 * 1024 * 1024
_CACHE: "OrderedDict[tuple[str, str], tuple[bytes, str, str]]" = OrderedDict()
CACHE_BYTES = 160 * 1024 * 1024
# Shown in the page itself; anything else (HTML, SVG...) is only ever downloaded.
INLINE = ("image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf")


def _cache_put(key: tuple[str, str], item: tuple[bytes, str, str]) -> None:
    _CACHE[key] = item
    _CACHE.move_to_end(key)
    while sum(len(v[0]) for v in _CACHE.values()) > CACHE_BYTES and len(_CACHE) > 1:
        _CACHE.popitem(last=False)


def _ranged(data: bytes, header: str) -> tuple[int, int] | None:
    m = re.match(r"^bytes=(\d*)-(\d*)$", (header or "").strip())
    if not m or (not m[1] and not m[2]):
        return None
    size = len(data)
    if m[1]:
        start, end = int(m[1]), int(m[2]) if m[2] else size - 1
    else:  # the last N bytes
        start, end = max(0, size - int(m[2])), size - 1
    if start >= size or start > end:
        return (-1, -1)
    return start, min(end, size - 1)


@router.get("/chats/{chat_id}/messages/{message_id}/media")
async def message_media(
    chat_id: str,
    message_id: str,
    request: Request,
    download: bool = False,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    ch, cfg = await _channel(db, principal)
    key = (ch.id, message_id)
    item = _CACHE.get(key)
    if item is None:
        try:
            m = await whatsapp.waha_message(cfg, chat_id, message_id)
        except Exception as e:  # noqa: BLE001
            raise _wa_fail(e) from e
        media = (m or {}).get("media") or {}
        if not media.get("path"):
            raise api_error(
                status.HTTP_404_NOT_FOUND,
                "no_media",
                "WhatsApp no longer has this file (it may have expired on the phone).",
            )
        try:
            data = await whatsapp.waha_file(cfg, media["path"], PROXY_MAX)
        except Exception as e:  # noqa: BLE001
            raise _wa_fail(e) from e
        mime = str(media.get("mimetype") or "application/octet-stream").split(";")[0].strip()
        item = (data, mime, str(media.get("filename") or ""))
        _cache_put(key, item)
    else:
        _CACHE.move_to_end(key)
    data, mime, filename = item
    safe = mime in INLINE or mime.startswith(("video/", "audio/"))
    disposition = "inline" if safe and not download else "attachment"
    ext = mimetypes.guess_extension(mime) or ""
    fname = filename or f"whatsapp-{message_id[-12:]}{ext}"
    headers = {
        "Cache-Control": "private, max-age=86400",
        "Accept-Ranges": "bytes",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(fname)}",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; sandbox",
    }
    rng = _ranged(data, request.headers.get("range", ""))
    out_type = mime if safe else "application/octet-stream"
    if rng == (-1, -1):
        return Response(
            status_code=416, headers={**headers, "Content-Range": f"bytes */{len(data)}"}
        )
    if rng:
        start, end = rng
        return Response(
            data[start : end + 1],
            status_code=206,
            media_type=out_type,
            headers={**headers, "Content-Range": f"bytes {start}-{end}/{len(data)}"},
        )
    return Response(data, media_type=out_type, headers=headers)


@router.post("/chats/{chat_id}/seen")
async def seen(
    chat_id: str,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    _, cfg = await _channel(db, principal)
    try:
        await whatsapp.waha_seen(cfg, chat_id)
    except Exception:  # noqa: BLE001 - read receipts are best effort
        return {"seen": False}
    return {"seen": True}


@router.get("/chats/{chat_id}/rule")
async def get_rule(
    chat_id: str,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch, _ = await _channel(db, principal)
    r = await db.scalar(
        select(WaChatRule).where(WaChatRule.channel_id == ch.id, WaChatRule.chat_id == chat_id)
    )
    return _rule_out(r)


class RuleIn(BaseModel):
    mode: Literal["off", "me", "everyone"]
    agent_id: str | None = Field(default=None, max_length=40)
    instructions: str = Field(default="", max_length=2000)
    name: str = Field(default="", max_length=200)


@router.put("/chats/{chat_id}/rule")
async def put_rule(
    chat_id: str,
    body: RuleIn,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch, _ = await _channel(db, principal)
    if body.agent_id:
        a = await db.get(Agent, body.agent_id)
        if a is None or a.workspace_id != principal.workspace_id:
            raise api_error(status.HTTP_404_NOT_FOUND, "agent_not_found", "That agent is not here.")
    r = await db.scalar(
        select(WaChatRule).where(WaChatRule.channel_id == ch.id, WaChatRule.chat_id == chat_id)
    )
    if r is None:
        r = WaChatRule(channel_id=ch.id, chat_id=chat_id[:120])
        db.add(r)
    r.mode = body.mode
    r.agent_id = body.agent_id or None
    r.instructions = body.instructions.strip()
    r.name = body.name.strip()[:200]
    await audit.record(
        db,
        principal.workspace_id,
        principal.actor,
        "whatsapp.rule_set",
        target=chat_id[:200],
        after={"mode": body.mode, "agent_id": body.agent_id},
    )
    await db.commit()
    return _rule_out(r)


class AiIn(BaseModel):
    action: Literal["draft", "summarize"] = "draft"
    instructions: str = Field(default="", max_length=2000)
    name: str = Field(default="", max_length=200)


@router.post("/chats/{chat_id}/ai")
async def ai(
    chat_id: str,
    body: AiIn,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """A reply for the composer, or what the chat is about. Nothing is sent."""
    from ...engine import gateway
    from ...microsoft import assist

    await ensure_allowance(db, principal)
    _, cfg = await _channel(db, principal)
    try:
        msgs = await whatsapp.waha_messages(cfg, chat_id, 40)
    except Exception as e:  # noqa: BLE001
        raise _wa_fail(e) from e
    me = principal.user.name or "Me"
    lines = [
        f"[{m.get('at') or ''}] {'Me' if m['from_me'] else (m.get('sender_name') or m.get('sender') or '?')}: "
        f"{m.get('text') or ('[media]' if m.get('media') else '')}"
        for m in msgs
    ]
    convo = fence("\n".join(lines)[-10_000:])
    where = f" with {body.name}" if body.name else ""
    if body.action == "summarize":
        prompt = (
            f"Summarize this WhatsApp chat{where} for {me} in a few short bullet points: what "
            f"is going on, what people want from {me}, and anything {me} must do.\n\n{convo}"
        )
    else:
        ask = body.instructions.strip()
        prompt = (
            f"Write {me}'s next WhatsApp message in this chat{where}: short, natural, in the "
            "language the chat uses. Only the message text."
            + (f"\nWhat {me} wants to say: {ask}" if ask else "")
            + f"\n\n{convo}"
        )
    try:
        text = await assist.ask(
            db, principal.workspace_id, prompt, task=f"whatsapp.{body.action}", max_tokens=700
        )
    except gateway.GatewayUnavailable as e:
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "ai_unavailable",
            "The AI is not answering right now: {why}",
            why=str(e)[:200],
        ) from e
    return {"text": assist.clean_draft(text) if body.action == "draft" else text}


# ---------------------------------------------------------------- My Agentic: access for others
#
# GET    /api/wa/members         who else may instruct the AI on this number, and today's use
# POST   /api/wa/members         give a number access
# PATCH  /api/wa/members/{id}    change level, limits, chats, expiry, on/off
# DELETE /api/wa/members/{id}    take access away


def _member_out(m: WaMember, used: dict[str, int]) -> dict[str, Any]:
    return {
        "id": m.id,
        "number": m.number,
        "name": m.name,
        "level": m.level,
        "daily_messages": m.daily_messages,
        "daily_tokens": m.daily_tokens,
        "chats": list(m.chats or []),
        "enabled": m.enabled,
        "expires_at": m.expires_at.isoformat() if m.expires_at else None,
        "notes": m.notes,
        "seen_lid": bool(m.lid),
        "used_today": used,
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


class MemberIn(BaseModel):
    number: str = Field(min_length=6, max_length=40)
    name: str = Field(default="", max_length=120)
    level: Literal["chat", "assistant", "full"] = "assistant"
    daily_messages: int = Field(default=30, ge=0, le=10_000)
    daily_tokens: int = Field(default=200_000, ge=0, le=50_000_000)
    chats: list[str] = Field(default_factory=list, max_length=200)
    enabled: bool = True
    expires_at: datetime | None = None
    notes: str = Field(default="", max_length=500)


class MemberPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    level: Literal["chat", "assistant", "full"] | None = None
    daily_messages: int | None = Field(default=None, ge=0, le=10_000)
    daily_tokens: int | None = Field(default=None, ge=0, le=50_000_000)
    chats: list[str] | None = Field(default=None, max_length=200)
    enabled: bool | None = None
    expires_at: datetime | None = None
    clear_expiry: bool = False
    notes: str | None = Field(default=None, max_length=500)


def _number(raw: str) -> str:
    digits = whatsapp.digits(raw)
    if raw.strip().startswith("0") and not raw.strip().startswith("00"):
        digits = "6" + digits  # a Malaysian local number (012...) as 6012...
    if not 8 <= len(digits) <= 15:
        raise api_error(
            status.HTTP_400_BAD_REQUEST, "bad_number", "Type the number with its country code."
        )
    return digits


async def _member(db: AsyncSession, ch: Channel, member_id: str) -> WaMember:
    m = await db.get(WaMember, member_id)
    if m is None or m.channel_id != ch.id:
        raise api_error(status.HTTP_404_NOT_FOUND, "not_found", "That person has no access here.")
    return m


@router.get("/members")
async def list_members(
    principal: Principal = Depends(require("read")), db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    from ...channels.wa_bot import usage_today

    ch, _ = await _channel(db, principal)
    rows = (
        await db.scalars(
            select(WaMember).where(WaMember.channel_id == ch.id).order_by(WaMember.created_at)
        )
    ).all()
    return {"members": [_member_out(m, await usage_today(m.id)) for m in rows]}


@router.post("/members", status_code=status.HTTP_201_CREATED)
async def add_member(
    body: MemberIn,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ch, _ = await _channel(db, principal)
    number = _number(body.number)
    if await db.scalar(
        select(WaMember.id).where(WaMember.channel_id == ch.id, WaMember.number == number)
    ):
        raise api_error(status.HTTP_409_CONFLICT, "exists", "That number has access already.")
    m = WaMember(
        channel_id=ch.id,
        number=number,
        name=body.name.strip(),
        level=body.level,
        daily_messages=body.daily_messages,
        daily_tokens=body.daily_tokens,
        chats=[c.strip() for c in body.chats if c.strip()],
        enabled=body.enabled,
        expires_at=body.expires_at,
        notes=body.notes.strip(),
    )
    db.add(m)
    await audit.record(
        db,
        principal.workspace_id,
        principal.actor,
        "whatsapp.member_added",
        target=number,
        after={"level": body.level, "chats": len(m.chats)},
    )
    await db.commit()
    return _member_out(m, {"messages": 0, "tokens": 0})


@router.patch("/members/{member_id}")
async def change_member(
    member_id: str,
    body: MemberPatch,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    from ...channels.wa_bot import usage_today

    ch, _ = await _channel(db, principal)
    m = await _member(db, ch, member_id)
    for key in ("name", "level", "daily_messages", "daily_tokens", "enabled", "notes"):
        value = getattr(body, key)
        if value is not None:
            setattr(m, key, value.strip() if isinstance(value, str) else value)
    if body.chats is not None:
        m.chats = [c.strip() for c in body.chats if c.strip()]
    if body.clear_expiry:
        m.expires_at = None
    elif body.expires_at is not None:
        m.expires_at = body.expires_at
    await audit.record(
        db,
        principal.workspace_id,
        principal.actor,
        "whatsapp.member_changed",
        target=m.number,
        after={"level": m.level, "enabled": m.enabled},
    )
    await db.commit()
    return _member_out(m, await usage_today(m.id))


@router.delete("/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    member_id: str,
    principal: Principal = Depends(require("read")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    ch, _ = await _channel(db, principal)
    m = await _member(db, ch, member_id)
    await audit.record(
        db, principal.workspace_id, principal.actor, "whatsapp.member_removed", target=m.number
    )
    await db.delete(m)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
