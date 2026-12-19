# ruff: noqa: E501
"""My Agentic (19 Dec 2026): the WhatsApp page sends photos, videos and files and shows a
message's media through the API; the session watchdog keeps the WAHA session alive (stuck
STARTING, FAILED with growing waits, one notice, logged out) and the page sees the gateway's
version. WAHA is a fake; nothing real is called. Numbers are made up."""

import io
import json
from datetime import date

import httpx
import pytest
from sqlalchemy import select

from agentic.channels import wa_watch, whatsapp
from agentic.core import crypto
from agentic.core.db import SessionLocal
from agentic.models import AuditLog, Channel, Membership

from .conftest import csrf, setup_owner

PHOTO_FILE = "/api/files/default/true_60100000009@c.us_PHOTO1.jpeg"


def _jpeg(size: tuple[int, int] = (40, 30), fmt: str = "JPEG") -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB" if fmt == "JPEG" else "RGBA", size, (200, 30, 30)).save(buf, fmt)
    return buf.getvalue()


class Waha:
    """A WAHA gateway: sessions, version, sends and media."""

    def __init__(self) -> None:
        self.status = "WORKING"
        self.version: dict | None = {"version": "2026.12.1", "engine": "NOWEB", "tier": "CORE"}
        self.new_version_path = True
        self.calls: list[str] = []
        self.sent: list[tuple[str, dict]] = []
        self.single_message = True

    def handler(self, r: httpx.Request) -> httpx.Response:
        path, m = r.url.path, r.method
        self.calls.append(f"{m} {path}" + (f"?{r.url.query.decode()}" if r.url.query else ""))
        if path == "/api/sessions/default" and m == "GET":
            return httpx.Response(
                200,
                json={
                    "name": "default",
                    "status": self.status,
                    "me": {"id": "60100000001@c.us", "pushName": "Me"},
                },
            )
        if path in ("/api/server/version", "/api/version"):
            if self.version is None or (path == "/api/server/version") != self.new_version_path:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=self.version)
        if path in ("/api/sendImage", "/api/sendVideo", "/api/sendFile"):
            self.sent.append((path, json.loads(r.content)))
            return httpx.Response(201, json={"id": {"_serialized": "true_60100000009@c.us_SENT1"}})
        if path.endswith("/stop"):
            self.status = "STOPPED"
            return httpx.Response(201, json={})
        if path.endswith("/start"):
            self.status = "STARTING"
            return httpx.Response(201, json={})
        if path.endswith("/restart"):
            self.status = "STARTING"
            return httpx.Response(201, json={})
        if path.endswith("/logout"):
            self.status = "STOPPED"
            return httpx.Response(201, json={})
        if path == "/api/sessions" and m == "POST":
            return httpx.Response(422, json={"error": "exists"})
        if path == "/api/sessions/default" and m == "PUT":
            return httpx.Response(200, json={})
        if "/messages/" in path and path.startswith("/api/default/chats/"):
            if not self.single_message:
                return httpx.Response(404, json={})
            return httpx.Response(200, json=self.photo_message())
        if path.startswith("/api/default/chats/") and path.endswith("/messages"):
            return httpx.Response(
                200,
                json=[
                    self.photo_message(),
                    {
                        "id": "false_60100000009@c.us_T1",
                        "timestamp": 1766100000,
                        "fromMe": False,
                        "body": "hi there",
                        "hasMedia": False,
                    },
                ],
            )
        if path == PHOTO_FILE:
            if r.headers.get("x-api-key") != "k":
                return httpx.Response(401)
            return httpx.Response(
                200, content=b"0123456789" * 10, headers={"content-type": "image/jpeg"}
            )
        if path == "/api/default/auth/qr":
            return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})
        return httpx.Response(404, json={"error": path})

    def photo_message(self) -> dict:
        return {
            "id": "false_60100000009@c.us_PHOTO1",
            "timestamp": 1766100100,
            "fromMe": False,
            "body": "look",
            "hasMedia": True,
            "media": {
                "url": f"http://localhost:3000{PHOTO_FILE}",
                "mimetype": "image/jpeg",
                "filename": None,
            },
            "_data": {
                "message": {
                    "imageMessage": {
                        "mimetype": "image/jpeg",
                        "fileLength": {"low": 100, "high": 0},
                        "width": 4,
                        "height": 3,
                        "jpegThumbnail": "AAEC",
                    }
                }
            },
        }


@pytest.fixture
def waha():
    g = Waha()
    whatsapp.transport = httpx.MockTransport(g.handler)
    whatsapp._VERSIONS.clear()
    from agentic.api.routers import wa_chats

    wa_chats._CACHE.clear()
    yield g
    whatsapp.transport = None
    whatsapp._VERSIONS.clear()


async def _setup(client) -> str:
    await setup_owner(client)
    async with SessionLocal() as db:
        owner = await db.scalar(select(Membership).where(Membership.role == "owner"))
        ch = Channel(
            workspace_id=owner.workspace_id,
            kind="whatsapp",
            name="WhatsApp",
            config_enc="",
            state={"status": "WORKING"},
        )
        db.add(ch)
        await db.flush()
        ch.config_enc = crypto.encrypt(
            json.dumps(
                {
                    "provider": "waha",
                    "base_url": "http://waha.fake",
                    "api_key": "k",
                    "session": "default",
                }
            ),
            f"channel:{ch.id}",
        )
        await db.commit()
        return ch.id


def _raw(client, mime: str) -> dict[str, str]:
    return {**csrf(client), "content-type": "application/octet-stream", "x-file-type": mime}


CHAT = "60100000009@c.us"


# ---------------------------------------------------------------- sending media


async def test_a_photo_goes_as_a_photo_and_a_large_one_is_made_smaller(client, waha, monkeypatch):
    await _setup(client)
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=a.jpg&caption=Hello",
        content=_jpeg(),
        headers=_raw(client, "image/jpeg"),
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"id": "true_60100000009@c.us_SENT1", "kind": "image"}
    path, body = waha.sent[-1]
    assert path == "/api/sendImage"
    assert body["chatId"] == CHAT and body["file"]["mimetype"] == "image/jpeg"
    assert body["caption"].startswith("Hello") and body["caption"].endswith(whatsapp.MARK)
    # A PNG (with transparency) and an over-sized photo become a JPEG at most IMAGE_EDGE wide.
    monkeypatch.setattr(whatsapp, "IMAGE_EDGE", 100)
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=shot.png",
        content=_jpeg((300, 120), "PNG"),
        headers=_raw(client, "image/png"),
    )
    assert r.status_code == 200, r.text
    path, body = waha.sent[-1]
    assert (
        path == "/api/sendImage"
        and body["file"]["mimetype"] == "image/jpeg"
        and body["file"]["filename"] == "shot.jpg"
    )
    from base64 import b64decode

    from PIL import Image

    with Image.open(io.BytesIO(b64decode(body["file"]["data"]))) as im:
        assert max(im.size) == 100


async def test_videos_documents_and_unreadable_photos(client, waha):
    await _setup(client)
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=clip.mp4&reply_to=false_x_Q1",
        content=b"\x00" * 64,
        headers=_raw(client, "video/mp4"),
    )
    assert r.status_code == 200 and r.json()["kind"] == "video"
    path, body = waha.sent[-1]
    assert (
        path == "/api/sendVideo" and body["convert"] is False and body["reply_to"] == "false_x_Q1"
    )
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=clip.mov",
        content=b"\x00" * 64,
        headers=_raw(client, "video/quicktime"),
    )
    assert (
        waha.sent[-1][0] == "/api/sendVideo" and waha.sent[-1][1]["convert"] is True
    )  # WAHA makes it an MP4
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=quote.pdf",
        content=b"%PDF-1.4 x",
        headers=_raw(client, "application/pdf"),
    )
    assert r.json()["kind"] == "document"
    path, body = waha.sent[-1]
    assert path == "/api/sendFile" and body["file"]["filename"] == "quote.pdf"
    # A "photo" that is not an image (a HEIC without a decoder, a broken file): sent as a file.
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=IMG_1.heic",
        content=b"not really",
        headers=_raw(client, "image/heic"),
    )
    assert r.status_code == 200 and r.json()["kind"] == "document"
    assert waha.sent[-1][0] == "/api/sendFile"
    async with SessionLocal() as db:
        kinds = [
            e.after.get("kind")
            for e in (
                await db.scalars(select(AuditLog).where(AuditLog.action == "whatsapp.sent"))
            ).all()
        ]
    assert kinds.count("video") == 2 and kinds.count("document") == 2


async def test_media_limits_and_the_csrf_guard(client, waha, monkeypatch):
    await _setup(client)
    monkeypatch.setattr(whatsapp, "MAX_VIDEO", 100)
    monkeypatch.setattr(whatsapp, "MAX_DOCUMENT", 200)
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=big.mp4",
        content=b"\x00" * 150,
        headers=_raw(client, "video/mp4"),
    )
    assert r.status_code == 413 and r.json()["code"] == "file_too_large"
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=big.zip",
        content=b"\x00" * 201,
        headers=_raw(client, "application/zip"),
    )
    assert r.status_code == 413
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=empty.txt",
        content=b"",
        headers=_raw(client, "text/plain"),
    )
    assert r.status_code == 400
    assert not waha.sent
    # The raw upload is only allowed on this path, and still needs the CSRF echo.
    r = await client.post(
        f"/api/wa/chats/{CHAT}/media?name=a.txt",
        content=b"x",
        headers={"content-type": "application/octet-stream", "x-file-type": "text/plain"},
    )
    assert r.status_code == 403
    r = await client.post(
        f"/api/wa/chats/{CHAT}/messages", content=b"x", headers=_raw(client, "text/plain")
    )
    assert r.status_code == 415


# ---------------------------------------------------------------- showing media


async def test_a_message_s_media_comes_through_the_api_with_ranges(client, waha):
    await _setup(client)
    r = await client.get(f"/api/wa/chats/{CHAT}/messages")
    assert r.status_code == 200
    photo = (
        r.json()["messages"][1]
        if r.json()["messages"][0]["id"].endswith("T1")
        else r.json()["messages"][0]
    )
    assert photo["media"]["kind"] == "image" and photo["media"]["size"] == 100
    assert photo["media"]["thumb"].startswith("data:image/jpeg;base64,")
    mid = photo["id"]
    r = await client.get(f"/api/wa/chats/{CHAT}/messages/{mid}/media")
    assert r.status_code == 200, r.text
    assert r.content == b"0123456789" * 10 and r.headers["content-type"] == "image/jpeg"
    assert (
        "private" in r.headers["cache-control"] and r.headers["x-content-type-options"] == "nosniff"
    )
    calls = len(waha.calls)
    r = await client.get(
        f"/api/wa/chats/{CHAT}/messages/{mid}/media", headers={"range": "bytes=10-19"}
    )
    assert (
        r.status_code == 206
        and r.content == b"0123456789"
        and r.headers["content-range"] == "bytes 10-19/100"
    )
    assert len(waha.calls) == calls  # served from the cache
    r = await client.get(f"/api/wa/chats/{CHAT}/messages/{mid}/media?download=true")
    assert r.headers["content-disposition"].startswith("attachment")


async def test_media_needs_a_signed_in_owner_and_older_waha_still_works(client, waha):
    await _setup(client)
    waha.single_message = False  # an older WAHA: found among the chat's newest messages
    mid = "false_60100000009@c.us_PHOTO1"
    r = await client.get(f"/api/wa/chats/{CHAT}/messages/{mid}/media")
    assert r.status_code == 200 and r.content.startswith(b"0123")
    assert any("downloadMedia=true" in c for c in waha.calls)
    client.cookies.clear()
    from agentic.api.routers import wa_chats

    wa_chats._CACHE.clear()
    r = await client.get(f"/api/wa/chats/{CHAT}/messages/{mid}/media")
    assert r.status_code == 401


async def test_older_messages_are_asked_for_by_time(client, waha):
    await _setup(client)
    r = await client.get(f"/api/wa/chats/{CHAT}/messages?limit=2&before=1766100000")
    assert r.status_code == 200 and r.json()["more"] is True
    assert any("filter.timestamp.lte=1766100000" in c for c in waha.calls)


def test_message_rows_describe_every_kind_of_media():
    voice = whatsapp.message_row(
        {
            "id": "v",
            "hasMedia": True,
            "media": {"mimetype": "audio/ogg; codecs=opus"},
            "_data": {"message": {"audioMessage": {"ptt": True, "seconds": 7}}},
        }
    )
    assert (
        voice["media"]["kind"] == "voice"
        and voice["media"]["seconds"] == 7
        and voice["media"]["mimetype"] == "audio/ogg"
    )
    doc = whatsapp.message_row(
        {
            "id": "d",
            "hasMedia": True,
            "media": {},
            "_data": {
                "message": {
                    "documentWithCaptionMessage": {
                        "message": {
                            "documentMessage": {
                                "fileName": "Quote.pdf",
                                "mimetype": "application/pdf",
                                "pageCount": 3,
                                "caption": "see this",
                            }
                        }
                    }
                }
            },
        }
    )
    assert (
        doc["media"]["kind"] == "document"
        and doc["media"]["filename"] == "Quote.pdf"
        and doc["media"]["pages"] == 3
    )
    assert doc["text"] == "see this"
    sticker = whatsapp.message_row(
        {
            "id": "s",
            "hasMedia": True,
            "media": {"mimetype": "image/webp"},
            "_data": {"message": {"stickerMessage": {"mimetype": "image/webp"}}},
        }
    )
    assert sticker["media"]["kind"] == "sticker"
    thumb = whatsapp.message_row(
        {
            "id": "t",
            "hasMedia": True,
            "_data": {
                "message": {
                    "videoMessage": {"jpegThumbnail": {"type": "Buffer", "data": [255, 216, 255]}}
                }
            },
        }
    )
    assert (
        thumb["media"]["kind"] == "video"
        and thumb["media"]["thumb"] == "data:image/jpeg;base64,/9j/"
    )
    place = whatsapp.message_row(
        {
            "id": "l",
            "hasMedia": False,
            "_data": {
                "message": {
                    "locationMessage": {
                        "degreesLatitude": 3.1,
                        "degreesLongitude": 101.6,
                        "name": "KLCC",
                    }
                }
            },
        }
    )
    assert place["media"]["kind"] == "location" and place["media"]["lat"] == 3.1
    assert whatsapp.message_row({"id": "x", "body": "plain", "hasMedia": False})["media"] is None


# ---------------------------------------------------------------- session health


def test_the_watchdog_kicks_a_session_stuck_starting():
    s: dict = {}
    step, s = wa_watch.decide(s, "STARTING", 0)
    assert step.action == "none"
    step, s = wa_watch.decide(s, "STARTING", wa_watch.STUCK_STARTING - 1)
    assert step.action == "none"
    step, s = wa_watch.decide(s, "STARTING", wa_watch.STUCK_STARTING + 1)
    assert step.action == "kick" and s["w_tries"] == 1
    # The kicked session gets its own grace period before the next kick.
    step, s = wa_watch.decide(s, "STARTING", wa_watch.STUCK_STARTING + 30)
    assert step.action == "none"


def test_the_watchdog_backs_off_never_gives_up_and_tells_once():
    s: dict = {}
    t, tries, tells = 0.0, 0, []
    for _ in range(60):  # an hour of looks, one a minute
        step, s = wa_watch.decide(s, "FAILED", t)
        tries += step.action == "restart"
        if step.tell:
            tells.append(step.tell)
        t += 60
    assert 7 <= tries <= 10  # 1, 2, 5, 10, 10... minutes apart: not every minute, never given up
    assert tells == ["trouble"]
    # Working again: everything resets, a later failure starts at once.
    step, s = wa_watch.decide(s, "WORKING", t)
    assert (
        step.action == "none" and s["restarts"] == 0 and "w_told" not in s and s["w_recent"] == []
    )
    step, s = wa_watch.decide(s, "FAILED", t + 60)
    assert step.action == "restart"


def test_the_watchdog_leaves_a_logged_out_phone_alone_and_says_so():
    step, s = wa_watch.decide({}, "SCAN_QR_CODE", 0)
    assert step.action == "none" and not step.tell  # a first connection: just waiting
    step, s = wa_watch.decide({}, "WORKING", 0)
    step, s = wa_watch.decide(s, "SCAN_QR_CODE", 60)
    assert step.action == "none" and step.tell == "scan" and s["needs_scan"] is True
    step, s = wa_watch.decide(s, "SCAN_QR_CODE", 120)
    assert not step.tell  # once
    step, s = wa_watch.decide({}, "MISSING", 0)
    assert step.action == "start"


def test_an_old_gateway_is_called_out_of_date():
    assert whatsapp.version_age_months("2026.12.1", date(2026, 12, 19)) == 0
    assert whatsapp.version_age_months("2025.6.2", date(2026, 12, 19)) == 18
    assert whatsapp.version_age_months("latest", date(2026, 12, 19)) is None


async def test_the_page_sees_the_gateway_version_and_the_watchdog(client, waha):
    ch_id = await _setup(client)
    r = await client.get("/api/wa/status")
    out = r.json()
    assert out["connected"] is True and out["gateway"]["version"] == "2026.12.1"
    assert out["watch"]["tries"] == 0 and out["can_manage"] is True
    # An older gateway answers only on /api/version.
    whatsapp._VERSIONS.clear()
    waha.new_version_path = False
    waha.version = {"version": "2025.5.1", "engine": "NOWEB", "tier": "CORE"}
    r = await client.get(f"/api/channels/{ch_id}/whatsapp")
    assert r.json()["gateway"]["outdated"] is True


async def test_the_watchdog_tells_the_owner_the_gateway_is_out_of_date(client, waha, monkeypatch):
    from agentic.channels import deliver
    from agentic.i18n import render

    notes: list[str] = []

    async def told(db, ws, title, body, url, **kw):
        notes.append(f"{render(title, 'en')} | {render(body, 'en')} | {url} | {kw['dedupe']}")
        return []

    monkeypatch.setattr(deliver, "notify_people", told)
    ch_id = await _setup(client)
    waha.version = {"version": "2025.1.1", "engine": "NOWEB", "tier": "CORE"}
    waha.status = "FAILED"
    t = 5_000_000.0
    for gap in (0, *[b + 1 for b in wa_watch.BACKOFF[:2]]):
        t += gap
        waha.status = "FAILED"
        async with SessionLocal() as db:
            await wa_watch.watch(db, now=t)
    async with SessionLocal() as db:
        row = await db.get(Channel, ch_id)
    assert row.state["w_told"] == "trouble"
    assert len(notes) == 1 and "2025.1.1" in notes[0] and "out of date" in notes[0]
    assert "/whatsapp" in notes[0]


async def test_restart_and_reconnect_buttons(client, waha):
    ch_id = await _setup(client)
    waha.status = "STARTING"
    r = await client.post(f"/api/channels/{ch_id}/whatsapp/restart", json={}, headers=csrf(client))
    assert r.status_code == 200, r.text
    assert any(c.endswith("/stop") for c in waha.calls) and any(
        c.endswith("/start") for c in waha.calls
    )
    waha.status, waha.calls = "WORKING", []
    r = await client.post(f"/api/channels/{ch_id}/whatsapp/restart", json={}, headers=csrf(client))
    assert any(c.endswith("/restart") for c in waha.calls)
    waha.calls = []
    r = await client.post(
        f"/api/channels/{ch_id}/whatsapp/reconnect", json={}, headers=csrf(client)
    )
    assert r.status_code == 200
    assert any(c.endswith("/logout") for c in waha.calls) and any(
        c.endswith("/start") for c in waha.calls
    )
    async with SessionLocal() as db:
        row = await db.get(Channel, ch_id)
    assert row.state["w_was_working"] is False  # its new QR is not "logged out"


def test_plain_chat_list_rows_keep_their_time_and_unread_count():
    """The fallback when WAHA's chats overview is slow: the row itself has the fields."""
    row = whatsapp.chat_row({"id": "60100000009@c.us", "name": "Ali", "conversationTimestamp": 1766100000, "unreadCount": 2})
    assert row["unread"] == 2 and row["last"]["at"].startswith("2025-12-18") and row["name"] == "Ali"
    over = whatsapp.chat_row({"id": "60100000009@c.us", "_chat": {"unreadCount": 1}, "lastMessage": {"body": "hi", "fromMe": True, "ack": 3, "timestamp": 1766100000}})
    assert over["unread"] == 1 and over["last"]["text"] == "hi" and over["last"]["ack"] == 3
