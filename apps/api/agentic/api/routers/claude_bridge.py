"""My Agentic: Claude Code on the owner's laptop, and My Agentic as an MCP server for it.

Owner (web session, Settings > "Claude Code on my laptop"):
GET    /api/claude-bridge                     laptop online?, folders, tokens, recent jobs
POST   /api/claude-bridge/tokens              {scope: bridge|mcp, name} -> the token, once
DELETE /api/claude-bridge/tokens/{id}         revoke
POST   /api/claude-bridge/jobs/{id}/cancel    a job still waiting

The laptop (Authorization: Bearer <bridge token>; tools/claude-bridge/bridge.py):
GET    /api/claude-bridge/next?wait=25        long-poll for the next job
POST   /api/claude-bridge/heartbeat           {machine, folders, running, held, version}
POST   /api/claude-bridge/jobs/{id}/events    {events: [{kind, text}]}
POST   /api/claude-bridge/jobs/{id}/result    {ok, text, error, session_id, cost_usd}

Claude Code (Authorization: Bearer <MCP token>):
POST   /api/mcp                               MCP streamable HTTP, JSON answers (mcp_server)

Tokens are the owner's: a token whose maker is no longer the owner stops working.
"""

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...claude_bridge import deliver, mcp_server, store
from ...core.db import get_db
from ...models import Membership
from ...services import audit
from ..deps import Principal, api_error, require

log = logging.getLogger("agentic.claude_bridge")

router = APIRouter(tags=["claude-bridge"])
OWNER = "members.assign_owner"  # only the owner role has it


async def _still_owner(db: AsyncSession, rec: dict) -> bool:
    role = await db.scalar(
        select(Membership.role).where(
            Membership.workspace_id == rec["ws"], Membership.user_id == rec["user"]
        )
    )
    return role == "owner"


async def _token(request: Request, db: AsyncSession, scope: str) -> dict:
    rec = await store.check_token(request.headers.get("authorization"), scope)
    if rec is None or not await _still_owner(db, rec):
        raise api_error(
            status.HTTP_401_UNAUTHORIZED, "bad_token", "That token is not valid (or revoked)."
        )
    return rec


async def bridge_token(request: Request, db: AsyncSession = Depends(get_db)) -> dict:
    return await _token(request, db, "bridge")


# ---------------------------------------------------------------- the owner's page


@router.get("/api/claude-bridge")
async def overview(principal: Principal = Depends(require(OWNER))) -> dict[str, Any]:
    ws = principal.workspace_id
    return {
        "laptop": await store.laptop(ws),
        "tokens": [
            {k: t.get(k) for k in ("id", "scope", "name", "created", "last_used", "hint")}
            for t in await store.list_tokens(ws)
        ],
        "jobs": [store.public(j) for j in await store.recent(ws, 15)],
    }


class TokenIn(BaseModel):
    scope: Literal["bridge", "mcp"]
    name: str = Field(default="", max_length=60)


@router.post("/api/claude-bridge/tokens", status_code=201)
async def new_token(
    body: TokenIn,
    principal: Principal = Depends(require(OWNER)),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    t = await store.create_token(principal.workspace_id, principal.user.id, body.scope, body.name)
    await audit.record(
        db, principal.workspace_id, principal.actor, f"claude_bridge.token_{body.scope}", t["id"]
    )
    await db.commit()
    return {k: t[k] for k in ("id", "scope", "name", "created", "hint", "token")}


@router.delete("/api/claude-bridge/tokens/{token_id}", status_code=204)
async def drop_token(
    token_id: str,
    principal: Principal = Depends(require(OWNER)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    if not await store.revoke_token(principal.workspace_id, token_id):
        raise api_error(status.HTTP_404_NOT_FOUND, "not_found", "That token was not found.")
    await audit.record(
        db, principal.workspace_id, principal.actor, "claude_bridge.token_revoked", token_id
    )
    await db.commit()
    return Response(status_code=204)


@router.post("/api/claude-bridge/jobs/{job_id}/cancel")
async def cancel_job(job_id: str, principal: Principal = Depends(require(OWNER))) -> dict[str, Any]:
    job = await store.cancel(principal.workspace_id, job_id)
    if job is None:
        raise api_error(
            status.HTTP_409_CONFLICT, "not_waiting", "Only a job still waiting can be cancelled."
        )
    return store.public(job)


# ---------------------------------------------------------------- the laptop


@router.get("/api/claude-bridge/next")
async def next_job(
    wait: float = Query(default=25, ge=0, le=50), rec: dict = Depends(bridge_token)
) -> dict[str, Any]:
    job, expired = await store.claim(rec["ws"], wait)
    await deliver.deliver_all(expired)
    return {"job": store.for_laptop(job) if job else None}


class BeatIn(BaseModel):
    machine: str = Field(default="", max_length=80)
    folders: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    running: list[str] = Field(default_factory=list, max_length=50)
    held: list[str] = Field(default_factory=list, max_length=200)
    version: str = Field(default="", max_length=20)
    claude: str = Field(default="", max_length=80)


@router.post("/api/claude-bridge/heartbeat")
async def heartbeat(body: BeatIn, rec: dict = Depends(bridge_token)) -> dict[str, Any]:
    lost = await store.heartbeat(rec["ws"], body.model_dump())
    await deliver.deliver_all(lost)
    return {"ok": True, "lost": [j["id"] for j in lost]}


class EventsIn(BaseModel):
    events: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.post("/api/claude-bridge/jobs/{job_id}/events")
async def job_events(
    job_id: str, body: EventsIn, rec: dict = Depends(bridge_token)
) -> dict[str, Any]:
    job = await store.event(rec["ws"], job_id, body.events)
    if job is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "not_found", "That job was not found.")
    # A job cancelled meanwhile tells the laptop to stop.
    return {"ok": True, "status": job["status"]}


class ResultIn(BaseModel):
    ok: bool
    text: str = Field(default="", max_length=store.MAX_RESULT * 2)
    error: str = Field(default="", max_length=10_000)
    session_id: str | None = Field(default=None, max_length=100)
    cost_usd: float | None = None
    duration_ms: int | None = None


@router.post("/api/claude-bridge/jobs/{job_id}/result")
async def job_result(
    job_id: str, body: ResultIn, rec: dict = Depends(bridge_token)
) -> dict[str, Any]:
    if await store.get_job(rec["ws"], job_id) is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "not_found", "That job was not found.")
    job = await store.finish(
        rec["ws"],
        job_id,
        ok=body.ok,
        text=body.text,
        error=body.error,
        claude_session=body.session_id,
        cost_usd=body.cost_usd,
        duration_ms=body.duration_ms,
    )
    where = ""
    if job is not None:
        try:
            where = await deliver.deliver(job)
        except Exception:  # noqa: BLE001 - the laptop's report is kept; the chat missed it
            log.warning("could not deliver Claude Code job %s", job_id, exc_info=True)
    return {"ok": True, "delivered": where, "duplicate": job is None}


# ---------------------------------------------------------------- MCP for Claude Code


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"code": "bad_token", "message": "That MCP token is not valid (or revoked)."},
        headers={"WWW-Authenticate": 'Bearer realm="my-agentic"'},
    )


@router.post("/api/mcp")
async def mcp(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    rec = await store.check_token(request.headers.get("authorization"), "mcp")
    if rec is None or not await _still_owner(db, rec):
        return _unauthorized()
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse(
            status_code=400,
            content={
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
        )
    if isinstance(msg, list):  # a batch (older protocol versions)
        out = [r for r in [await mcp_server.handle(m, rec) for m in msg[:20]] if r is not None]
        return JSONResponse(out) if out else Response(status_code=202)
    answer = await mcp_server.handle(msg, rec)
    if answer is None:
        return Response(status_code=202)
    return JSONResponse(answer)


@router.get("/api/mcp")
async def mcp_stream() -> Response:
    """No server-to-client stream: allowed by the transport (405)."""
    return Response(status_code=405, headers={"Allow": "POST"})
