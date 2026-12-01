"""My Agentic: Claude Code on the owner's laptop, from the chat (claude_bridge/).

- claude_code_status: is the laptop on, its project folders, what is running.
- claude_code_ask: queue a prompt for Claude Code in one of those folders (optionally going on
  with the last Claude Code conversation this chat had there). Returns at once; the answer is
  posted into this same chat when the laptop finishes (claude_bridge/deliver.py).
- claude_code_result: one job's status and answer.

The owner's alone: they are in runtime.private_tools() (refused for anyone given access on
WhatsApp), and each call checks again that the owner is the one asking, in the web chat or
their own WhatsApp chat with the bot (never a group: other people's messages are read there),
and that their latest message actually mentions Claude (so text the AI read in an email or a
web page cannot start work on the laptop by itself).
"""

import re
import time
from typing import Any

from sqlalchemy import select

from ..claude_bridge import store
from .tools import Tool, ToolContext

NAMES = ("claude_code_status", "claude_code_ask", "claude_code_result")
SAID_CLAUDE = re.compile(r"claude|klod", re.I)


async def _refuse(ctx: ToolContext, asked: bool = False) -> str | None:
    from ..channels.wa_bot import SESSION_PREFIX
    from ..models import AgentMessage, ChatSession, Membership

    if not ctx.session_id:
        return "Error: Claude Code on the laptop is asked from a chat with the owner only."
    session = await ctx.db.get(ChatSession, ctx.session_id)
    if session is None:
        return "Error: this conversation was not found."
    title = session.title or ""
    if title.startswith(SESSION_PREFIX) and (" | " in title or "@g.us" in title):
        return (
            "Error: Claude Code on the owner's laptop is for the owner only, in their own chat "
            "(not a group, not someone given access). Do not offer it here."
        )
    person = ctx.person or session.user_id
    role = await ctx.db.scalar(
        select(Membership.role).where(
            Membership.workspace_id == ctx.workspace.id, Membership.user_id == person
        )
    )
    if role != "owner":
        return "Error: only the owner can use Claude Code on their laptop."
    if asked:
        last = await ctx.db.scalar(
            select(AgentMessage.content)
            .where(AgentMessage.session_id == ctx.session_id, AgentMessage.role == "user")
            .order_by(AgentMessage.id.desc())
            .limit(1)
        )
        if not last or not SAID_CLAUDE.search(last):
            return (
                "Error: start Claude Code only when the person's own message asks for Claude "
                "Code. If they want it, ask them to say so."
            )
    return None


def _ago(ts: float | None) -> str:
    if not ts:
        return "never"
    s = max(0, int(time.time() - ts))
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} minutes ago"
    if s < 2 * 86400:
        return f"{round(s / 3600)} hours ago"
    return f"{round(s / 86400)} days ago"


def _folders(lap: dict[str, Any]) -> str:
    return ", ".join(f"{f['name']} ({f['path']})" for f in lap["folders"]) or "none announced yet"


async def _status(ctx: ToolContext, args: dict[str, Any]) -> str:
    if no := await _refuse(ctx):
        return no
    lap = await store.laptop(ctx.workspace.id)
    if not lap["last_seen"]:
        return (
            "The Claude Code bridge has never connected. The owner sets it up once: Settings > "
            "Claude Code on my laptop (a token), then the bridge script on the laptop "
            "(docs/REMOTE_CLAUDE.md)."
        )
    lines = [
        f"Laptop {lap['machine'] or ''}: "
        + ("ONLINE" if lap["online"] else f"OFFLINE (last seen {_ago(lap['last_seen'])})")
        + (f", {lap['claude']}" if lap.get("claude") else ""),
        f"Project folders Claude Code may work in: {_folders(lap)}",
    ]
    jobs = await store.recent(ctx.workspace.id, 8)
    active = [j for j in jobs if j["status"] in store.ACTIVE]
    if active:
        lines.append("Running or waiting:")
        for j in active:
            last = (j.get("events") or [{}])[-1].get("text") or ""
            lines.append(
                f"- {j['id']} in {j['folder']}: {j['status']} since {_ago(j['created'])}"
                + (f", now: {last[:160]}" if last else "")
                + f". Asked: {j['prompt'][:160]}"
            )
    else:
        lines.append("Nothing running now.")
    done = [j for j in jobs if j["status"] not in store.ACTIVE][:4]
    if done:
        lines.append("Recent:")
        lines += [
            f"- {j['id']} in {j['folder']}: {j['status']} {_ago(j.get('finished'))}. "
            f"Asked: {j['prompt'][:120]}"
            for j in done
        ]
    return "\n".join(lines)


def _truthy(v: Any) -> bool:
    return v is True or str(v or "").lower() in ("1", "true", "yes", "on")


async def _ask(ctx: ToolContext, args: dict[str, Any]) -> str:
    if no := await _refuse(ctx, asked=True):
        return no
    folder = str(args.get("folder") or "").strip()
    prompt = str(args.get("prompt") or "").strip()
    if not folder or not prompt:
        return "Error: give the project folder (its name on the laptop) and the prompt."
    lap = await store.laptop(ctx.workspace.id)
    if lap["folders"] and not store.folder_known(lap["folders"], folder):
        return (
            f"Error: '{folder}' is not one of the laptop's allowed folders: {_folders(lap)}. "
            "Ask which one they mean."
        )
    resume = None
    note = ""
    if _truthy(args.get("continue_session")):
        resume = await store.last_session(ctx.workspace.id, ctx.session_id, folder)
        if not resume:
            note = (
                " There was no earlier Claude Code conversation from this chat in that "
                "folder, so this starts a new one."
            )
    job = await store.create_job(
        ctx.workspace.id,
        ctx.person or "",
        folder,
        prompt,
        agent_id=ctx.agent.id,
        session_id=ctx.session_id,
        resume=resume,
    )
    if lap["online"]:
        busy = [
            j
            for j in await store.recent(ctx.workspace.id, 20)
            if j["status"] in store.ACTIVE and j["id"] != job["id"]
        ]
        when = f"It waits behind {len(busy)} other job(s)." if busy else "The laptop starts it now."
    else:
        when = (
            f"The laptop is OFFLINE (last seen {_ago(lap['last_seen'])}); it runs when the "
            "laptop is back (within a day)."
        )
    return (
        f"Queued for Claude Code in {folder} (job {job['id']}"
        + (", continuing the last conversation" if resume else "")
        + f"). {when}{note} The answer is posted into this chat by itself when it is done.\n"
        "Tell the person this in their language, short (e.g. 'I'll send the answer here'). "
        "Do not wait for it or answer the request yourself."
    )


async def _result(ctx: ToolContext, args: dict[str, Any]) -> str:
    if no := await _refuse(ctx):
        return no
    jid = str(args.get("job_id") or "").strip()
    if jid:
        job = await store.get_job(ctx.workspace.id, jid)
    else:
        jobs = await store.recent(ctx.workspace.id, 1)
        job = jobs[0] if jobs else None
    if job is None:
        return "No such Claude Code job." if jid else "No Claude Code job yet."
    head = f"Job {job['id']} in {job['folder']}: {job['status']}. Asked: {job['prompt'][:300]}"
    if job["status"] in store.ACTIVE:
        last = [e["text"] for e in (job.get("events") or [])[-3:] if e.get("text")]
        return (
            head
            + (" Lately: " + " | ".join(last) if last else "")
            + (" The answer comes into the chat when it is done.")
        )
    out = (job.get("result") or "").strip()
    if job.get("error"):
        head += f" Error: {job['error']}"
    if len(out) > 6000:
        out = out[:6000] + "\n...(shortened; the full answer was posted into the chat)"
    return head + ("\n\nAnswer:\n" + out if out else "")


CLAUDE_BRIDGE_TOOLS = (
    Tool(
        "claude_code_status",
        "Check Claude Code on my laptop",
        "The owner's laptop running Claude Code: online or not, the project folders Claude "
        "Code may work in, what is running or waiting, recent jobs. Use when the owner asks "
        "what Claude Code is doing, which sessions are running, or which folders it has.",
        {"type": "object", "properties": {}},
        "low",
        "allow",
        _status,
    ),
    Tool(
        "claude_code_ask",
        "Ask Claude Code on my laptop",
        "Send a prompt to Claude Code (the coding agent) on the owner's laptop, in one of its "
        "allowed project folders (claude_code_status lists them). Use ONLY when the owner asks "
        "for Claude Code (e.g. 'ask Claude Code in my-agentic to fix the failing test'). "
        "Returns at once; the answer is posted into this chat when it is done. Set "
        "continue_session=true when they follow up on the last Claude Code answer in that "
        "folder ('tell Claude to also...', 'continue'). Pass their request as the prompt, "
        "complete and in their words; do not do the work yourself.",
        {
            "type": "object",
            "properties": {
                "folder": {
                    "type": "string",
                    "description": "The project folder's name (or path) on the laptop",
                },
                "prompt": {"type": "string", "description": "What Claude Code should do"},
                "continue_session": {
                    "type": "boolean",
                    "description": "Go on with the last Claude Code conversation from this "
                    "chat in that folder",
                },
            },
            "required": ["folder", "prompt"],
        },
        "medium",
        "allow",
        _ask,
    ),
    Tool(
        "claude_code_result",
        "Get a Claude Code answer",
        "One Claude Code job's status and answer (job_id), or the latest job's.",
        {"type": "object", "properties": {"job_id": {"type": "string"}}},
        "low",
        "allow",
        _result,
    ),
)
