"""The agent loop. Each call to `run_task_step` is one Temporal activity: it loads the task's
conversation from Postgres, lets the model think and call tools, and stops when it has a
final answer, needs a person (approval or question), or used its step allowance.

All state lives in the database, so a crashed worker simply re-runs the step.
"""

import asyncio
import json
import logging
import re
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..assistants.names import ASSISTANT_ONLY
from ..brain import answers
from ..brain import core as core_memory
from ..brain import lessons as brain_lessons
from ..brain.recall import recall_block
from ..core.config import settings
from ..core.db import SessionLocal
from ..core.redact import redact
from ..core.workspace_settings import max_task_model_calls
from ..devices.core import PC_TOOLS, pc_ready
from ..devices.core import personal as pc_personal
from ..engine import acting, gateway
from ..i18n import explicit_lang
from ..i18n import notes as lang_notes
from ..microsoft.access import MAIL_TOOLS, TEAMS_TOOLS, mail_ready, teams_ready
from ..models import (
    Agent,
    AgentMessage,
    Approval,
    ChatSession,
    Meeting,
    Task,
    TaskEvent,
    User,
    Workspace,
)
from ..pulse import client as pulse_client
from ..services import events, prefs
from ..skills import routines
from ..skills import store as skills_store
from ..teams import allowance, budget, colleague, delegation, meetings, objectives
from . import compress, context, goals, policy, scope_guard, verify
from .prompt import system_prompt
from .tools import GLOBAL_DENY, TOOLS, ToolContext, modes_for

log = logging.getLogger("agentic.runtime")

MAX_CALLS_PER_STEP = 6
# Room for a long final answer or a big report in one reply (billed only for what is
# written). 1,500 cut a 34-row report off mid-call, and the fallback model then claimed it
# was done.
TASK_REPLY_TOKENS = 4000
APPROVAL_TTL = timedelta(hours=24)
TOOL_TIMEOUT = 45
BROWSER_ERROR_LIMIT = 3


@dataclass
class StepResult:
    state: str  # done | needs_approval | failed | continue | delegate | meeting | rest
    message: str | None = None
    approval_id: str | None = None
    timeout_seconds: int = 0
    # P7: the workflow runs these, then hands the result back as the tool call's answer.
    call_id: str | None = None
    children: list[dict[str, str]] | None = None  # [{task_id, workflow_id}]
    meeting_id: str | None = None

    def dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- persistence helpers


def _now() -> datetime:
    return datetime.now(UTC)


def to_openai(m: AgentMessage) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.role == "assistant" and m.tool_calls:
        d["tool_calls"] = m.tool_calls
    reasoning = (m.meta or {}).get("reasoning_content")
    if m.role == "assistant" and reasoning:
        # The engine sends it back only to models that need it (engine/client.py).
        d["reasoning_content"] = reasoning
    if m.role == "tool":
        d["tool_call_id"] = m.tool_call_id
        if m.name:
            d["name"] = m.name
    return d


async def _history(
    db: AsyncSession, *, task_id: str | None = None, session_id: str | None = None
) -> list[AgentMessage]:
    q = select(AgentMessage)
    q = (
        q.where(AgentMessage.task_id == task_id)
        if task_id
        else q.where(AgentMessage.session_id == session_id)
    )
    return list((await db.scalars(q.order_by(AgentMessage.id))).all())


def pg_safe(value: Any) -> Any:
    """Text Postgres can store: NUL (0x00) is refused in text and JSON, and web pages, PDFs
    and tools sometimes carry one. Strings in lists and dicts are cleaned too."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, list):
        return [pg_safe(v) for v in value]
    if isinstance(value, dict):
        return {k: pg_safe(v) for k, v in value.items()}
    return value


def _add(
    db: AsyncSession,
    agent: Agent,
    role: str,
    *,
    task_id: str | None = None,
    session_id: str | None = None,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    tool_call_id: str | None = None,
    name: str | None = None,
    meta: dict[str, Any] | None = None,
) -> AgentMessage:
    m = AgentMessage(
        workspace_id=agent.workspace_id,
        agent_id=agent.id,
        task_id=task_id,
        session_id=session_id,
        role=role,
        content=pg_safe(content),
        tool_calls=pg_safe(tool_calls),
        tool_call_id=tool_call_id,
        name=name,
        meta=pg_safe(meta),
        created_at=_now(),
    )
    db.add(m)
    return m


def task_query(task: Task) -> str:
    """The words a compressor ranks rows by: what the job is about."""
    return f"{task.title}\n{task.brief or ''}"


async def _add_tool_result(
    db: AsyncSession,
    agent: Agent,
    *,
    call_id: str,
    name: str,
    content: str,
    query: str,
    args: dict[str, Any] | None = None,
    task_id: str | None = None,
    session_id: str | None = None,
) -> AgentMessage:
    """Store a tool result: the original in `content` (transcripts, the UI, expand_result) and,
    for a big one, the shortened text the model is sent in meta["compressed"] (compress.py)."""
    m = _add(
        db,
        agent,
        "tool",
        task_id=task_id,
        session_id=session_id,
        content=content,
        tool_call_id=call_id,
        name=name,
    )
    if len(content or "") >= compress.MIN_CHARS:
        await db.flush()  # the id goes into the marker that points at expand_result
        words = " ".join(str(v) for v in (args or {}).values() if isinstance(v, str))
        meta = compress.prepare(content, tool=name, query=query, extra=words, message_id=m.id)
        if meta:
            m.meta = meta
    return m


async def task_event(
    db: AsyncSession,
    task: Task,
    kind: str,
    actor: str,
    text: str,
    data: dict[str, Any] | None = None,
) -> None:
    db.add(TaskEvent(task_id=task.id, ts=_now(), kind=kind, actor=actor, text=text, data=data))
    await db.commit()
    await events.publish(
        task.workspace_id,
        "task.event",
        {
            "task_id": task.id,
            "agent_id": task.assignee_agent_id,
            "assignee_user_id": task.assignee_user_id,  # P97: a person's task
            "branch_id": task.branch_id,
            "kind": kind,
            "actor": actor,
            "text": text,
            "tool": (data or {}).get("tool"),
        },
    )


# P56: a task in any of these is not waiting on anyone, so a question it asked earlier is
# void (stopped, finished, sent back): it leaves Approvals and can no longer be answered.
NOT_WAITING = frozenset({"done", "failed", "cancelled", "review", "triage", "ready"})


async def _void_approvals(db: AsyncSession, task: Task) -> list[Approval]:
    rows = list(
        (
            await db.scalars(
                select(Approval).where(Approval.task_id == task.id, Approval.status == "pending")
            )
        ).all()
    )
    for a in rows:
        a.status, a.decided_at, a.decided_by = "cancelled", _now(), "system"
    return rows


async def set_task_status(
    db: AsyncSession,
    task: Task,
    status: str,
    *,
    actor: str = "system",
    note: str | None = None,
    **fields: Any,
) -> None:
    before = task.status
    task.status = status
    # P21: who moves it next is part of the state it is in; a move that does not name one
    # clears the previous owner and action (blocked/review set them explicitly).
    fields.setdefault("blocked_owner", None)
    fields.setdefault("blocked_action", None)
    for k, v in fields.items():
        setattr(task, k, v)
    void = await _void_approvals(db, task) if status in NOT_WAITING else []
    await db.commit()
    for a in void:
        await events.publish(
            task.workspace_id,
            "approval.resolved",
            {
                "approval_id": a.id,
                "status": "cancelled",
                "task_id": task.id,
                "agent_id": a.agent_id,
            },
        )
    if before != status:
        await task_event(
            db,
            task,
            "status",
            actor,
            note or f"moved it from {before} to {status}",
            {"from": before, "to": status},
        )
    await events.publish(
        task.workspace_id,
        "task.updated",
        {
            "task_id": task.id,
            "status": status,
            "assignee_agent_id": task.assignee_agent_id,
            "assignee_user_id": task.assignee_user_id,  # P97: a person's task
            "branch_id": task.branch_id,
        },
    )


async def agent_thinking(agent: Agent, on: bool) -> None:
    """A model call is in flight (the office shows a "..." bubble). Overlay, not a state."""
    await events.publish(agent.workspace_id, "agent.thinking", {"agent_id": agent.id, "on": on})


def _brief(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = redact(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def activity(agent: Agent, task: Task | None, kind: str, **data: Any) -> None:
    """One line of what an agent is doing, for the live monitor (persisted for replay).
    kind: think | tool_call | tool_result | answer | ask | browser | wait"""
    await events.publish(
        agent.workspace_id,
        "agent.activity",
        {
            "agent_id": agent.id,
            "agent_name": agent.name,
            "task_id": task.id if task else None,
            "task_title": task.title if task else None,
            "kind": kind,
            **data,
        },
    )


async def agent_status(agent: Agent, status: str, task: Task | None = None) -> None:
    """Live state for the dashboard and, later, the office view."""
    await events.publish(
        agent.workspace_id,
        "agent.status",
        {
            "agent_id": agent.id,
            "status": status,
            "task": {"id": task.id, "title": task.title} if task else None,
        },
    )


ASK_NUDGE = (
    "Your answer ends with a question for the person, but a task's final answer closes "
    "the task and nobody will reply to it. If you need their answer before you can finish, "
    "call ask_human now (with options if it is a choice). If not, give your final answer "
    "without the question."
)


WORK_NUDGE = (
    "Your answer says you will still do some of the work, but a final answer closes the "
    "task: nothing happens after it. Do that work now with your tools (split_work if there "
    "are many items), then give the final answer. If you cannot, say plainly what is left "
    "and why."
)
# "I'm now opening all 34 messages and will report them" closes a task with the work undone.
_PROMISE = re.compile(
    r"\b(i'll|i will|i am going to|i'm going to|i am now|i'm now|i'll do that next|"
    r"next,? i(?:'ll| will))\b[^.?!\n]{0,80}\b(open|do|start|check|read|go through|"
    r"continue|proceed|compile|prepare|report|send|fill|look)",
    re.I,
)


CUT_NUDGE = (
    "Your last reply was cut off by the length limit, so it is incomplete. Give the complete "
    "final answer again, shorter: summarise, or save long content with your tools (a page or "
    "a document) and point to it."
)
CUT_NOTE = "(Note: this answer was cut off at the length limit and may be incomplete.)"


# My Agentic: the same in Malay and the "please wait" kind ("aku akan buat ... tunggu sekejap").
_PROMISE_MORE = re.compile(
    r"\b(aku|saya|kami|i)\s+akan\s+(buat|buatkan|siapkan|hantar|upload|attach|sediakan|kira|"
    r"semak|baca|generate|jana|cari|update|kemas\s*kini)\b|\btunggu\s+(sekejap|kejap|jap|"
    r"sebentar|ya)\b|\b(give me a (moment|minute|few minutes)|please wait|wait a (moment|"
    r"minute|bit)|hold on|one moment)\b",
    re.I,
)
CHAT_WORK_NUDGE = (
    "Your reply promises work, but nothing happens after a chat reply: the person would wait "
    "forever. Do the work now with your tools in this same turn and then answer with the "
    "result. If it is long (many files or steps), start it with work_in_background and say "
    "so. Do not promise again."
)


def promises_more_work(text: str | None) -> bool:
    t = (text or "").replace("\u2019", "'")
    return bool(_PROMISE.search(t) or _PROMISE_MORE.search(t))


def ends_with_question(text: str | None) -> bool:
    """The last line of an answer is a question (what an agent does instead of ask_human)."""
    lines = [ln.strip().strip("*_>#` ").strip() for ln in (text or "").splitlines()]
    last = next((ln for ln in reversed(lines) if ln), "")
    return last.endswith("?")


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _parse_args(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if isinstance(raw, dict):
        return raw, None
    try:
        val = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return None, "The tool arguments were not valid JSON. Try again with valid JSON."
    return (val, None) if isinstance(val, dict) else (None, "Tool arguments must be a JSON object.")


# P39: research reads up to a dozen pages and may re-read failed ones in the agent's own
# browser; web_fetch may fall back to the browser too.
SLOW_TOOLS = {
    "research_gather": 150,
    "deep_research": 240,
    "copy_file_with_changes": 150,  # My Agentic: a long PDF is searched and redrawn page by page
    "check_ai_text": 90,  # My Agentic: classifier windows + the AI reviewer
    "humanize_writing": 300,  # a long paper is edited part by part
    "web_fetch": 90,
    "web_search": 90,
    "tender_analyze": 420,  # My Agentic: a whole tender document, part by part
    "tender_suppliers": 240,  # web research + the shortlist
    "tender_rfq_drafts": 120,  # one mailbox draft per supplier
    "browser_run_script": 120,  # My Agentic: an eP page script may poll up to 90 s
    "eperolehan_flow": 240,  # several paced eP pages (login, open, rows of two tabs)
    "eperolehan_fill": 300,  # a Sedia fill + Simpan, or an upload of a large file
}


async def owner_asks(
    db: AsyncSession, agent: Agent, task: Task | None = None, person: str | None = None
) -> bool:
    """P51: a person's own AI (their twin or assistant) opens their mail and their computer
    only for them, and only when they are the one who set the work going. A manager who chats
    with a staff member's twin, gives it a task, or revises its work gets its help but never
    that person's inbox, PC or Teams. Office/system work (e.g. a shared mailbox) does not
    count as the person personally asking, so it gets no personal tools either."""
    if not agent.owner_user_id:
        return True
    if task is not None:
        who = await allowance.person_of_task(db, task)
        return who is not None and who == agent.owner_user_id
    return person == agent.owner_user_id


# My Agentic: tools held back for this turn (someone else on the owner's WhatsApp asked:
# channels/wa_bot sets it for the "assistant" access level). Not offered, and refused if called.
TURN_DENY: ContextVar[frozenset[str]] = ContextVar("turn_deny", default=frozenset())


def private_tools() -> frozenset[str]:
    """The owner's own things: mail, the inbox, Teams, their computer, calendar, saved logins
    and the office overview their private assistant sees."""
    from ..assistants.names import ASSISTANT_ONLY
    from .claude_bridge_tools import NAMES as CLAUDE_CODE_TOOLS  # My Agentic: the laptop
    from .inbox_tools import INBOX_TOOLS

    return frozenset(
        {*MAIL_TOOLS, *TEAMS_TOOLS, *PC_TOOLS, *ASSISTANT_ONLY, *(t.name for t in INBOX_TOOLS)}
        | {"browser_login", "save_format", "work_in_background", "social_topic_report"}
        | set(CLAUDE_CODE_TOOLS)
        | {"tender_rfq_drafts", "tender_desk"}  # the owner's mailbox and background jobs
        | {"browser_run_script", "eperolehan_flow", "eperolehan_fill"}  # the owner's eP logins
    )


async def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> str:
    limit = SLOW_TOOLS.get(name, TOOL_TIMEOUT)
    if name in TURN_DENY.get():
        return (
            "Error: the person asking is not the owner, and this tool uses the owner's private "
            "things. Help them without it, or say the owner must ask."
        )
    if (name in PC_TOOLS or name in MAIL_TOOLS or name in TEAMS_TOOLS) and not await owner_asks(
        ctx.db, ctx.agent, ctx.task, ctx.person
    ):
        return (
            "Error: this is your person's own mail and computer; only they can ask you to use "
            "them. Help with the rest, or say they must ask you themselves."
        )
    try:
        return pg_safe(await asyncio.wait_for(TOOLS[name].handler(ctx, args), timeout=limit))
    except TimeoutError:
        return f"Error: {TOOLS[name].label} took longer than {limit} s."
    except Exception as e:  # noqa: BLE001 - a broken tool must not kill the task
        log.warning("tool %s failed", name, exc_info=True)
        return f"Error: {TOOLS[name].label} failed ({e.__class__.__name__}: {e})."


# P29: tools with an effect outside the conversation. A step retried after the tool ran but
# before its result was saved must not do it again (a second notice, a second meeting).
SIDE_EFFECTS = frozenset(
    {
        "notify_person",
        "message_agent",
        "calendar_create_event",
        "calendar_update_event",
        "calendar_cancel_event",
        "create_task",
        "schedule_task",
        "cancel_schedule",
        "email_draft",
        "email_draft_reply",
        "tool_call",
    }
)
ONCE_TTL = 7 * 86400
_RUNNING = "\x00running"
MAYBE_DONE = (
    "This action may already have been done: the worker restarted while it was running, so "
    "it was not repeated. Check whether it happened before trying again."
)


async def run_tool_once(ctx: ToolContext, name: str, args: dict[str, Any], call_id: str) -> str:
    """run_tool, at most once per (task, call) for SIDE_EFFECTS tools: a retry gets the
    recorded result instead of a second run (P29)."""
    if name not in SIDE_EFFECTS or ctx.task is None or not call_id:
        return await run_tool(ctx, name, args)
    from ..core.valkey import valkey

    key = f"toolonce:{ctx.task.id}:{call_id}"
    try:
        claimed = await valkey().set(key, _RUNNING, nx=True, ex=ONCE_TTL)
        prior = None if claimed else await valkey().get(key)
    except Exception:  # noqa: BLE001 - no Valkey: run it, as before
        log.warning("no idempotency marker for %s", key, exc_info=True)
        return await run_tool(ctx, name, args)
    if not claimed:
        return MAYBE_DONE if prior in (None, _RUNNING) else str(prior)
    result = await run_tool(ctx, name, args)
    try:
        await valkey().set(key, result, ex=ONCE_TTL)
    except Exception:  # noqa: BLE001
        log.warning("could not record the result for %s", key, exc_info=True)
    return result


HELP_HINT = (
    "\n\n[Tip: if this is outside your expertise, do not keep retrying. A colleague can check it "
    "for you: ask_colleague(agent='<the expertise you need, e.g. software engineer>', "
    "kind='help', question='<what you need>', context='<what you tried and the exact error>'). "
    "Fixes are saved as lessons, so the office learns it once.]"
)
_FAILED = re.compile(r"Traceback \(most recent call last\)|Exit code: -?[1-9]")
_NO_HINT = frozenset({"ask_colleague", "consult", "delegate", "split_work", "ask_human"})


def _stuck(name: str, result: str) -> bool:
    """A tool result that means the agent hit a real problem (not an approval or a hint)."""
    if name in _NO_HINT or name.startswith("browser_"):  # the browser has its own recovery
        return False
    return result.lstrip().startswith("Error") or bool(_FAILED.search(result))


async def _help_hint_once(db: AsyncSession, task: Task, agent: Agent) -> bool:
    """Show the ask-for-help tip at most once per task, and only when asking is possible."""
    if task.depth >= colleague.MAX_DEPTH or modes_for(agent).get("ask_colleague") == "deny":
        return False
    shown = await db.scalar(
        select(TaskEvent.id).where(TaskEvent.task_id == task.id, TaskEvent.kind == "hint")
    )
    if shown:
        return False
    await task_event(db, task, "hint", "system", "suggested asking a colleague for help")
    return True


def _browser_tool_error(text: str) -> bool:
    """Whether a browser result is a real failure, rather than an approval hint or a call
    the model got wrong ("Error: give a ref..."), which it fixes on its next try."""
    t = text.lstrip()
    return (
        t.startswith("Error:")
        and "SUBMIT_NEEDS_APPROVAL:" not in t
        and not t.startswith("Error: give ")
    )


def _browser_error_streak(history: list[AgentMessage]) -> int:
    """Count the latest consecutive browser failures across model turns."""
    streak = 0
    for message in reversed(history):
        if message.role == "assistant":
            continue
        if message.role != "tool" or not (message.name or "").startswith("browser_"):
            break
        if not _browser_tool_error(message.content or ""):
            break
        streak += 1
    return streak


TEAM_TOOLS = ("delegate", "consult", "ask_colleague", "split_work")


MCP_BRIDGE = ("tool_search", "tool_describe", "tool_call")


async def _has_mcp(db: AsyncSession, workspace_id: str) -> bool:
    from ..models import McpServer

    return bool(
        await db.scalar(
            select(McpServer.id).where(
                McpServer.workspace_id == workspace_id, McpServer.enabled.is_(True)
            )
        )
    )


def offered_tools(
    agent: Agent,
    task: Task | None = None,
    *,
    mcp: bool = False,
    pc: bool = False,
    mail: bool = False,
    teams: bool = False,
) -> list[dict[str, Any]]:
    """Denied tools are not even shown to the model. Team tools exist only inside tasks, and
    delegate only for orchestrators above their depth cap. The MCP bridge is shown only when
    the workspace has a connected MCP server, so offices that use none pay no prompt tokens.
    The PC tools (P31) only when `pc` (devices.core.pc_ready: the person's own AI, with a
    linked computer). The Outlook tools (P34) only when `mail` (microsoft.access.mail_ready:
    its person's own Outlook, or a shared mailbox assigned to it)."""
    out = []
    held = TURN_DENY.get()
    for n, mode in modes_for(agent).items():
        if mode == "deny" or n in GLOBAL_DENY or n in held:
            continue
        if n in MCP_BRIDGE and not mcp:
            continue
        if n == "run_python" and not settings.sandbox_url:
            continue
        if n.startswith("browser_") and not settings.browser_url:  # small servers: no browser
            continue
        if n in ASSISTANT_ONLY and not agent.private:  # a person's assistant only (P16)
            continue
        if n in PC_TOOLS and not (pc and pc_personal(agent)):  # their own computer (P31)
            continue
        if n in MAIL_TOOLS and not mail:  # a mailbox it may use (P34)
            continue
        if n in TEAMS_TOOLS and not teams:  # its person's own Teams (P52)
            continue
        if n == "delegate" and not delegation.can_delegate(agent, task):
            continue
        if n == "consult" and task is None:
            continue
        if n == "split_work" and not delegation.can_split(agent, task):
            continue
        if n == "ask_colleague" and (task is None or task.depth >= colleague.MAX_DEPTH):
            continue
        out.append(TOOLS[n].schema())
    return out


def _waiting(a: Approval) -> StepResult:
    return StepResult(
        "needs_approval",
        approval_id=a.id,
        timeout_seconds=max(60, int((a.expires_at - _now()).total_seconds())),
    )


async def add_tool_result(
    db: AsyncSession, task_id: str, call_id: str, name: str, content: str
) -> bool:
    """Answer a tool call once (activities may retry). False if it was already answered."""
    task = await db.get(Task, task_id)
    agent = await db.get(Agent, task.assignee_agent_id) if task and task.assignee_agent_id else None
    if task is None or agent is None:
        return False
    done = await db.scalar(
        select(AgentMessage.id).where(
            AgentMessage.task_id == task_id,
            AgentMessage.role == "tool",
            AgentMessage.tool_call_id == call_id,
        )
    )
    if done is not None:
        return False
    await _add_tool_result(
        db,
        agent,
        task_id=task_id,
        call_id=call_id,
        name=name,
        content=content,
        query=task_query(task),
    )
    await db.commit()
    return True


# ---------------------------------------------------------------- tool-call resolution


async def _pending_calls(db: AsyncSession, history: list[AgentMessage]) -> list[dict[str, Any]]:
    """Tool calls from the latest assistant message that have no result yet."""
    last = next((m for m in reversed(history) if m.role == "assistant" and m.tool_calls), None)
    if last is None:
        return []
    answered = {m.tool_call_id for m in history if m.role == "tool" and m.id > last.id}
    return [c for c in last.tool_calls or [] if c.get("id") not in answered]


DECIDED = ("approved", "denied", "answered", "expired")
# P59: a site-budget rest from the browser ("SITE_REST <seconds>: <why>"); the task sleeps.
SITE_REST = re.compile(r"SITE_REST (\d+): ([^\n]*)")
MAX_REST = 12 * 3600


async def _said_no(db: AsyncSession, task: Task, tool: str) -> bool:
    """A person denied this tool earlier in this task (P56: never asked twice)."""
    hit = await db.scalar(
        select(Approval.id)
        .where(Approval.task_id == task.id, Approval.tool_name == tool, Approval.status == "denied")
        .limit(1)
    )
    return hit is not None


async def _known_link(db: AsyncSession, task: Task, url: str) -> bool:
    """P39: did this exact link appear in a tool result of this task (search results, a page
    it read)?"""
    url = url.strip()
    if not url.startswith(("http://", "https://")) or len(url) > 2000:
        return False
    pattern = "%" + url.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    hit = await db.scalar(
        select(AgentMessage.id)
        .where(
            AgentMessage.task_id == task.id,
            AgentMessage.role == "tool",
            AgentMessage.content.like(pattern, escape="\\"),
        )
        .limit(1)
    )
    return hit is not None


async def _resolve_calls(
    db: AsyncSession, ctx: ToolContext, task: Task, history: list[AgentMessage]
) -> StepResult | None:
    agent = ctx.agent
    for call in await _pending_calls(db, history):
        call_id = str(call.get("id"))
        fn = call.get("function") or {}
        name = str(fn.get("name", ""))

        prior = await db.scalar(
            select(Approval)
            .where(Approval.task_id == task.id, Approval.tool_call_id == call_id)
            .order_by(Approval.created_at.desc())
            .limit(1)
        )
        if prior is not None and prior.status == "pending":
            if task.status != "blocked":  # P29: a new run (relaunched) waits on it again
                await _block_for(db, task, agent, prior)
            return _waiting(prior)
        approved_team = False
        if prior is not None and prior.status in DECIDED:
            if prior.status == "approved" and name in TEAM_TOOLS:
                approved_team = True  # P29: an approved team call goes ahead below
            else:
                # P29: a decision its run never applied (the run ended first): apply it now.
                await _apply_decision(db, prior)
                continue

        args, err = _parse_args(fn.get("arguments"))
        if err or args is None:
            _add(
                db,
                agent,
                "tool",
                task_id=task.id,
                content=f"Error: {err}",
                tool_call_id=call_id,
                name=name,
            )
            await db.commit()
            continue

        if name == "ask_human":
            question = str(args.get("question", "")).strip() or "The agent needs your input."
            return _waiting(
                await _create_approval(
                    db, task, agent, "question", name, call_id, args, question, "low", "ask_human"
                )
            )

        decision = await policy.evaluate(agent, name, args)
        if (
            decision.effect == "ask"
            and name == "web_fetch"
            and "web_fetch" not in (agent.tools or {})  # nobody chose "ask" for it on purpose
            and await _known_link(db, task, str(args.get("url") or ""))
        ):
            # P39: opening a link this task's own search results or pages gave is reading,
            # not sending: such a link cannot carry anything out. Research no longer waits on
            # a person for every page. A link the model wrote itself still asks.
            decision = policy.Decision(
                "allow",
                "web_fetch.known_link",
                "the link came from this task's own search results or pages",
                False,
            )
        if name in TEAM_TOOLS and (
            decision.effect == "allow" or (approved_team and decision.effect != "deny")
        ):
            # Coordination inside the office, no outside effect: waits for approval only when
            # a manager set the tool to "ask" for this agent (P29).
            team = await _team_call(db, ctx, task, name, call_id, args)
            if team is not None:
                return team
            continue
        if decision.effect == "deny":
            label = TOOLS[name].label if name in TOOLS else name
            _add(
                db,
                agent,
                "tool",
                task_id=task.id,
                tool_call_id=call_id,
                name=name,
                content=f"Blocked by policy ({decision.rule}): {decision.reason}",
            )
            await db.commit()
            await task_event(
                db,
                task,
                "tool_blocked",
                f"agent:{agent.id}",
                f"was blocked from using {label}: {decision.reason}",
                {"tool": name, "rule": decision.rule, "hardline": decision.hardline},
            )
            continue
        if decision.effect == "ask" and await _said_no(db, task, name):
            # P56: the person already said no to this in this task. Asking again (another
            # page, the same page) only floods them with the same question.
            _add(
                db,
                agent,
                "tool",
                task_id=task.id,
                content=(
                    f"Not asked: the person already said no to {TOOLS[name].label.lower()} in "
                    "this task. Do not ask for it again. Finish with what you have and say what "
                    "you could not do, or use ask_human if you truly cannot go on."
                ),
                tool_call_id=call_id,
                name=name,
            )
            await db.commit()
            continue
        if decision.effect == "ask":
            reason = str(args.get("why") or args.get("reason") or "")
            shown = args
            if name in ("browser_submit", "browser_upload"):
                from . import browser_tools  # late: browser_tools imports this module

                shown = {**args, **(await browser_tools.form_preview(task.id))}
                if name == "browser_upload":
                    files, _ = await browser_tools.upload_files(ctx, args.get("file_ids"))
                    shown["files"] = [f"[{f.id}] {f.name} ({f.size // 1024:,} KB)" for f in files]
                # The page must still be there when the person says yes.
                await browser_tools.hold(task.id, 7200)
            return _waiting(
                await _create_approval(
                    db,
                    task,
                    agent,
                    "tool",
                    name,
                    call_id,
                    shown,
                    reason,
                    TOOLS[name].risk,
                    decision.rule,
                )
            )

        await activity(
            agent, task, "tool_call", tool=name, label=TOOLS[name].label, args=_brief(args)
        )
        result = await run_tool_once(replace(ctx, call_id=call_id), name, args, call_id)
        rest = SITE_REST.search(result) if name.startswith("browser_") else None
        if rest is not None:
            # P59: the site budget says rest, as a person would; the task sleeps, then the
            # agent carries on from here (its browser page stays as it was).
            secs = max(60, min(int(rest.group(1)), MAX_REST))
            back = (_now() + timedelta(seconds=secs)).astimezone(ZoneInfo(ctx.workspace.timezone))
            why = rest.group(2).strip()
            result = (
                f"Paused on the site: {why}. Back at {back:%H:%M}. Carry on where you were "
                "(look at the page again first)."
            )
        if _stuck(name, result) and await _help_hint_once(db, task, agent):
            result += HELP_HINT
        await _add_tool_result(
            db,
            agent,
            task_id=task.id,
            call_id=call_id,
            name=name,
            content=result,
            query=task_query(task),
            args=args,
        )
        await db.commit()
        await activity(agent, task, "tool_result", tool=name, preview=_brief(result, 400))
        if rest is not None:
            await task_event(db, task, "rest", f"agent:{agent.id}", result.split(" Carry on")[0])
            return StepResult("rest", result, timeout_seconds=secs)
        if name.startswith("browser_") and _browser_tool_error(result):
            streak = _browser_error_streak(await _history(db, task_id=task.id))
            if streak >= BROWSER_ERROR_LIMIT:
                return StepResult(
                    "failed",
                    "The browser did not recover after "
                    f"{BROWSER_ERROR_LIMIT} consecutive errors. Last result: {_brief(result, 280)}",
                )
        if name == "report_progress":
            await task_event(db, task, "progress", f"agent:{agent.id}", str(args.get("update", "")))
        else:
            await task_event(
                db,
                task,
                "tool",
                f"agent:{agent.id}",
                f"used {TOOLS[name].label}",
                {"tool": name, "args": args, "result_preview": result[:300]},
            )
    return None


async def _team_call(
    db: AsyncSession, ctx: ToolContext, task: Task, name: str, call_id: str, args: dict[str, Any]
) -> StepResult | None:
    """delegate / consult: hand the work to the workflow, or answer with the reason it can't."""
    agent = ctx.agent
    if name == "ask_colleague":
        try:
            run, known = await colleague.plan(db, task, agent, ctx.workspace, call_id, args)
        except colleague.ColleagueError as e:
            await add_tool_result(db, task.id, call_id, name, f"Error: {e}")
            return None
        if known is not None:
            await add_tool_result(db, task.id, call_id, name, known)
            return None
        if not run:
            await delegation.collect(db, task.id, call_id)
            return None
        return StepResult("delegate", call_id=call_id, children=run)
    if name == "split_work":
        if not delegation.can_split(agent, task):
            await add_tool_result(
                db, task.id, call_id, name, "Error: helpers cannot split their work again."
            )
            return None
        try:
            run = await delegation.plan(db, task, agent, call_id, args, helpers=True)
        except delegation.DelegationError as e:
            await add_tool_result(db, task.id, call_id, name, f"Error: {e}")
            return None
        if not run:
            await delegation.collect(db, task.id, call_id)
            return None
        return StepResult("delegate", call_id=call_id, children=run)
    if name == "delegate":
        if not delegation.can_delegate(agent, task):
            await add_tool_result(
                db, task.id, call_id, name, "Error: you cannot delegate from this task."
            )
            return None
        try:
            run = await delegation.plan(db, task, agent, call_id, args)
        except delegation.DelegationError as e:  # raised before anything is added
            await add_tool_result(db, task.id, call_id, name, f"Error: {e}")
            return None
        if not run:  # every child already finished (a re-run): just collect
            await delegation.collect(db, task.id, call_id)
            return None
        return StepResult("delegate", call_id=call_id, children=run)
    # consult
    called = next(
        (
            e
            for e in (
                await db.scalars(
                    select(TaskEvent).where(
                        TaskEvent.task_id == task.id, TaskEvent.kind == "meeting_called"
                    )
                )
            ).all()
            if (e.data or {}).get("call_id") == call_id
        ),
        None,
    )
    if called is not None:
        m = await db.get(Meeting, (called.data or {}).get("meeting_id"))
        if m is None or m.status != "running":
            await add_tool_result(
                db,
                task.id,
                call_id,
                name,
                meetings.result_for_tool(m) if m else "The meeting is gone.",
            )
            return None
        return StepResult("meeting", call_id=call_id, meeting_id=m.id)
    try:
        refs = args.get("agents") or []
        others = await meetings.resolve_agents(
            db, task.workspace_id, [str(r) for r in refs] if isinstance(refs, list) else []
        )
        for o in others:  # P29: never someone's private assistant or a walled-off company
            if not await delegation.visible(db, agent, o):
                raise meetings.MeetingError(
                    f"No active agent called {o.name!r} you can meet. Use team_directory."
                )
        m = await meetings.create(
            db,
            task.workspace_id,
            str(args.get("topic", "")),
            others,
            f"agent:{agent.id}",
            task_id=task.id,
            initiator=agent,
            rounds=int(args.get("rounds") or 2),
        )
    except (meetings.MeetingError, ValueError, TypeError) as e:  # raised before any add
        await add_tool_result(db, task.id, call_id, name, f"Error: {e}")
        return None
    names = ", ".join(a.name for a in others if a.id != agent.id)
    await task_event(
        db,
        task,
        "meeting_called",
        f"agent:{agent.id}",
        f"called a meeting with {names}: {m.topic[:200]}",
        {"call_id": call_id, "meeting_id": m.id},
    )
    return StepResult("meeting", call_id=call_id, meeting_id=m.id)


async def _budget_gate(
    db: AsyncSession, task: Task, agent: Agent, ws: Workspace
) -> StepResult | None:
    """Over budget: stop and ask a person for more. Near it: warn once. P36: the daily AI
    allowance of the person the task is for comes first; a manager decides on more."""
    person = acting.current()
    if (left := await allowance.check(db, ws, person)) is not None:
        call_id = f"allowance:{left.day}:{left.limit}"
        prior = await db.scalar(
            select(Approval)
            .where(Approval.task_id == task.id, Approval.tool_call_id == call_id)
            .order_by(Approval.created_at.desc())
        )
        if prior is not None and prior.status == "pending":
            return _waiting(prior)
        if prior is not None and prior.status in ("denied", "expired", "cancelled"):
            return StepResult("failed", f"Stopped: {left.note()}")
        who = await db.get(User, person) if person else None
        return _waiting(
            await _create_approval(
                db,
                task,
                agent,
                "budget",
                "budget",
                call_id,
                {**left.dict(), "user_id": person, "person": who.name if who else ""},
                f"{who.name if who else 'This person'} used today's AI allowance "
                f"({left.used:,} of {left.limit or 0:,} tokens). Approve to give half of it "
                "again for today.",
                "medium",
                "allowance.limit",
            )
        )
    if person is None and (pool := await allowance.office_check(db, ws)) is not None:
        # P51: work nobody asked for draws on the office's daily pool.
        call_id = f"office:{pool.day}:{pool.limit}"
        prior = await db.scalar(
            select(Approval)
            .where(Approval.task_id == task.id, Approval.tool_call_id == call_id)
            .order_by(Approval.created_at.desc())
        )
        if prior is not None and prior.status == "pending":
            return _waiting(prior)
        if prior is not None and prior.status in ("denied", "expired", "cancelled"):
            return StepResult("failed", f"Stopped: {pool.note()}")
        return _waiting(
            await _create_approval(
                db,
                task,
                agent,
                "budget",
                "budget",
                call_id,
                pool.dict(),
                f"{pool.note()} Approve to give half of it again for today.",
                "medium",
                "allowance.office",
            )
        )
    st = await budget.state(db, agent, ws.timezone)
    if not st.over:
        await budget.alert_if_near(db, agent, ws, st)
        return await objectives.gate(db, task, agent, ws)  # P21: the objective's budget
    daily = bool(st.token_limit and st.token_ratio >= 1)
    key = st.periods.day if daily else st.periods.month
    # The limit is part of the id: after a grant a new ask is a new approval.
    call_id = f"budget:{key}:{st.token_limit if daily else st.usd_limit}"
    prior = await db.scalar(
        select(Approval)
        .where(Approval.task_id == task.id, Approval.tool_call_id == call_id)
        .order_by(Approval.created_at.desc())
    )
    if prior is not None and prior.status == "pending":
        return _waiting(prior)
    if prior is not None and prior.status in ("denied", "expired", "cancelled"):
        why = "no one approved more" if prior.status == "expired" else "more budget was denied"
        return StepResult("failed", f"Stopped: {agent.name} is over budget and {why}.")
    return _waiting(
        await _create_approval(
            db,
            task,
            agent,
            "budget",
            "budget",
            call_id,
            st.dict(),
            st.reason(agent.name),
            "medium",
            "budget.limit",
        )
    )


async def _block_for(db: AsyncSession, task: Task, agent: Agent, a: Approval) -> str:
    """Mark the task blocked on approval `a`: what it waits for, who decides, what to do."""
    reason, tool = a.reason or "", a.tool_name
    if a.kind == "question":
        what, note = f"Question: {reason}", f"asked: {reason}"
        action = "Answer the question"
    elif a.kind == "budget":
        what, note = "Over budget: approve more to continue", "hit its budget and asked for more"
        action = "Approve more budget or stop it"
    else:
        label = TOOLS[tool].label if tool in TOOLS else tool
        what, note, action = (
            f"Wants to use {label}",
            f"wants to use {label}",
            f"Approve or deny: {label}",
        )
    # P21: a named owner for the decision: the person who gave the task, else the agent's
    # owner; None = whoever may decide approvals for this agent.
    owner = task.created_by if (task.created_by or "").startswith("user:") else None
    if owner is None and agent.owner_user_id:
        owner = f"user:{agent.owner_user_id}"
    await set_task_status(
        db,
        task,
        "blocked",
        actor=f"agent:{agent.id}",
        note=note,
        blocked_reason=what[:300],
        blocked_owner=owner,
        blocked_action=action[:300],
    )
    return what


async def _create_approval(
    db: AsyncSession,
    task: Task,
    agent: Agent,
    kind: str,
    tool: str,
    call_id: str,
    args: dict[str, Any],
    reason: str,
    risk: str,
    rule: str,
) -> Approval:
    a = Approval(
        workspace_id=task.workspace_id,
        task_id=task.id,
        agent_id=agent.id,
        kind=kind,
        tool_name=tool,
        tool_call_id=call_id,
        args=args,
        reason=reason,
        risk=risk,
        rule=rule,
        created_at=_now(),
        expires_at=_now() + APPROVAL_TTL,
    )
    db.add(a)
    await db.flush()
    what = await _block_for(db, task, agent, a)
    await events.publish(
        task.workspace_id,
        "approval.requested",
        {
            "approval_id": a.id,
            "task_id": task.id,
            "agent_id": agent.id,
            "agent_name": agent.name,
            "kind": kind,
            "tool": tool,
            "summary": what,
        },
    )
    await agent_status(agent, "waiting_approval", task)
    # Phone push and Telegram: queued in the delivery ledger, sent by the worker.
    from ..channels import deliver  # late: channels -> agents.decisions -> dispatch

    try:
        await deliver.start(await deliver.approval_requested(db, a))
    except Exception:  # noqa: BLE001 - notifications must never break the task
        log.warning("could not queue notifications for %s", a.id, exc_info=True)
    return a


# ---------------------------------------------------------------- task steps


async def _load(db: AsyncSession, task_id: str) -> tuple[Task, Agent, Workspace]:
    task = await db.get(Task, task_id)
    if task is None:
        raise LookupError(f"task {task_id} not found")
    agent = await db.get(Agent, task.assignee_agent_id) if task.assignee_agent_id else None
    if agent is None:
        raise LookupError(f"task {task_id} has no agent")
    ws = await db.get(Workspace, task.workspace_id)
    assert ws is not None
    return task, agent, ws


async def _attached_files_note(db: AsyncSession, task: Task, tz: str) -> str:
    """Files people gave this task (P10), already read and summarised: listed so the agent
    knows they exist and reads only what it needs."""
    from ..documents import service as doc_service
    from ..models import DocFile

    files = (
        await db.scalars(
            select(DocFile).where(DocFile.task_id == task.id).order_by(DocFile.created_at)
        )
    ).all()
    if not files:
        return ""
    today = doc_service.today_in(tz)
    lines = "\n".join(doc_service.file_line(f, today) for f in files[:20])
    return f"\n\nFiles attached to this task (read them with read_file):\n{lines}"


REFRESH_NOTE = "(Memory for this run, not from the person.)"


async def _refresh_memory(
    db: AsyncSession, task: Task, agent: Agent, ws: Workspace, history: list[AgentMessage]
) -> bool:
    """P92: a new run of a task with a conversation already (sent back with feedback,
    retried, resumed) looks in memory again, so what was learned since the first run (the
    lesson from this very send-back included) reaches the agent. It rides on the person's
    newest message, or as a note of its own. Once per run. True when the history changed."""
    if not history:
        return False
    users = [m for m in history if m.role == "user"]
    if not users or any((m.meta or {}).get("recall_run") == task.run_count for m in users):
        return False
    last = history[-1]
    said = (last.content or "") if last.role == "user" else ""
    query = f"{task.title}\n{said[:1500] or (task.brief or '')[:1500]}"
    block, n_facts, n_pages = await recall_block(db, agent, query, ws.timezone)
    taught, n_lessons = await brain_lessons.block_for_task(db, agent, task)
    block = "\n\n".join(b for b in (block, taught) if b)
    mark = {"recall_run": task.run_count}
    if last.role == "user" and not (last.meta or {}).get("recall_run"):
        if block:
            last.content = f"{last.content}\n\n{block}"
        last.meta = {**(last.meta or {}), **mark}
    elif block and not (last.role == "assistant" and last.tool_calls):
        _add(db, agent, "user", task_id=task.id, content=f"{REFRESH_NOTE}\n\n{block}", meta=mark)
    else:  # nothing to add, or calls wait for their results: just note the run looked
        users[-1].meta = {**(users[-1].meta or {}), **mark}
    await db.commit()
    if block:
        await task_event(
            db,
            task,
            "memory",
            f"agent:{agent.id}",
            f"looked in memory again for run {task.run_count}: "
            f"{_count(n_facts, 'fact')}, {_count(n_pages, 'page')} and "
            f"{_count(n_lessons, 'lesson')}",
            {"facts": n_facts, "pages": n_pages, "lessons": n_lessons, "run": task.run_count},
        )
    return bool(block)


async def _language_line(db: AsyncSession, task: Task) -> str:
    """P22: a task a person created is reported in their language. One line on the first
    message only (never the system prompt, so the cached prefix stays the same)."""
    # P97: work an agent handed on for a person (a delegated part) is still for that person.
    owner, up = task.created_by or "", task
    for _ in range(4):
        if owner.startswith("user:") or up.parent_task_id is None:
            break
        up = await db.get(Task, up.parent_task_id)
        if up is None:
            break
        owner = up.created_by or ""
    if not owner.startswith("user:"):
        return ""
    who = owner.removeprefix("user:")
    lang = await prefs.language(db, who)
    line = lang_notes.task_line(lang)
    # P37: the final answer to the person in their style (reports stay standard Malay), when
    # the brief is in Malay.
    text = f"{task.title}\n{task.brief}"
    if note := lang_notes.answer_note(await prefs.voice(db, who, text), text):
        line += "\n\n" + note
    return line


# P38: when a task's group cannot answer at all (a provider outage, every key rate-limited or
# out of credit), the task carries on with the office's other chat groups before it fails.
# The local backup model is never a failover for agent work (too small).
FAILOVER_GROUPS = ("smart", "fast", "bulk")  # dearest first


def failover_order(group: str, agent: Agent | None) -> list[str]:
    """P51: cheaper groups first; a dearer one only when the agent has a budget that caps it
    (else the task stops and a person retries it with another AI by hand: P38 rescue)."""
    rank = {g: i for i, g in enumerate(FAILOVER_GROUPS)}
    here = rank.get(group, len(FAILOVER_GROUPS))
    cheaper = [g for g in FAILOVER_GROUPS if rank[g] > here]
    capped = agent is not None and bool(agent.budget_daily_tokens or agent.budget_monthly_usd)
    dearer = [g for g in reversed(FAILOVER_GROUPS) if rank[g] < here] if capped else []
    return cheaper + dearer


async def _task_chat(
    db: AsyncSession,
    ws: Workspace,
    t: Task,
    group: str,
    messages: list[dict[str, Any]],
    **kw: Any,
) -> gateway.GatewayReply:
    """gateway.chat on `group`, then on the other chat groups (P38). `kw` as gateway.chat."""
    try:
        return await gateway.chat(db, ws.id, group, messages, **kw)
    except gateway.GatewayUnavailable as first:
        agent = await db.get(Agent, t.assignee_agent_id) if t.assignee_agent_id else None
        for other in failover_order(group, agent):
            try:
                reply = await gateway.chat(db, ws.id, other, messages, **kw)
            except gateway.GatewayUnavailable:
                continue
            await task_event(
                db,
                t,
                "failover",
                "system",
                f"the {group} models could not answer; carried on with the {other} group",
                {"from": group, "to": other, "why": str(first)[:300]},
            )
            return reply
        raise


async def run_task_step(task_id: str) -> StepResult:
    """One step of a task, its model calls logged against the person it is for (P36)."""
    async with SessionLocal() as db:
        task = await db.get(Task, task_id)
        person = await allowance.person_of_task(db, task) if task is not None else None
    with acting.person(person):
        return await _run_task_step(task_id)


def browser_focus(schemas: list[dict[str, Any]], history: list[Any]) -> list[dict[str, Any]]:
    from .browser_tools import focus  # late: browser_tools imports this module

    return focus(schemas, history)


async def _run_task_step(task_id: str) -> StepResult:
    async with SessionLocal() as db:
        task, agent, ws = await _load(db, task_id)
        if task.status in ("done", "cancelled", "failed"):
            return StepResult("done", task.result)
        ctx = ToolContext(db=db, agent=agent, workspace=ws, task=task)
        history = await _history(db, task_id=task.id)
        if not history:
            # P94: ePerolehan work that reached the agent another way (a routine's run, a
            # schedule) gets the browser tools now, or stops with the plain reason.
            from . import browser_grant

            refused = await browser_grant.for_task(db, task, agent)
            if refused is not None:
                return StepResult("failed", browser_grant.as_text(refused))
            from . import skill_grant  # P96: and the office skill it needs, by itself

            await skill_grant.for_task(db, task, agent)
            content = f"Task: {task.title}\n\n{task.brief}".strip()
            content += await objectives.why_line(db, task)  # P21: why this work matters
            content += await _language_line(db, task)  # P22: report in the asker's language
            content += await _attached_files_note(db, task, ws.timezone)
            content += await skills_store.hint_for(db, agent, f"{task.title}\n{task.brief}")
            from . import site_playbook  # P97: where to click on the task's sites

            content += await site_playbook.block_for_task(db, agent, task)  # P97
            if task.output_schema:
                content += "\n\n" + delegation.schema_note(task.output_schema)
            block, n_facts, n_pages = await recall_block(
                db, agent, f"{task.title}\n{task.brief}", ws.timezone
            )
            # P92: the lessons people taught on this kind of work, every time (not only the
            # ones that happen to match the words of this brief).
            taught, n_lessons = await brain_lessons.block_for_task(db, agent, task)
            block = "\n\n".join(b for b in (block, taught) if b)
            _add(
                db,
                agent,
                "user",
                task_id=task.id,
                content=f"{content}\n\n{block}" if block else content,
                meta={"recall_run": task.run_count},
            )
            await db.commit()
            if block:
                await task_event(
                    db,
                    task,
                    "memory",
                    f"agent:{agent.id}",
                    f"recalled {_count(n_facts, 'fact')} and {_count(n_pages, 'page')}"
                    + (f" and {_count(n_lessons, 'lesson')}" if n_lessons else ""),
                    {"facts": n_facts, "pages": n_pages, "lessons": n_lessons},
                )
            history = await _history(db, task_id=task.id)
        elif await _refresh_memory(db, task, agent, ws, history):
            history = await _history(db, task_id=task.id)

        await agent_status(agent, "working", task)
        pending = await _resolve_calls(db, ctx, task, history)
        if pending:
            return pending
        # P36: a job the office learned is done its learned way, without the paid model; any
        # trouble hands it to the agent below with everything done so far.
        gate = await _budget_gate(db, task, agent, ws)
        if gate:
            return gate
        routine = await routines.step(db, ctx, task, agent, ws, await _history(db, task_id=task.id))
        if routine is not None:
            return routine

        task_call_limit = max_task_model_calls(ws.settings)
        for _ in range(MAX_CALLS_PER_STEP):
            if task.steps_used >= task_call_limit:
                return StepResult(
                    "failed", f"Stopped after {task_call_limit} model calls without finishing."
                )
            gate = await _budget_gate(db, task, agent, ws)
            if gate:
                return gate
            history = await _history(db, task_id=task.id)
            if task.memory_snapshot is None:
                task.memory_snapshot = await core_memory.snapshot(db, agent)
            prompt = await system_prompt(db, agent, "task", task.memory_snapshot)
            messages = [{"role": "system", "content": prompt}]
            # P12: long runs send a checkpoint + recent turns, not the whole history.
            group = task.model_group or agent.model_group  # P38: a person may pick another AI
            window = await context.plan(
                db,
                task,
                history,
                workspace_id=ws.id,
                group=group,
                pinned_first=True,
                window=await context.group_window(db, ws.id, group),
                agent_id=agent.id,
                task_id=task.id,
            )
            messages += context.render(history, window, to_openai, pinned_first=True)
            await agent_thinking(agent, True)
            try:
                reply = await _task_chat(
                    db,
                    ws,
                    task,
                    group,
                    messages,
                    task="agent.task",
                    tools=browser_focus(  # P97: short non-browser tools mid-browsing
                        offered_tools(
                            agent,
                            task,
                            mcp=await _has_mcp(db, ws.id),
                            pc=await pc_ready(db, agent) and await owner_asks(db, agent, task),
                            mail=await mail_ready(db, agent) and await owner_asks(db, agent, task),
                            teams=await teams_ready(db, agent)
                            and await owner_asks(db, agent, task),
                        ),
                        history,
                    ),
                    max_tokens=TASK_REPLY_TOKENS,
                    agent_id=agent.id,
                    task_id=task.id,
                    branch_id=task.branch_id or agent.branch_id,
                )
            except gateway.GatewayUnavailable as e:
                if e.retry_in and await _ai_rests(db, task) < AI_RESTS:
                    # P96: every model is only resting (a provider's rate limit, which 50
                    # people at once can hit): the task rests and tries again, not fails.
                    secs = max(60, min(int(e.retry_in), 600))
                    note = f"Paused: the AI service is busy. Trying again in {secs // 60} min."
                    await task_event(db, task, "rest", "system", note, {"why": AI_BUSY})
                    return StepResult("rest", note, timeout_seconds=secs)
                why = "; ".join(
                    f"{a['member']}: {a.get('failed') or a.get('skipped')}" for a in e.attempts
                )
                return StepResult("failed", f"{e}{' (' + why + ')' if why else ''}")
            finally:
                await agent_thinking(agent, False)
            task.steps_used += 1
            await activity(
                agent,
                task,
                "think",
                text=_brief(reply.content or "", 600),
                tools=[
                    {
                        "tool": str((c.get("function") or {}).get("name", "")),
                        "args": _brief((c.get("function") or {}).get("arguments", ""), 160),
                    }
                    for c in reply.tool_calls or []
                ],
                model=reply.model,
                provider=reply.provider_name,
                tokens=reply.usage.prompt + reply.usage.completion,
                cached=reply.usage.cached,
                cost_usd=reply.cost_usd,
            )
            if reply.tool_calls:
                _add(
                    db,
                    agent,
                    "assistant",
                    task_id=task.id,
                    content=reply.content or None,
                    tool_calls=reply.tool_calls,
                    meta={
                        "provider": reply.provider_name,
                        "model": reply.model,
                        **(
                            {"reasoning_content": reply.reasoning_content[:20_000]}
                            if reply.reasoning_content
                            else {}
                        ),
                    },
                )
                await db.commit()
                history = await _history(db, task_id=task.id)
                pending = await _resolve_calls(db, ctx, task, history)
                if pending:
                    return pending
                continue
            _add(
                db,
                agent,
                "assistant",
                task_id=task.id,
                content=reply.content,
                meta={"provider": reply.provider_name, "model": reply.model},
            )
            await db.commit()
            answer = reply.content
            if reply.truncated:
                # P29: a reply cut off at the token limit is not a final answer. Ask once for
                # it again, shorter; a second cut-off answer is handed in flagged.
                cut = await db.scalar(
                    select(TaskEvent.id).where(
                        TaskEvent.task_id == task.id, TaskEvent.kind == "truncated"
                    )
                )
                if not cut:
                    _add(db, agent, "user", task_id=task.id, content=CUT_NUDGE)
                    await task_event(
                        db,
                        task,
                        "truncated",
                        "system",
                        "the answer was cut off at the length limit; asked for it again",
                    )
                    continue
                if not task.output_schema:
                    answer = f"{answer}\n\n{CUT_NOTE}"
            if task.output_schema:
                value, why = delegation.check_output(reply.content, task.output_schema)
                if why is not None:
                    if task.correction_used:
                        return StepResult(
                            "failed", f"The answer did not match the required format: {why}."
                        )
                    task.correction_used = True
                    _add(
                        db,
                        agent,
                        "user",
                        task_id=task.id,
                        content=delegation.correction_prompt(why, task.output_schema),
                    )
                    await db.commit()
                    await task_event(
                        db, task, "correction", "system", f"asked for a corrected answer: {why}"
                    )
                    continue
                answer = json.dumps(value, ensure_ascii=False)
            elif (asks := ends_with_question(answer)) or promises_more_work(answer):
                # Once per kind and task: an agent that ends on a question meant to ask
                # (top-level tasks only: helpers and colleagues answer their caller), and one
                # that promises work meant to do it.
                kind = "nudge" if asks else "nudge_work"
                nudged = (asks and task.depth > 0) or await db.scalar(
                    select(TaskEvent.id).where(TaskEvent.task_id == task.id, TaskEvent.kind == kind)
                )
                if not nudged:
                    _add(
                        db,
                        agent,
                        "user",
                        task_id=task.id,
                        content=ASK_NUDGE if asks else WORK_NUDGE,
                    )
                    await db.commit()
                    await task_event(
                        db,
                        task,
                        kind,
                        "system",
                        "reminded it to ask with ask_human instead of ending on a question"
                        if asks
                        else "reminded it to do the work it said it would, before answering",
                    )
                    continue
            await activity(agent, task, "answer", text=_brief(answer or "", 600))
            return StepResult("done", answer)
        await db.commit()
        return StepResult("continue")


AI_BUSY = "ai_busy"
AI_RESTS = 5  # P96: rests for a busy AI service per task before it fails as before


async def _ai_rests(db: AsyncSession, task: Task) -> int:
    return int(
        await db.scalar(
            select(func.count())
            .select_from(TaskEvent)
            .where(
                TaskEvent.task_id == task.id,
                TaskEvent.kind == "rest",
                TaskEvent.data["why"].astext == AI_BUSY,
            )
        )
        or 0
    )


async def start_run(task_id: str) -> None:
    async with SessionLocal() as db:
        task, agent, _ = await _load(db, task_id)
        await set_task_status(
            db,
            task,
            "running",
            actor=f"agent:{agent.id}",
            note="started work",
            started_at=_now(),
            # Frozen for the whole run: edits the agent makes now apply from the next run.
            memory_snapshot=await core_memory.snapshot(db, agent),
            error=None,
            blocked_reason=None,
        )
        await agent_status(agent, "working", task)


# P29: the model calls a self-check or goal fix gets back, on top of what is left (never a
# reset of the task's call limit, so a looping task still stops).
FIX_CALLS = 10
SETTLED = ("done", "failed", "cancelled")
CONTINUE = {"continue": True}


async def _fix_pending(db: AsyncSession, task: Task) -> bool:
    """finish() already asked for a fix and the agent has not answered since: a retried
    finish must not judge (or count) the same answer twice."""
    last = await db.scalar(
        select(AgentMessage)
        .where(AgentMessage.task_id == task.id)
        .order_by(AgentMessage.id.desc())
        .limit(1)
    )
    return last is not None and last.role == "user" and bool((last.meta or {}).get("fix"))


async def _keep_working(
    db: AsyncSession,
    task: Task,
    agent: Agent,
    nudge: str,
    kind: str,
    note: str,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send the work back to the agent inside the same run (P29): the nudge, the extra calls
    and the event land in one commit, and the workflow loops back into its steps."""
    _add(db, agent, "user", task_id=task.id, content=nudge, meta={"fix": kind})
    task.steps_used = max(0, task.steps_used - FIX_CALLS)
    await task_event(db, task, kind, "system", note[:300], data)
    await agent_status(agent, "working", task)
    return CONTINUE


async def finish(task_id: str, state: str, message: str | None) -> dict[str, Any] | None:
    """Settle a run. Returns CONTINUE when the self-check or the goal judge sends the work
    back: the task stays running and the same workflow continues (P29). Safe to retry.
    P36: the self-check and the goal judge are part of the person's work."""
    async with SessionLocal() as db:
        task = await db.get(Task, task_id)
        person = await allowance.person_of_task(db, task) if task is not None else None
    with acting.person(person):
        return await _finish(task_id, state, message)


async def _to_chat(
    db: AsyncSession, task: Task, agent: Agent, ok: bool, message: str | None
) -> None:
    """My Agentic: a background job started from a WhatsApp chat reports back there."""
    try:
        from ..channels import wa_bot

        await wa_bot.deliver_task_result(db, task, agent, ok, message or "")
    except Exception:  # noqa: BLE001 - the task is settled either way
        log.warning("could not post task %s back to its chat", task.id, exc_info=True)


async def _finish(task_id: str, state: str, message: str | None) -> dict[str, Any] | None:
    from ..teams import blockers, review  # late: they import this module
    from . import browser_tools  # late: it imports this module

    async with SessionLocal() as db:
        try:
            task, agent, ws = await _load(db, task_id)
        except LookupError:
            log.warning("finish: task %s is gone", task_id)
            return None
        # P29: a retried finish after the task was settled does nothing twice.
        if task.status in SETTLED or (state == "done" and task.status == "review"):
            return None
        if state == "done" and await _fix_pending(db, task):
            return CONTINUE
        unchecked = False
        reviewing = task.source == "review"  # P21: a reviewer agent's verdict on others' work
        # P19: a reviewer reads real work once before it is handed in; one chance to fix.
        if state == "done" and not reviewing and verify.enabled(ws) and await verify.due(db, task):
            rv = await verify.review(db, task, agent, message)
            note = (
                "self-check could not run"
                if not rv.checked
                else "self-check passed"
                if rv.ok
                else f"self-check found {len(rv.issues)} problem(s); fixing before handing in"
            )
            data = {"ok": rv.ok, "checked": rv.checked, "issues": rv.issues}
            if not rv.ok:
                return await _keep_working(
                    db, task, agent, verify.nudge(rv.issues), "selfcheck", note, data
                )
            await task_event(db, task, "selfcheck", "system", note, data)
        if state == "done" and task.goal and task.goal_tries < goals.MAX_GOAL_TRIES:
            verdict = await goals.judge(db, task, agent, message)
            if not verdict.met:
                task.goal_tries += 1  # committed with the nudge: counted once per judgement
                return await _keep_working(
                    db,
                    task,
                    agent,
                    goals.nudge(verdict.missing),
                    "goal",
                    f"goal not met ({task.goal_tries}/{goals.MAX_GOAL_TRIES}): {verdict.missing}",
                )
            if not verdict.checked:
                # P17: never pass a goal nobody checked; a person looks instead.
                unchecked = True
                await task_event(
                    db, task, "goal", "system", "no model could check the goal; sent for review"
                )
        await browser_tools.close_for_task(task_id)  # its browser goes when the task ends
        if state == "done" and not reviewing and not unchecked:
            # P21 review stages: a reviewer agent checks it before a person or done.
            try:
                taken = await review.start(db, task, agent, message)
            except Exception:  # noqa: BLE001 - review trouble must not lose the work
                log.warning("review stages failed for %s", task.id, exc_info=True)
                taken = False
            if taken:
                await agent_status(agent, "idle", task)
                return
        if state == "done":
            status = "review" if (task.requires_review and not reviewing) or unchecked else "done"
            if status == "done":
                await skills_store.settle(db, task.id, "accepted")
            await set_task_status(
                db,
                task,
                status,
                actor=f"agent:{agent.id}",
                note="finished and sent it for review" if status == "review" else "finished",
                result=message,
                finished_at=_now(),
                blocked_reason=None,
            )
            if not reviewing:
                await _tell_person_done(db, task, agent, status)
                await _to_chat(db, task, agent, True, message)
        elif state == "cancelled":
            for a in (
                await db.scalars(
                    select(Approval).where(
                        Approval.task_id == task.id, Approval.status == "pending"
                    )
                )
            ).all():
                a.status = "cancelled"
            for m in (
                await db.scalars(
                    select(Meeting).where(Meeting.task_id == task.id, Meeting.status == "running")
                )
            ).all():
                await meetings.cancel(db, m)
            await set_task_status(
                db,
                task,
                "cancelled",
                note="cancelled the task",
                finished_at=_now(),
                blocked_reason=None,
            )
        else:
            await skills_store.settle(db, task.id, "failed")
            await set_task_status(
                db,
                task,
                "failed",
                actor=f"agent:{agent.id}",
                note=f"failed: {message}" if message else "failed",
                error=message,
                finished_at=_now(),
                blocked_reason=None,
            )
            await _tell_owner_it_failed(db, task, agent, message)
            await _to_chat(db, task, agent, False, message)
        await agent_status(agent, "error" if state not in ("done", "cancelled") else "idle", task)
        # P21: act on a reviewer's verdict, and move on the work that waits for this task.
        try:
            if reviewing:
                await review.finished(db, task, state, message)
            await blockers.on_finished(db, task)
        except Exception:  # noqa: BLE001 - the task itself is finished either way
            log.warning("follow-ups after %s failed", task.id, exc_info=True)


async def _tell_person_done(db: AsyncSession, task: Task, agent: Agent, status: str) -> None:
    """P114: the person whose request a top-level agent task is hears it is finished (or waits
    for their check), on the channels they keep on for "done"."""
    if task.depth > 0:
        return
    from ..channels import deliver  # late: channels import this module
    from ..i18n import Msg

    try:
        person = await allowance.person_of_task(db, task)
        if not person:
            return
        if status == "review":
            title = Msg("Ready for your check: {title}", title=task.title[:100])
            body = Msg(
                "{agent} finished it. Open it to accept it or send it back.", agent=agent.name
            )
        else:
            title = Msg("Task done: {title}", title=task.title[:100])
            body = Msg("{agent} finished it. Open it to see the result.", agent=agent.name)
        await deliver.start(
            await deliver.notify_user(
                db,
                task.workspace_id,
                person,
                title,
                body,
                f"/tasks?task={task.id}",
                dedupe=f"done:{task.id}:{task.run_count}",
                event="done",
            )
        )
    except Exception:  # noqa: BLE001 - a notice must never change how the task ended
        log.warning("could not tell the person that %s finished", task.id, exc_info=True)


async def _tell_owner_it_failed(
    db: AsyncSession, task: Task, agent: Agent, message: str | None
) -> None:
    """P38: the person who gave a top-level task hears that it failed, on every channel they
    set up, with what they can do (retry, another AI, another agent, finish it themselves)."""
    if task.depth > 0 or not (task.created_by or "").startswith("user:"):
        return
    from ..channels import deliver  # late: channels import this module
    from ..i18n import Msg

    try:
        await deliver.start(
            await deliver.notify_user(
                db,
                task.workspace_id,
                task.created_by.removeprefix("user:"),
                Msg("Task failed: {title}", title=task.title[:100]),
                Msg(
                    "{agent} could not finish it: {why}. Open it to retry, try another AI or "
                    "agent, or finish it yourself.",
                    agent=agent.name,
                    why=(message or "no reason given")[:200],
                ),
                f"/tasks?task={task.id}",
                dedupe=f"failed:{task.id}:{task.run_count}",
                event="my_ai",
            )
        )
    except Exception:  # noqa: BLE001 - a notice must never change how the task ended
        log.warning("could not tell the owner that %s failed", task.id, exc_info=True)


async def apply_approval(approval_id: str) -> None:
    """Turn a decided approval into the tool result the model will read next."""
    async with SessionLocal() as db:
        a = await db.get(Approval, approval_id)
        if a is None:
            return
        await _apply_decision(db, a)


async def _apply_decision(db: AsyncSession, a: Approval) -> None:
    """apply_approval's work in a given session; also used when a new run finds a decision
    its old run never applied (P29)."""
    task, agent, ws = await _load(db, a.task_id)
    answered = (
        await db.scalar(
            select(AgentMessage.id).where(
                AgentMessage.task_id == task.id,
                AgentMessage.role == "tool",
                AgentMessage.tool_call_id == a.tool_call_id,
            )
        )
    ) is not None
    if answered or a.status in ("pending", "cancelled"):
        return
    if a.kind == "budget":
        # No tool message: the next step re-checks the budget (and fails if denied).
        if a.status == "approved" and (a.tool_call_id or "").startswith("allowance:"):
            person = str((a.args or {}).get("user_id") or "")
            # P114: a manager already gave an amount from AI use and limits ("given" = it).
            given = (a.args or {}).get("given")
            if isinstance(given, dict):
                extra = int(given.get("tokens") or 0)
                span = "this week" if given.get("span") == "week" else "today"
                text = f"gave {extra:,} more AI tokens a day for {span}"
            else:
                extra = await allowance.grant(db, ws, person) if person else 0
                text = f"gave {extra:,} more AI tokens for today"
            await task_event(
                db,
                task,
                "budget",
                a.decided_by or "system",
                text,
                {"user_id": person, "extra": extra},
            )
        elif a.status == "approved" and (a.tool_call_id or "").startswith("office:"):
            extra = await allowance.grant_office(db, ws)
            await task_event(
                db,
                task,
                "budget",
                a.decided_by or "system",
                f"gave the office {extra:,} more AI tokens for today",
                {"office": True, "extra": extra},
            )
        elif a.status == "approved":
            await budget.grant(
                db, agent, await budget.state(db, agent, ws.timezone), a.decided_by or "system"
            )
            await task_event(db, task, "budget", a.decided_by or "system", "approved more budget")
        await set_task_status(
            db,
            task,
            "running",
            actor=f"agent:{agent.id}",
            note="resumed after the budget decision",
            blocked_reason=None,
        )
        await agent_status(agent, "working", task)
        return
    who = "a person"
    if a.decided_by and a.decided_by.startswith("user:"):
        user = await db.get(User, a.decided_by.removeprefix("user:"))
        who = user.name if user else who
    if a.status == "approved":
        # "Always" never un-gates a high-risk tool from an approval card; a manager can
        # still choose that deliberately in the agent's permissions.
        tool = TOOLS.get(a.tool_name)
        if a.scope == "always" and tool is not None and tool.risk != "high":
            agent.tools = {**(agent.tools or {}), a.tool_name: "allow"}
        if a.tool_name in TEAM_TOOLS:
            # P29: an approved team call runs in the next step (the workflow runs its
            # children), so no tool result here.
            await set_task_status(
                db,
                task,
                "running",
                actor=f"agent:{agent.id}",
                note="resumed after the decision",
                blocked_reason=None,
            )
            await agent_status(agent, "working", task)
            return
        call = a.tool_call_id or ""
        ctx = ToolContext(db=db, agent=agent, workspace=ws, task=task, call_id=call or None)
        result = await run_tool_once(ctx, a.tool_name, a.args, call)
        await activity(agent, task, "tool_result", tool=a.tool_name, preview=_brief(result, 400))
        await task_event(
            db,
            task,
            "tool",
            f"agent:{agent.id}",
            f"used {TOOLS[a.tool_name].label} (approved)",
            {"tool": a.tool_name, "args": a.args, "result_preview": result[:300]},
        )
    elif a.status == "denied":
        result = (
            f"{who} denied this request."
            + (f" Reason: {a.answer}" if a.answer else "")
            + " Continue without it, or finish and explain what is missing."
        )
        if (a.answer or "").strip():
            await _learn_denial(db, agent, task, a, who)
    elif a.status == "answered":
        result = f"Answer from {who}: {a.answer}"
        # P92: an answer that corrects the agent or gives a rule is a lesson, kept now.
        args = a.args or {}
        options = args.get("options") if isinstance(args.get("options"), list) else []
        if a.decided_by and brain_lessons.worth_a_lesson(a.answer or "", "", options):
            noted = await brain_lessons.capture(
                db,
                agent,
                a.answer or "",
                via="ask_human",
                taught_by=a.decided_by,
                task=task,
                context=f"The agent asked: {str(args.get('question') or a.reason or '')[:600]}",
                guess=False,
            )
            if noted is not None:
                await _lesson_event(db, task, a.decided_by, noted)
    else:  # expired
        result = (
            "No one answered within 24 hours. Continue without it, or finish and "
            "explain what is missing."
        )
    await _add_tool_result(
        db,
        agent,
        task_id=task.id,
        call_id=a.tool_call_id or "",
        name=a.tool_name,
        content=result,
        query=task_query(task),
        args=a.args,
    )
    await set_task_status(
        db,
        task,
        "running",
        actor=f"agent:{agent.id}",
        note="resumed after the decision",
        blocked_reason=None,
    )
    await agent_status(agent, "working", task)


async def _lesson_event(db: AsyncSession, task: Task, actor: str, noted: Any) -> None:
    """P92: "Noted for next time: ..." on the task's timeline (the page offers Undo)."""
    await task_event(db, task, "lesson", actor, noted.fact.text, noted.event())


async def _learn_denial(db: AsyncSession, agent: Agent, task: Task, a: Approval, who: str) -> None:
    """A denial with a reason is a lesson (P92: one structured lesson, kept now); when no
    model can write one or it holds nothing for next time, a private fact as before (P17)."""
    from ..brain import facts as brain_facts  # late: the brain imports agent modules
    from ..brain.scope import for_agent

    tool = TOOLS.get(a.tool_name)
    label = tool.label if tool else a.tool_name
    if a.decided_by:
        noted = await brain_lessons.capture(
            db,
            agent,
            a.answer or "",
            via="denial",
            taught_by=a.decided_by,
            task=task,
            context=f'The agent asked to use "{label}" with {_brief(a.args, 400)}; it was '
            "turned down.",
            guess=False,
        )
        if noted is not None:
            await _lesson_event(db, task, a.decided_by, noted)
            return
    text = brain_facts.clean(
        f'{who} denied "{label}" on the task "{task.title[:80]}": {(a.answer or "").strip()}'
    )
    if not text:
        return
    try:
        await brain_facts.add(
            db,
            await for_agent(db, agent),
            text,
            branch_id=None,
            agent_id=agent.id,
            source_kind="person",
            source_id=task.id,
            source_label=f"approval decision by {who}",
            created_by=a.decided_by or "system",
        )
    except Exception:  # noqa: BLE001 - memory is best effort; the decision itself stands
        log.warning("could not remember the denial of %s", a.id, exc_info=True)


async def expire_approval(approval_id: str) -> None:
    async with SessionLocal() as db:
        # P29: locked like decisions.decide, so a last-second decision and the expiry
        # cannot both win.
        a = await db.scalar(select(Approval).where(Approval.id == approval_id).with_for_update())
        if a is not None and a.status == "pending":
            a.status = "expired"
            a.decided_at = _now()
            await db.commit()
            await events.publish(
                a.workspace_id,
                "approval.resolved",
                {
                    "approval_id": a.id,
                    "status": "expired",
                    "task_id": a.task_id,
                    "agent_id": a.agent_id,
                },
            )


# ---------------------------------------------------------------- chat


def over_budget_reply(st: budget.BudgetState) -> str:
    when = "today" if st.token_limit and st.token_ratio >= 1 else "this month"
    return (
        f"I have used my budget for {when}, so I am paused. An admin can raise my budget on "
        "my profile, or approve more when I ask inside a task."
    )


@dataclass
class ChatReply:
    content: str
    provider_name: str
    model: str
    tools_used: list[str]
    message_id: int | None = None


BACKUP_NOTE = "(Backup mode: the main AI is unavailable, so a small local model answered.)"

# My Agentic: a WhatsApp conversation (channels/wa_bot.py names its session this way) gets the
# files the agent makes, or names by id, attached to the chat right after its answer
# (wa_bot._send_files). The agent must know, or it says it cannot send files and makes them again.
WHATSAPP_TITLE = "WhatsApp chat "
WHATSAPP_FILES_NOTE = (
    "[Channel: WhatsApp. Any file you create in this turn, or name by its id (fl_...), is sent "
    "into this chat automatically as a WhatsApp document right after your reply. So say the "
    "file is attached here (name it); never say you cannot attach or send files in this chat, "
    "and do not create a file again just to send it: naming its id is enough. Write for "
    "WhatsApp: short paragraphs, *single asterisks* for bold, simple lists, no tables.]"
)


# My Agentic: a social-media post link goes to Grey Pulse (agents/pulse_tools.py); a plain
# fetch of those platforms returns a login wall or the first line only.
SOCIAL_NOTE = (
    "[This message has a social-media post link. To analyse or summarise it, or say what "
    "people say about it, call social_media_report with the link (Grey Pulse reads the post "
    "and its comments and sends a PDF here), then tell the person the estimated time. Do not "
    "use web_fetch or the browser for it.]"
)
# ...and a request for public opinion / sentiment on a topic goes to its topic report.
TOPIC_ASK = re.compile(
    r"\b(sentiment|sentimen|public opinion|pandangan (awam|umum|netizen)|what (are )?people "
    r"(say|saying|think)|apa (orang|netizen|rakyat) (cakap|kata|fikir)|laporan (topik|sentimen|"
    r"media sosial)|topic report|social[- ]media report|grey pulse|pulse report)\b",
    re.I,
)
TOPIC_NOTE = (
    "[This message asks for public opinion or sentiment on a topic. Unless it is about one post "
    "link, call social_topic_report with the topic (Grey Pulse; it gives an existing report at "
    "once, or tells you how long a new one takes), then tell the person the estimated time or "
    "send the report. Do not answer from general knowledge or a web search instead.]"
)


async def _backup_reply(
    db: AsyncSession, ws: Workspace, agent: Agent, history: list[AgentMessage]
) -> gateway.GatewayReply | None:
    """When every cloud model in the agent's group is down, the small local model answers
    simple chat (no tools, short context: it only has ~4k tokens) and says it is in backup
    mode. Tasks never use it: they wait and retry, since a tiny model must not drive tools."""
    if agent.model_group == "local":
        return None
    recent = [m for m in history if m.role in ("user", "assistant") and m.content][-6:]
    msgs: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": f"You are {agent.name}, {agent.role} at {ws.name}. The office's main AI "
            "is down, so you are answering with a small backup model. Keep answers short and "
            "simple. For anything complex, needing tools, documents or exact figures, say it "
            "will be handled as soon as the main AI is back. Never invent facts.",
        },
        *({"role": m.role, "content": (m.content or "")[:800]} for m in recent),
    ]
    try:
        r = await gateway.chat(
            db,
            ws.id,
            "local",
            msgs,
            task="agent.chat.backup",
            max_tokens=400,
            agent_id=agent.id,
            branch_id=agent.branch_id,
        )
    except gateway.GatewayUnavailable:
        return None
    r.content = f"{BACKUP_NOTE}\n\n{r.content.strip()}"
    r.tool_calls = []
    return r


OUTSIDE_HOLD = (
    "Not done yet: you read outside content (an email, a page or a file) in this "
    "conversation, so this needs the person's own confirmation. Tell them exactly what you "
    "would set up and when, and ask them to reply yes."
)
_YES = re.compile(
    r"^\s*(yes|ya|yah|yeah|yep|ok|okay|confirm(ed)?|go ahead|proceed|sure|do it|betul|setuju|"
    r"boleh)\b[\s.!]*$",
    re.I,
)


async def _outside_seen(db: AsyncSession, session_id: str, before: int) -> bool:
    """A tool in this conversation already read outside text (P29: not just this turn)."""
    return (
        await db.scalar(
            select(AgentMessage.id)
            .where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "tool",
                AgentMessage.id < before,
                AgentMessage.name.in_(policy.OUTSIDE_CONTENT),
            )
            .limit(1)
        )
    ) is not None


async def _confirms(db: AsyncSession, session_id: str, asked_id: int, text: str) -> bool:
    """The person's message is a plain yes, and the agent's previous turn was held for
    exactly that confirmation."""
    if not _YES.match(text or ""):
        return False
    prev = await db.scalar(
        select(AgentMessage.id)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "user",
            AgentMessage.id < asked_id,
        )
        .order_by(AgentMessage.id.desc())
        .limit(1)
    )
    held = await db.scalar(
        select(AgentMessage.id)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "tool",
            AgentMessage.id > (prev or 0),
            AgentMessage.id < asked_id,
            AgentMessage.content == OUTSIDE_HOLD,
        )
        .limit(1)
    )
    return held is not None


RECALLED_SHOWN = 8
SNAPSHOT_IDLE = timedelta(hours=1)
FOLLOW_UP_WORDS = 8


async def _recall_query(db: AsyncSession, session_id: str, asked_id: int, text: str) -> str:
    """What to search memory for this turn. A short follow-up ("what about his price?",
    "ok send it") says too little on its own, so the person's message before it rides
    along: memory then finds the customer or job the conversation is about."""
    if len(text.split()) >= FOLLOW_UP_WORDS:
        return text
    before = await db.scalar(
        select(AgentMessage.content)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "user",
            AgentMessage.id < asked_id,
        )
        .order_by(AgentMessage.id.desc())
        .limit(1)
    )
    return f"{(before or '')[-400:]}\n{text}".strip()


async def _chat_lesson(
    db: AsyncSession, agent: Agent, session: ChatSession, asked: AgentMessage, text: str
) -> Any:
    """P92: the person corrected the agent ("no, ...", "salah, ...", "jangan ...") or asked it
    to remember something: one lesson, kept now. The same signal reflect.chat_trigger uses."""
    from ..skills import reflect  # late: skills reach the runtime

    if not session.user_id:
        return None
    remember = bool(brain_lessons.REMEMBER.search(text) or reflect.REMEMBER.search(text))
    if not remember:
        if len(text.strip()) < 12 or not reflect.CORRECTION.search(text):
            return None
        turns = await db.scalar(
            select(func.count())
            .select_from(AgentMessage)
            .where(AgentMessage.session_id == session.id, AgentMessage.role == "user")
        )
        if int(turns or 0) < 2:
            return None  # a first message is a request, not a correction
    before = await db.scalar(
        select(AgentMessage.content)
        .where(
            AgentMessage.session_id == session.id,
            AgentMessage.role == "assistant",
            AgentMessage.id < asked.id,
            AgentMessage.content.is_not(None),
        )
        .order_by(AgentMessage.id.desc())
        .limit(1)
    )
    return await brain_lessons.capture(
        db,
        agent,
        text,
        via="remember" if remember else "chat",
        taught_by=f"user:{session.user_id}",
        session_id=session.id,
        context=f"The agent had said: {(before or '')[:600]}" if before else "",
    )


async def chat_turn(
    db: AsyncSession, agent: Agent, session: ChatSession, text: str, pick: str | None = None
) -> ChatReply:
    """Direct conversation. Runs in the request (no Temporal): only tools the policy allows
    outright are executed; anything needing approval is declined with a pointer to tasks.
    P36: billed to the person talking, within their daily AI allowance. P97: `pick` is the
    conversation's own reply language (en, ms or a dialect), else the person's setting."""
    with acting.person(session.user_id):
        return await _chat_turn(db, agent, session, text, pick)


async def _chat_turn(
    db: AsyncSession, agent: Agent, session: ChatSession, text: str, pick: str | None = None
) -> ChatReply:
    ws = await db.get(Workspace, agent.workspace_id)
    assert ws is not None
    # Frozen for the conversation, like a task run, so the cached prompt prefix keeps hitting.
    # A WhatsApp or Telegram chat is one conversation forever: after a quiet hour (the cache
    # is cold by then anyway) it picks up what changed in core memory meanwhile.
    last = await db.scalar(
        select(func.max(AgentMessage.created_at)).where(AgentMessage.session_id == session.id)
    )
    stale = last is not None and datetime.now(UTC) - last > SNAPSHOT_IDLE
    if session.memory_snapshot is None or stale:
        session.memory_snapshot = await core_memory.snapshot(db, agent)
    asked = _add(db, agent, "user", session_id=session.id, content=text)
    await db.commit()
    # P51: limits first, so someone over theirs costs no model call (the scope check is one).
    st = await budget.state(db, agent, ws.timezone)
    left = await allowance.check(db, ws, session.user_id)
    if st.over or left is not None:
        if left is not None:  # P114: they and their managers hear of it, once a day
            await allowance.tell_used_up(db, ws, session.user_id, agent, left)
        note = (
            left.note(explicit_lang() or await prefs.language(db, session.user_id))
            if left is not None
            else over_budget_reply(st)
        )
        answer = _add(
            db, agent, "assistant", session_id=session.id, content=note, meta={"budget": True}
        )
        await db.commit()
        return ChatReply(note, "", "", [], answer.id)
    # P36: staff use their AI for their work; anything else is refused before any work.
    verdict = await scope_guard.check(db, ws, session.user_id, text, "chat")
    if not verdict.ok:
        note = scope_guard.refusal(
            verdict.why, explicit_lang() or await prefs.language(db, session.user_id)
        )
        answer = _add(
            db, agent, "assistant", session_id=session.id, content=note, meta={"scope": True}
        )
        await db.commit()
        return ChatReply(note, "", "", [], answer.id)
    # P92: a correction or "remember this" is kept as a lesson now, so this very answer and
    # every later one use it; the person sees "Noted for next time" under the answer.
    noted = await _chat_lesson(db, agent, session, asked, text)
    # P94: ePerolehan asked in chat: the browser tools are given when this person may, else
    # the agent tells them plainly who can allow it.
    from . import browser_grant

    no_browser = await browser_grant.for_chat(db, agent, session.user_id, text)
    if not no_browser:  # P96: the office skill this asks for, given when this person may
        from . import skill_grant

        no_browser = await skill_grant.for_chat(db, agent, session.user_id, text)
    # Recalled memory rides on this turn only: it is not stored, and earlier turns stay
    # byte-identical, so the cached prompt prefix keeps hitting.
    recalled: list[dict[str, Any]] = []
    query = await _recall_query(db, session.id, asked.id, text)
    block, _, _ = await recall_block(
        db,
        agent,
        query,
        ws.timezone,
        exclude_session_id=session.id,
        used=recalled,
    )
    taught = await brain_lessons.block_for_chat(db, agent, query)
    block = "\n\n".join(b for b in (block, taught, no_browser) if b)
    # P22: the person's language rides on this turn too (never the system prompt). The
    # request's language (X-Lang, or a bot's use_lang), else the person's saved one.
    # P37/P97: the person's dialect or casual style, and what their dialect words mean, when
    # they write in Malay (mixed with English counts); otherwise plain speech, so a dialect
    # never outlives the setting. The same for every agent they talk to; a conversation may
    # pick another language or dialect for itself.
    voice = await prefs.voice(db, session.user_id, text, lang=explicit_lang(), pick=pick)
    note = lang_notes.turn_note(voice, text)
    block = f"{block}\n\n{note}" if block else note
    if (session.title or "").startswith(WHATSAPP_TITLE):
        block = f"{block}\n\n{WHATSAPP_FILES_NOTE}" if block else WHATSAPP_FILES_NOTE
    if pulse_client.configured() and pulse_client.social_links(text):
        block = f"{block}\n\n{SOCIAL_NOTE}" if block else SOCIAL_NOTE
    elif pulse_client.configured() and TOPIC_ASK.search(text or ""):
        block = f"{block}\n\n{TOPIC_NOTE}" if block else TOPIC_NOTE
    ctx = ToolContext(
        db=db, agent=agent, workspace=ws, task=None, person=session.user_id, session_id=session.id
    )
    # A person who could approve this agent's requests asking it directly (policy.py).
    approver = await policy.chat_approver(db, agent, session.user_id)
    # P51: their own AI opens their mail and computer only for them.
    mine = await owner_asks(db, agent, person=session.user_id)
    used: list[str] = []
    # Outside text was read in this conversation (policy.OUTSIDE_CONTENT). P29: it persists
    # across turns (the text is still in the context); the person's own "yes" right after
    # the agent asked for confirmation is the confirmation.
    outside_read = await _outside_seen(db, session.id, asked.id)
    confirmed = outside_read and await _confirms(db, session.id, asked.id, text)
    work_tail: list[dict[str, Any]] = []  # a promised-but-not-done reply, sent back once
    nudged_work = False
    for round_no in range(CHAT_ROUNDS):
        # The last round offers no tools: the agent answers from what it has found so far,
        # instead of the person getting "could not finish" after real work was done.
        last = round_no == CHAT_ROUNDS - 1
        history = await _history(db, session_id=session.id)
        prompt = await system_prompt(db, agent, "chat", session.memory_snapshot)
        messages = [{"role": "system", "content": prompt}]
        # P12: a long conversation is checkpointed instead of cut at a fixed count (which
        # could split a tool call from its results).
        window = await context.plan(
            db,
            session,
            history,
            workspace_id=ws.id,
            group=agent.model_group,
            pinned_first=False,
            window=await context.group_window(db, ws.id, agent.model_group),
            agent_id=agent.id,
        )
        messages += context.render(
            history,
            window,
            to_openai,
            pinned_first=False,
            extra={asked.id: block} if block else None,
        )
        messages += work_tail  # My Agentic: a promise sent back to be done (not saved)
        if last:
            messages.append({"role": "user", "content": FINAL_ROUND})
        tools = (
            None
            if last
            else offered_tools(
                agent,
                mcp=await _has_mcp(db, ws.id),
                pc=await pc_ready(db, agent) and mine,
                mail=await mail_ready(db, agent) and mine,
                teams=await teams_ready(db, agent) and mine,
            )
        )
        # P96: the same first question, same person, same sources: the answer it gave before.
        reuse = (
            answers.key(
                ws.id, agent.id, session.user_id, agent.model_group, messages, tools, voice.key
            )
            if round_no == 0
            and session.user_id
            and answers.may_reuse(
                text, len(history) == 1, noted is not None, routines.replay_on(ws, agent)
            )
            else None
        )
        if reuse and (hit := await answers.lookup(reuse)) is not None:
            saved = int(hit.get("tokens") or 0)
            answer = _add(
                db,
                agent,
                "assistant",
                session_id=session.id,
                content=hit["content"],
                meta={
                    "provider": "reuse",
                    "model": str(hit.get("model") or ""),
                    "tools": [],
                    "reused": {"saved": saved},
                    **({"recalled": recalled[:RECALLED_SHOWN]} if recalled else {}),
                },
            )
            await db.commit()
            await answers.count(ws.id, agent.id, saved)
            return ChatReply(hit["content"], "reuse", str(hit.get("model") or ""), [], answer.id)
        await agent_thinking(agent, True)
        try:
            reply = await gateway.chat(
                db,
                ws.id,
                agent.model_group,
                messages,
                task="agent.chat",
                tools=tools,
                max_tokens=1600 if last else 1200,
                agent_id=agent.id,
                branch_id=agent.branch_id,
            )
        except gateway.GatewayUnavailable:
            backup = await _backup_reply(db, ws, agent, history)
            if backup is None:
                raise
            reply = backup
        finally:
            await agent_thinking(agent, False)
        if (
            not reply.tool_calls
            and not nudged_work
            and round_no < CHAT_ROUNDS - 2
            and promises_more_work(reply.content)
        ):
            # My Agentic: "aku akan buat ... tunggu sekejap" ends the turn with nothing done
            # and the person waits forever. Send it back once to do the work now.
            nudged_work = True
            work_tail = [
                {"role": "assistant", "content": reply.content or ""},
                {"role": "user", "content": CHAT_WORK_NUDGE},
            ]
            continue
        if not reply.tool_calls and (reply.content or "").strip():
            if reuse and not reply.truncated and BACKUP_NOTE not in reply.content:
                await answers.keep(
                    reuse, reply.content, reply.model, reply.usage.prompt + reply.usage.completion
                )
            if reply.truncated:  # P29: say so instead of passing a cut-off reply as whole
                reply.content = f"{reply.content}\n\n{CUT_NOTE}"
            answer = _add(
                db,
                agent,
                "assistant",
                session_id=session.id,
                content=reply.content,
                meta={
                    "provider": reply.provider_name,
                    "model": reply.model,
                    "tools": used,
                    # What it remembered for this answer, shown under it (and correctable).
                    **({"recalled": recalled[:RECALLED_SHOWN]} if recalled else {}),
                    **({"lesson": noted.event()} if noted is not None else {}),
                },
            )
            await db.commit()
            return ChatReply(reply.content, reply.provider_name, reply.model, used, answer.id)
        _add(
            db,
            agent,
            "assistant",
            session_id=session.id,
            content=reply.content or None,
            tool_calls=reply.tool_calls,
        )
        await db.commit()
        work_tail = []  # it is working: the saved tool calls carry on from here
        for call in reply.tool_calls:
            fn = call.get("function") or {}
            name = str(fn.get("name", ""))
            args, err = _parse_args(fn.get("arguments"))
            if err or args is None:
                result = f"Error: {err}"
            elif name == "ask_human":
                result = "You are already talking to a person. Ask your question in your reply."
            else:
                d = await policy.evaluate(agent, name, args, asked_by=approver)
                if d.rule == "chat.person_asked" and outside_read and not confirmed:
                    result = OUTSIDE_HOLD
                elif d.effect == "allow":
                    result = await run_tool(ctx, name, args)
                    used.append(name)
                    if name in policy.OUTSIDE_CONTENT:
                        outside_read, confirmed = True, False
                elif d.effect == "ask":
                    result = (
                        "This needs approval, which only works inside a task. Tell the "
                        "person and suggest turning this into a task."
                    )
                else:
                    result = f"Blocked by policy ({d.rule}): {d.reason}"
            await _add_tool_result(
                db,
                agent,
                session_id=session.id,
                call_id=str(call.get("id")),
                name=name,
                content=result,
                query=text,
                args=args,
            )
        await db.commit()
    final = "I could not finish that in one go. Try asking in smaller steps, or make it a task."
    _add(db, agent, "assistant", session_id=session.id, content=final)
    await db.commit()
    return ChatReply(final, "", "", used)


# A chat answer may take several tool rounds (search the inbox, open three emails, answer).
CHAT_ROUNDS = 8
FINAL_ROUND = (
    "(System note, not from the person: you have used your tools for this message. Answer "
    "now from what you have found so far. If something could not be checked, say so in one "
    "line and offer to continue.)"
)


@dataclass
class OnceReply:
    content: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    tools_used: list[str]


async def chat_once(db: AsyncSession, agent: Agent, convo: list[dict[str, Any]]) -> OnceReply:
    """Stateless chat for the OpenAI-compatible API: the client sends the history each time.
    Same rules as dashboard chat: the agent's prompt, recalled memory, and only tools the
    policy allows outright (anything needing approval belongs in a task)."""
    ws = await db.get(Workspace, agent.workspace_id)
    assert ws is not None

    def text_of(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):  # [{"type": "text", "text": ...}, ...]
            return "\n".join(
                str(p.get("text", ""))
                for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            )
        return ""

    turns = [
        {"role": m["role"], "content": text_of(m.get("content"))}
        for m in convo
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
    ][-40:]
    turns = [t for t in turns if t["content"].strip()]
    if not turns or turns[-1]["role"] != "user":
        raise ValueError("The last message must be from the user.")
    st = await budget.state(db, agent, ws.timezone)
    if st.over:
        return OnceReply(over_budget_reply(st), "", 0, 0, [])
    block, _, _ = await recall_block(db, agent, turns[-1]["content"], ws.timezone)
    if block:
        turns[-1] = {"role": "user", "content": f"{turns[-1]['content']}\n\n{block}"}
    prompt = await system_prompt(db, agent, "chat", await core_memory.snapshot(db, agent))
    messages: list[dict[str, Any]] = [{"role": "system", "content": prompt}, *turns]
    ctx = ToolContext(db=db, agent=agent, workspace=ws, task=None)
    used: list[str] = []
    p_tokens = c_tokens = 0
    model = ""
    for _ in range(4):
        await agent_thinking(agent, True)
        try:
            reply = await gateway.chat(
                db,
                ws.id,
                agent.model_group,
                messages,
                task="agent.api",
                tools=offered_tools(agent),
                max_tokens=1200,
                agent_id=agent.id,
                branch_id=agent.branch_id,
            )
        finally:
            await agent_thinking(agent, False)
        p_tokens += reply.usage.prompt
        c_tokens += reply.usage.completion
        model = reply.model
        if not reply.tool_calls:
            return OnceReply(reply.content, model, p_tokens, c_tokens, used)
        messages.append(
            {"role": "assistant", "content": reply.content or None, "tool_calls": reply.tool_calls}
        )
        for call in reply.tool_calls:
            fn = call.get("function") or {}
            name = str(fn.get("name", ""))
            args, err = _parse_args(fn.get("arguments"))
            if err or args is None:
                result = f"Error: {err}"
            elif name == "ask_human":
                result = "You are talking to a person through an app. Ask in your reply."
            else:
                d = await policy.evaluate(agent, name, args)
                if d.effect == "allow":
                    result = await run_tool(ctx, name, args)
                    used.append(name)
                elif d.effect == "ask":
                    result = (
                        "This needs approval, which only works inside a task. Say so in your reply."
                    )
                else:
                    result = f"Blocked by policy ({d.rule}): {d.reason}"
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call.get("id")),
                    "name": name,
                    "content": result,
                }
            )
    return OnceReply(
        "I could not finish that in one go. Try a smaller question, or ask for a task.",
        model,
        p_tokens,
        c_tokens,
        used,
    )
