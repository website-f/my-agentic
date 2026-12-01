"""Tokens, jobs and the laptop's heartbeat for the Claude Code bridge (valkey only).

Tokens: `cb:tokens` maps sha256(token) to its record. Only the owner makes them; the token is
shown once and never stored. The hash has no TTL on purpose: valkey runs volatile-lru, which
only ever evicts keys that carry a TTL, and AOF keeps it over restarts. Losing valkey only
revokes every token (fail closed).

Jobs: `cb:job:{id}` (14 days), listed newest first in `cb:jobs:{ws}`, waiting ones in the list
`cb:queue:{ws}`. The laptop claims one at a time (claim); it reports progress (event) and the
end (finish), which posts the answer into the chat (deliver.py). A heartbeat says which jobs
the laptop still holds; a claimed job it no longer holds (a restart) is reported as lost.
"""

import asyncio
import hashlib
import json
import secrets
import time
from typing import Any

from ..core.valkey import valkey

TOKENS = "cb:tokens"
SCOPES = {"bridge": "mab_", "mcp": "mam_"}
JOB_TTL = 14 * 86400
QUEUE_TTL = 24 * 3600  # a job still waiting for the laptop after a day is dropped
HB_TTL = 90  # the laptop beats every ~30 s; three missed beats = offline
SEEN_TTL = 30 * 86400
LAST_TTL = 30 * 86400
LOST_AFTER = 180  # a claimed job the laptop does not hold after this long is lost
MAX_RESULT = 200_000
MAX_EVENTS = 30
MAX_PROMPT = 20_000
ACTIVE = ("queued", "claimed", "running")


def _now() -> float:
    return time.time()


def _hash(token: str) -> str:
    return hashlib.sha256(token.strip().encode()).hexdigest()


# ---------------------------------------------------------------- tokens


async def create_token(workspace_id: str, user_id: str, scope: str, name: str = "") -> dict:
    """A new token. The returned dict carries `token` (shown once) and the record."""
    if scope not in SCOPES:
        raise ValueError("scope must be bridge or mcp")
    token = SCOPES[scope] + secrets.token_urlsafe(32)
    rec = {
        "id": "cbt_" + secrets.token_hex(6),
        "scope": scope,
        "ws": workspace_id,
        "user": user_id,
        "name": (name or ("My laptop" if scope == "bridge" else "Claude Code"))[:60],
        "created": _now(),
        "last_used": None,
        "hint": token[-4:],
    }
    await valkey().hset(TOKENS, _hash(token), json.dumps(rec))
    return {**rec, "token": token}


async def _all_tokens() -> dict[str, dict]:
    out = {}
    for h, raw in (await valkey().hgetall(TOKENS)).items():
        try:
            out[h] = json.loads(raw)
        except (TypeError, ValueError):
            await valkey().hdel(TOKENS, h)
    return out


async def list_tokens(workspace_id: str) -> list[dict]:
    rows = [r for r in (await _all_tokens()).values() if r.get("ws") == workspace_id]
    return sorted(rows, key=lambda r: r.get("created") or 0, reverse=True)


async def revoke_token(workspace_id: str, token_id: str) -> bool:
    for h, r in (await _all_tokens()).items():
        if r.get("id") == token_id and r.get("ws") == workspace_id:
            await valkey().hdel(TOKENS, h)
            return True
    return False


async def check_token(raw: str | None, scope: str) -> dict | None:
    """The token's record when `raw` is a live token of this scope, else None."""
    if not raw:
        return None
    raw = raw.strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    if not raw.startswith(SCOPES.get(scope, "\0")) or len(raw) > 200:
        return None
    h = _hash(raw)
    got = await valkey().hget(TOKENS, h)
    if not got:
        return None
    try:
        rec = json.loads(got)
    except (TypeError, ValueError):
        return None
    if rec.get("scope") != scope:
        return None
    if not rec.get("last_used") or _now() - float(rec["last_used"]) > 60:
        rec["last_used"] = _now()
        if await valkey().hexists(TOKENS, h):  # not revoked meanwhile
            await valkey().hset(TOKENS, h, json.dumps(rec))
    return rec


# ---------------------------------------------------------------- heartbeat


def _hb_key(ws: str) -> str:
    return f"cb:hb:{ws}"


async def heartbeat(workspace_id: str, data: dict[str, Any]) -> list[dict]:
    """The laptop is alive. Returns the jobs found lost (claimed, no longer held)."""
    held = {str(x) for x in data.get("held") or []}
    folders = [
        {"name": str(f.get("name") or "")[:80], "path": str(f.get("path") or "")[:400]}
        for f in (data.get("folders") or [])[:50]
        if isinstance(f, dict)
    ]
    beat = {
        "machine": str(data.get("machine") or "")[:80],
        "folders": folders,
        "running": [str(x) for x in data.get("running") or []][:20],
        "held": sorted(held)[:50],
        "version": str(data.get("version") or "")[:20],
        "claude": str(data.get("claude") or "")[:80],
        "at": _now(),
    }
    await valkey().set(_hb_key(workspace_id), json.dumps(beat), ex=HB_TTL)
    await valkey().set(f"cb:seen:{workspace_id}", json.dumps(beat), ex=SEEN_TTL)
    lost = []
    for job in await recent(workspace_id, 50):
        if job["status"] in ("claimed", "running") and job["id"] not in held:
            if _now() - float(job.get("claimed_at") or job["created"]) > LOST_AFTER:
                done = await finish(
                    workspace_id,
                    job["id"],
                    ok=False,
                    error="the laptop no longer has this job (it restarted or the bridge "
                    "stopped). Ask again.",
                )
                if done is not None:
                    lost.append(done)
    return lost


async def laptop(workspace_id: str) -> dict[str, Any]:
    """{online, machine, folders, running, last_seen}."""
    live = await valkey().get(_hb_key(workspace_id))
    seen = live or await valkey().get(f"cb:seen:{workspace_id}")
    beat = json.loads(seen) if seen else {}
    return {
        "online": bool(live),
        "machine": beat.get("machine") or "",
        "folders": beat.get("folders") or [],
        "running": beat.get("running") or [],
        "claude": beat.get("claude") or "",
        "last_seen": beat.get("at"),
    }


def folder_known(folders: list[dict], folder: str) -> bool:
    """Does the laptop's list name this folder (by name, or by path or a path inside one)?
    The laptop checks again itself; this is for a quick, helpful answer."""
    f = folder.strip().strip('"').replace("\\", "/").rstrip("/").lower()
    for x in folders:
        name = (x.get("name") or "").lower()
        path = (x.get("path") or "").replace("\\", "/").rstrip("/").lower()
        if f == name or (path and (f == path or f.startswith(path + "/"))):
            return True
    return False


# ---------------------------------------------------------------- jobs


def _job_key(job_id: str) -> str:
    return f"cb:job:{job_id}"


async def get_job(workspace_id: str, job_id: str) -> dict | None:
    raw = await valkey().get(_job_key(job_id))
    if not raw:
        return None
    job = json.loads(raw)
    return job if job.get("ws") == workspace_id else None


async def _save(job: dict) -> None:
    await valkey().set(_job_key(job["id"]), json.dumps(job), ex=JOB_TTL)


def _last_key(ws: str, chat: str | None, folder: str) -> str:
    f = folder.strip().replace("\\", "/").rstrip("/").lower()
    return f"cb:last:{ws}:{chat or '-'}:{hashlib.sha256(f.encode()).hexdigest()[:16]}"


async def last_session(workspace_id: str, chat: str | None, folder: str) -> str | None:
    """The Claude Code session this chat last had in this folder (to continue it)."""
    return await valkey().get(_last_key(workspace_id, chat, folder))


async def create_job(
    workspace_id: str,
    user_id: str,
    folder: str,
    prompt: str,
    *,
    agent_id: str | None = None,
    session_id: str | None = None,
    resume: str | None = None,
    source: str = "chat",
) -> dict:
    job = {
        "id": "cj_" + secrets.token_hex(6),
        "ws": workspace_id,
        "user": user_id,
        "folder": folder.strip()[:400],
        "prompt": prompt.strip()[:MAX_PROMPT],
        "resume": resume,
        "agent": agent_id,
        "session": session_id,
        "source": source,
        "status": "queued",
        "created": _now(),
        "claimed_at": None,
        "started": None,
        "finished": None,
        "result": None,
        "error": None,
        "claude_session": None,
        "cost_usd": None,
        "events": [],
    }
    await _save(job)
    await valkey().zadd(f"cb:jobs:{workspace_id}", {job["id"]: job["created"]})
    await valkey().expire(f"cb:jobs:{workspace_id}", JOB_TTL)
    await valkey().rpush(f"cb:queue:{workspace_id}", job["id"])
    await valkey().expire(f"cb:queue:{workspace_id}", JOB_TTL)
    return job


async def recent(workspace_id: str, n: int = 20) -> list[dict]:
    key = f"cb:jobs:{workspace_id}"
    ids = await valkey().zrevrange(key, 0, max(0, n - 1))
    out = []
    for i in ids:
        job = await get_job(workspace_id, i)
        if job is None:
            await valkey().zrem(key, i)
        else:
            out.append(job)
    return out


async def claim(workspace_id: str, wait: float = 0) -> tuple[dict | None, list[dict]]:
    """The next waiting job for the laptop (now marked claimed), waiting up to `wait` seconds
    for one. Also returns the jobs dropped for waiting too long (to tell their chats)."""
    expired: list[dict] = []
    deadline = _now() + max(0.0, min(wait, 50.0))
    while True:
        jid = await valkey().lpop(f"cb:queue:{workspace_id}")
        if jid:
            job = await get_job(workspace_id, jid)
            if job is None or job["status"] != "queued":
                continue
            if _now() - job["created"] > QUEUE_TTL:
                job.update(status="expired", finished=_now(), error="the laptop was away")
                await _save(job)
                expired.append(job)
                continue
            job.update(status="claimed", claimed_at=_now())
            await _save(job)
            return job, expired
        if _now() >= deadline:
            return None, expired
        await asyncio.sleep(1.0)


async def event(workspace_id: str, job_id: str, events: list[dict]) -> dict | None:
    job = await get_job(workspace_id, job_id)
    if job is None or job["status"] not in ACTIVE:
        return job
    for e in events[:20]:
        if not isinstance(e, dict):
            continue
        kind = str(e.get("kind") or "note")[:20]
        if kind == "started":
            job.update(status="running", started=_now())
        job["events"].append({"at": _now(), "kind": kind, "text": str(e.get("text") or "")[:500]})
    job["events"] = job["events"][-MAX_EVENTS:]
    await _save(job)
    return job


async def finish(
    workspace_id: str,
    job_id: str,
    *,
    ok: bool,
    text: str = "",
    error: str = "",
    claude_session: str | None = None,
    cost_usd: float | None = None,
    duration_ms: int | None = None,
) -> dict | None:
    """The job ended. Returns it once (None when unknown or already ended): the caller
    delivers it."""
    job = await get_job(workspace_id, job_id)
    if job is None or job["status"] not in ACTIVE:
        return None
    if not await valkey().set(f"cb:fin:{job_id}", "1", nx=True, ex=JOB_TTL):
        return None  # two reports at once: one delivery
    job.update(
        status="done" if ok else "failed",
        finished=_now(),
        result=(text or "")[:MAX_RESULT],
        error=(error or "")[:2000] or None,
        claude_session=claude_session or job.get("claude_session"),
        cost_usd=cost_usd,
        duration_ms=duration_ms,
    )
    await _save(job)
    if job.get("claude_session"):
        await valkey().set(
            _last_key(workspace_id, job.get("session"), job["folder"]),
            job["claude_session"],
            ex=LAST_TTL,
        )
    return job


async def cancel(workspace_id: str, job_id: str) -> dict | None:
    job = await get_job(workspace_id, job_id)
    if job is None or job["status"] != "queued":
        return None
    job.update(status="cancelled", finished=_now())
    await _save(job)
    return job


def public(job: dict, full: bool = False) -> dict:
    """What the web page and the tools see of a job."""
    out = {
        k: job.get(k)
        for k in (
            "id",
            "folder",
            "status",
            "created",
            "started",
            "finished",
            "error",
            "cost_usd",
            "source",
            "claude_session",
        )
    }
    out["prompt"] = (job.get("prompt") or "")[: 20_000 if full else 300]
    res = job.get("result") or ""
    out["result"] = res if full else res[:600]
    out["events"] = (job.get("events") or [])[-(MAX_EVENTS if full else 3) :]
    return out


def for_laptop(job: dict) -> dict:
    """What the laptop needs to run the job."""
    return {k: job.get(k) for k in ("id", "folder", "prompt", "resume", "created")}
