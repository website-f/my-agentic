"""My Agentic: social-media reports from Grey Pulse.

- social_media_report: one post (Facebook, TikTok, Instagram, X, YouTube, Threads, Reddit link)
  with its comments, analysed by Pulse into a PDF, usually in a few minutes.
- social_topic_report: a topic Pulse monitors, or a new one it starts collecting (longer).
- social_report_status / social_topics: where a report is; what topics Pulse has.

The person gets the estimated time at once; pulse/watch.py posts the PDF into the same chat
(WhatsApp or the web chat) when Pulse finishes.
"""

from typing import Any

from ..pulse import client, watch
from .tools import Tool, ToolContext

NOT_CONNECTED = (
    "Error: Grey Pulse is not connected to My Agentic yet (PULSE_URL / PULSE_API_KEY on the "
    "server). Tell the person; do not try to read the social-media link another way."
)


def _lang(args: dict[str, Any]) -> str:
    return "ms" if str(args.get("lang") or "").lower().startswith(("ms", "bm", "malay")) else "en"


def _refresh(args: dict[str, Any]) -> bool:
    return str(args.get("refresh") or "").lower() in ("1", "true", "yes", "on")


async def _existing_file(ctx: ToolContext, rid: int, title: str) -> str:
    """The PDF of a report Pulse already finished: the copy in Files if it came before, else
    fetched now.
    A file made or named in this turn goes with the WhatsApp answer by itself."""
    from sqlalchemy import select

    from ..models import DocFile

    tag = f"grey pulse report {rid}"
    old = await ctx.db.scalar(
        select(DocFile.id)
        .where(DocFile.workspace_id == ctx.workspace.id, DocFile.source_path == tag)
        .order_by(DocFile.created_at.desc())
        .limit(1)
    )
    if old:
        return old
    data = await client.pdf(rid)
    w = {"ws": ctx.workspace.id, "agent": ctx.agent.id, "person": ctx.person}
    return await watch.save_pdf(w, rid, title, data)


async def _reused(ctx: ToolContext, rep: dict[str, Any], rid: int, label: str) -> str | None:
    """Pulse gave a report it already had: the finished PDF now, or the one being built is
    followed."""
    if not rep.get("reused"):
        return None
    title = str(rep.get("title") or rep.get("topic_name") or label)
    age = client.age_text(rep.get("age_s"))
    if str(rep.get("status")) == "ready":
        try:
            fid = await _existing_file(ctx, rid, title)
        except client.PulseError as e:
            return f"Error: Pulse has the report ({rid}) but the PDF did not come: {e}"
        from ..channels import wa_bot

        await wa_bot.attach(ctx.session_id, fid)  # sent with the WhatsApp answer, named or not
        try:
            hl = client.highlights(await client.report_full(rid))
        except client.PulseError:
            hl = ""
        shown = (
            "\nHighlights (send them as they are, under one line saying it is the existing "
            f"report from {age}):\n{hl}\n"
            if hl
            else ""
        )
        return (
            f"Grey Pulse already has this report: {title} (report {rid}, made {age}), file {fid}. "
            "It was NOT run again (no new crawl). The PDF is attached here (name the file id).\n"
            "Tell the person in their language that this is the existing report from "
            f"{age}, and that they can ask for an update if they want fresh data "
            "(then call again with refresh=true)." + shown
        )
    if int(rid) not in await watch.pending():
        await watch.add(
            ctx.workspace.id,
            ctx.agent.id,
            ctx.session_id,
            rid,
            label,
            client.eta_seconds(rep),
            person=ctx.person,
        )
    return (
        f"Grey Pulse is already making this report (report {rid}, {rep.get('status')}); no second "
        f"run was started. About {client.eta_text(client.eta_seconds(rep) or 120)} left; the PDF "
        "comes into this chat when it is done.\nTell the person this in their language."
    )


async def _social_media_report(ctx: ToolContext, args: dict[str, Any]) -> str:
    if not client.configured():
        return NOT_CONNECTED
    url = str(args.get("url") or "").strip()
    links = client.social_links(url)
    if not links:
        return (
            "Error: give the link of one social-media post (Facebook, TikTok, Instagram, X, "
            "YouTube, Threads, Reddit)."
        )
    try:
        comments = max(20, min(500, int(args.get("comments_max") or 300)))
    except (TypeError, ValueError):
        comments = 300
    try:
        rep = await client.start_post_report(links[0], _lang(args), comments, _refresh(args))
    except client.PulseError as e:
        return f"Error: {e}"
    rid = int(rep["id"])
    again = await _reused(ctx, rep, rid, "Post analysis")
    if again:
        return again
    eta = client.eta_seconds(rep)
    await watch.add(
        ctx.workspace.id,
        ctx.agent.id,
        ctx.session_id,
        rid,
        "Post analysis",
        eta,
        person=ctx.person,
    )
    return (
        f"Grey Pulse started the post analysis (report {rid}, {rep.get('status') or 'queued'}). "
        f"Estimated time: {client.eta_text(eta or 150)}. When it is done, the PDF (post summary, "
        "what it is about, the comments' sentiment and themes, notable comments, risks) is sent "
        "into this chat by itself.\nTell the person this in their language, with the estimated "
        "time; do not analyse the post yourself and do not fetch the link another way."
    )


async def _social_topic_report(ctx: ToolContext, args: dict[str, Any]) -> str:
    if not client.configured():
        return NOT_CONNECTED
    query = str(args.get("topic") or args.get("query") or "").strip()
    if not query and not args.get("topic_id"):
        return "Error: give the topic (a name, keywords) or topic_id from social_topics."
    try:
        days = max(1, min(365, int(args.get("days") or 30)))
        topic_id = int(args["topic_id"]) if args.get("topic_id") else None
    except (TypeError, ValueError):
        return "Error: days and topic_id are numbers."
    try:
        rep = await client.start_topic_report(query, topic_id, days, _lang(args), _refresh(args))
    except client.PulseError as e:
        return f"Error: {e}"
    rid = int(rep.get("product_id") or rep.get("id"))
    name = rep.get("topic_name") or query
    again = await _reused(
        ctx,
        {**rep, "title": rep.get("title") or f"Topic report: {name}"},
        rid,
        f"Topic report: {name}",
    )
    if again:
        return again + (f" (It covers the last {rep['days']} days.)" if rep.get("days") else "")
    eta = client.eta_seconds(rep)
    await watch.add(
        ctx.workspace.id,
        ctx.agent.id,
        ctx.session_id,
        rid,
        f"Topic report: {name}",
        eta,
        person=ctx.person,
    )
    new = (
        " It is a NEW topic: Pulse first collects posts about it, then writes the report."
        if rep.get("created_topic")
        else ""
    )
    note = f" Pulse: {rep['note']}" if rep.get("note") else ""
    return (
        f"Grey Pulse started the topic report on '{name}' (report {rid}, last {days} days).{new}"
        f" Estimated time: {client.eta_text(eta or 900)}.{note} The PDF is sent into this chat "
        "when it is done.\nTell the person this in their language, with the estimated time."
    )


async def _social_report_status(ctx: ToolContext, args: dict[str, Any]) -> str:
    if not client.configured():
        return NOT_CONNECTED
    try:
        rid = int(args.get("report_id"))
    except (TypeError, ValueError):
        waiting = await watch.pending()
        if not waiting:
            return "No Grey Pulse report is waiting right now."
        return "Waiting Grey Pulse reports: " + ", ".join(
            f"{r} ({w['label']})" for r, w in waiting.items()
        )
    try:
        rep = await client.report(rid)
    except client.PulseError as e:
        return f"Error: {e}"
    prog = rep.get("progress") or {}
    step = prog.get("label") or prog.get("step") if isinstance(prog, dict) else None
    eta = client.eta_seconds(rep)
    return (
        f"Report {rid}: {rep.get('title') or ''} - {rep.get('status')}"
        + (f", now: {step}" if step else "")
        + (f", about {client.eta_text(eta)} left" if eta and rep.get("status") != "ready" else "")
        + (f". Error: {rep['error']}" if rep.get("error") else "")
        + (". It is sent into the chat when ready." if rid in await watch.pending() else "")
    )


async def _social_topics(ctx: ToolContext, args: dict[str, Any]) -> str:
    if not client.configured():
        return NOT_CONNECTED
    try:
        rows = await client.topics(str(args.get("query") or ""))
    except client.PulseError as e:
        return f"Error: {e}"
    if not rows:
        return "Grey Pulse has no topic like that. social_topic_report can start a new one."
    return "Grey Pulse topics:\n" + "\n".join(
        f"- {t.get('id')}: {t.get('name')}"
        + (f" ({t['items']} items)" if t.get("items") is not None else "")
        + (f", last collected {t['last_run_at']}" if t.get("last_run_at") else "")
        for t in rows[:20]
    )


_LANG = {"type": "string", "description": "The person's language: ms or en"}
_REFRESH = {
    "type": "boolean",
    "description": "true ONLY when the person asks for an update / fresh / latest data on a "
    "post or "
    "topic already reported. Otherwise leave it out: Pulse gives the report it already has at "
    "once, without crawling again.",
}

PULSE_TOOLS = (
    Tool(
        "social_media_report",
        "Analyse a social-media post",
        "ALWAYS use this when someone shares or asks about a link to a social-media post "
        "(facebook.com incl. /share/ links, fb.watch, tiktok.com, instagram.com, x.com / "
        "twitter.com, youtube.com / youtu.be, threads.net, reddit.com) and wants it analysed, "
        "summarised, or asks what it says / what people say about it. Grey Pulse fetches that "
        "post and its comments and writes a PDF report (post summary, context, comment sentiment "
        "and themes, notable comments, risks). Returns the estimated time at once; the PDF is "
        "posted into this chat when ready. The same post asked again gets the report Pulse already "
        "made, at once (no new crawl); refresh=true only when they ask for an update. Never use "
        "web_fetch or the browser for these links.",
        {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The post's link"},
                "lang": _LANG,
                "comments_max": {
                    "type": "integer",
                    "description": "Comments to read (default 300)",
                },
                "refresh": _REFRESH,
            },
            "required": ["url"],
        },
        "low",
        "allow",
        _social_media_report,
    ),
    Tool(
        "social_topic_report",
        "Social-media topic report",
        "A Grey Pulse report on a TOPIC (a person in their public role, a party, a brand, an "
        "issue) across social media and news over the last N days: volume, sentiment, themes, "
        "top posts, outlook, as a PDF. Uses the topic Pulse already monitors (social_topics), or "
        "starts a new one, which takes longer (collection first). Returns the estimated time at "
        "once; the PDF comes into this chat when done. A topic that already has a report gets "
        "it at once; refresh=true only when they ask for an update. For ONE post use "
        "social_media_report.",
        {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "The topic: name or keywords"},
                "topic_id": {"type": "integer", "description": "A Pulse topic id, if known"},
                "days": {"type": "integer", "description": "How many days back (default 30)"},
                "lang": _LANG,
                "refresh": _REFRESH,
            },
        },
        "low",
        "allow",
        _social_topic_report,
    ),
    Tool(
        "social_report_status",
        "Social report status",
        "Where a Grey Pulse report is (report_id), or the list of reports still being made.",
        {"type": "object", "properties": {"report_id": {"type": "integer"}}},
        "low",
        "allow",
        _social_report_status,
    ),
    Tool(
        "social_topics",
        "Grey Pulse topics",
        "The topics Grey Pulse monitors (search by name), with their ids.",
        {"type": "object", "properties": {"query": {"type": "string"}}},
        "low",
        "allow",
        _social_topics,
    ),
)
