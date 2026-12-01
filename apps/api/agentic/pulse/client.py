"""Grey Pulse API (settings.pulse_url, key settings.pulse_api_key in the server's .env only).

- post report: one social-media post and its comments, analysed, as a PDF (minutes).
- topic report: a topic Pulse monitors (or a new one it starts collecting), as a PDF (longer).
"""

import re
from typing import Any

import httpx

from ..core.config import settings

TIMEOUT = 60.0

# Links to a post on a platform Pulse reads (a profile or a page link is not a post, but the
# report says so itself).
SOCIAL_URL = re.compile(
    r"https?://(?:[a-z0-9-]+\.)*(?:facebook\.com|fb\.watch|fb\.com|instagram\.com|tiktok\.com|"
    r"x\.com|twitter\.com|youtube\.com|youtu\.be|threads\.net|threads\.com|reddit\.com|redd\.it)"
    r"/[^\s<>\"')]*",
    re.I,
)


class PulseError(Exception):
    pass


def configured() -> bool:
    return bool(settings.pulse_url and settings.pulse_api_key)


def social_links(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).rstrip(".,;!?") for m in SOCIAL_URL.finditer(text or "")))


def eta_text(seconds: Any) -> str:
    try:
        s = max(30, int(float(seconds)))
    except (TypeError, ValueError):
        return "a few minutes"
    if s < 90:
        return "about 1 minute"
    if s < 3600:
        return f"about {round(s / 60)} minutes"
    h, m = divmod(round(s / 60), 60)
    return f"about {h} hour{'s' if h > 1 else ''}" + (f" {m} minutes" if m else "")


def eta_seconds(report: dict[str, Any]) -> float | None:
    """Pulse's timing fields (jobs.timing) under whichever name the build uses."""
    for k in ("eta_s", "remaining_s", "eta_seconds", "expected_s"):
        v = report.get(k)
        if isinstance(v, (int, float)) and v >= 0:
            return float(v)
    return None


def age_text(seconds: Any) -> str:
    try:
        s = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return "earlier"
    if s < 120:
        return "just now"
    if s < 3600:
        return f"{s // 60} minutes ago"
    if s < 172800:
        return f"{s // 3600} hour{'s' if s >= 7200 else ''} ago"
    return f"{s // 86400} days ago"


async def _call(method: str, path: str, **kw: Any) -> httpx.Response:
    if not configured():
        raise PulseError("Grey Pulse is not connected (no PULSE_URL / PULSE_API_KEY).")
    headers = {"Authorization": f"Bearer {settings.pulse_api_key}"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
            r = await c.request(
                method, settings.pulse_url.rstrip("/") + path, headers=headers, **kw
            )
    except httpx.HTTPError as e:
        raise PulseError(f"Grey Pulse did not answer ({type(e).__name__}).") from e
    if r.status_code in (401, 403):
        raise PulseError("Grey Pulse refused the service key.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:200]
        raise PulseError(f"Grey Pulse said: {detail or r.status_code}")
    return r


async def start_post_report(
    url: str, lang: str = "en", comments_max: int = 300, refresh: bool = False
) -> dict[str, Any]:
    """Pulse gives the report it already has for this post (reused, age_s) unless refresh."""
    params: dict[str, Any] = {"url": url, "comments_max": comments_max}
    if refresh:
        params["refresh"] = True
    r = await _call("POST", "/api/products/post", json={"lang": lang, "params": params})
    return r.json()


async def start_topic_report(
    query: str, topic_id: int | None = None, days: int = 30, lang: str = "en", refresh: bool = False
) -> dict[str, Any]:
    """Pulse gives the matched topic's newest report (reused, age_s) unless refresh."""
    body: dict[str, Any] = {"query": query, "days": days, "lang": lang, "refresh": refresh}
    if topic_id:
        body["topic_id"] = topic_id
    r = await _call("POST", "/api/service/topic-report", json=body)
    return r.json()


async def topics(q: str = "") -> list[dict[str, Any]]:
    r = await _call("GET", "/api/service/topics", params={"q": q})
    data = r.json()
    return data if isinstance(data, list) else []


async def report(report_id: int) -> dict[str, Any]:
    r = await _call("GET", f"/api/products/{int(report_id)}")
    return r.json()


async def pdf(report_id: int) -> bytes:
    r = await _call("GET", f"/api/products/{int(report_id)}/pdf")
    if not r.content.startswith(b"%PDF"):
        raise PulseError("Grey Pulse did not return a PDF.")
    return r.content


async def report_full(report_id: int) -> dict[str, Any]:
    r = await _call("GET", f"/api/products/{int(report_id)}", params={"full": "true"})
    return r.json()


_L = {
    "en": {
        "one": "In one line",
        "sent": "Comment sentiment",
        "read": "{n} of {total} comments read",
        "stance": "Stance on the post",
        "themes": "Main themes",
        "claims": "What the post claims",
        "risks": "Risks",
        "pdf": "The full report is in the PDF.",
        "pos": "positive",
        "neu": "neutral",
        "neg": "negative",
        "support": "support",
        "oppose": "oppose",
        "by": "By",
        "likes": "reactions",
        "comments": "comments",
        "shares": "shares",
        "views": "views",
    },
    "ms": {
        "one": "Ringkasnya",
        "sent": "Sentimen komen",
        "read": "{n} daripada {total} komen dibaca",
        "stance": "Pendirian terhadap hantaran",
        "themes": "Tema utama",
        "claims": "Dakwaan dalam hantaran",
        "risks": "Risiko",
        "pdf": "Laporan penuh dalam PDF.",
        "pos": "positif",
        "neu": "neutral",
        "neg": "negatif",
        "support": "sokong",
        "oppose": "tentang",
        "by": "Oleh",
        "likes": "reaksi",
        "comments": "komen",
        "shares": "kongsi",
        "views": "tontonan",
    },
}


_EMOJI = {
    "like": "👍",
    "love": "❤️",
    "care": "🤗",
    "haha": "😆",
    "wow": "😮",
    "sad": "😢",
    "anger": "😡",
    "angry": "😡",
}


def _num(v: Any) -> str:
    try:
        return f"{int(float(v)):,}"
    except (TypeError, ValueError):
        return str(v)


def _share(v: Any) -> str:
    """A share as Pulse gives it: {pct, n}, a number (percent) or a ready '40%'."""
    if isinstance(v, dict):
        v = v.get("pct")
    if isinstance(v, (int, float)):
        return f"{round(v)}%"
    return str(v) if v not in (None, "") else "?"


def _pct(part: Any, whole: Any) -> str:
    try:
        return f"{round(100 * float(part) / float(whole))}%"
    except (TypeError, ValueError, ZeroDivisionError):
        return "?"


def highlights(rep: dict[str, Any]) -> str:
    """A short WhatsApp summary of a finished report (sent with its PDF): Pulse's own `summary`
    block when it has one, else the post report's text and figures. '' when nothing usable."""
    data = rep.get("data") or {}
    lab = _L["ms" if rep.get("lang") == "ms" else "en"]
    out: list[str] = []
    s = data.get("summary") if isinstance(data.get("summary"), dict) else None
    if s:
        author = s.get("author")
        if isinstance(author, dict):
            author = author.get("name")
        if author:
            out.append(f"{lab['by']}: {author}")
        if s.get("subject"):
            per = s.get("period") or {}
            span = f" ({per.get('from')} – {per.get('to')})" if per.get("from") else ""
            out.append(f"*{s['subject']}*{span}")
        if s.get("headline"):
            out.append(f"*{lab['one']}:* {s['headline']}")
        eng = s.get("engagement") or {}
        if eng:
            bits = [
                f"{_num(eng.get(k))} {lab[k]}"
                for k in ("likes", "comments", "shares", "views")
                if eng.get(k)
            ]
            if bits:
                out.append(" · ".join(bits))
        sent = s.get("sentiment") or {}
        if sent:
            base = sent.get("base")
            what = (
                f" ({lab['read'].format(n=base, total=eng.get('comments') or base)})"
                if base and eng
                else (f" (n={base})" if base else "")
            )
            out.append(
                f"*{lab['sent']}*{what}: 👍 {_share(sent.get('positive'))} {lab['pos']} · "
                f"😐 {_share(sent.get('neutral'))} {lab['neu']} · 👎 "
                f"{_share(sent.get('negative'))} {lab['neg']}"
            )
        react = {k: v for k, v in (s.get("reactions") or {}).items() if v}
        if react:
            top = sorted(react.items(), key=lambda kv: -float(kv[1] or 0))[:5]
            out.append(" ".join(f"{_EMOJI.get(k, k)} {_num(v)}" for k, v in top))
        themes = [t for t in s.get("top_themes") or [] if isinstance(t, dict)][:4]
        if themes:
            out.append(f"*{lab['themes']}:*")
            out += [
                f"{i}. {t.get('name')} ({_share(t.get('share'))})" for i, t in enumerate(themes, 1)
            ]
        for k in (s.get("key_points") or [])[:4]:
            out.append(f"• {k}")
        if s.get("risk"):
            out.append(f"*{lab['risks']}:* {s['risk']}")
    elif data.get("stats") or data.get("text"):
        text, st = data.get("text") or {}, data.get("stats") or {}
        author = data.get("author") or {}
        if author.get("named") and author.get("name"):
            out.append(f"{lab['by']}: {author['name']}")
        if text.get("one_line"):
            out.append(f"*{lab['one']}:* {text['one_line']}")
        sent, n = st.get("sent") or {}, st.get("n") or 0
        if sent and n:
            eng = st.get("engagement") or {}
            out.append(
                f"*{lab['sent']}* ({lab['read'].format(n=n, total=eng.get('comments') or n)}): "
                f"👍 {_pct(sent.get('pos'), n)} {lab['pos']} · 😐 {_pct(sent.get('neu'), n)} "
                f"{lab['neu']} · 👎 {_pct(sent.get('neg'), n)} {lab['neg']}"
            )
        stance = st.get("stance") or {}
        if stance and n:
            out.append(
                f"*{lab['stance']}:* {lab['support']} {_pct(stance.get('support'), n)}, "
                f"{lab['oppose']} {_pct(stance.get('oppose'), n)}"
            )
        themes = [t for t in st.get("themes") or [] if isinstance(t, dict)][:4]
        if themes and n:
            out.append(f"*{lab['themes']}:*")
            out += [
                f"{i}. {t.get('label') or t.get('name') or str(t.get('note', ''))[:60]} "
                f"({_pct(t.get('n'), n)})"
                for i, t in enumerate(themes, 1)
            ]
        claims = [c for c in text.get("claims") or [] if c][:3]
        if claims:
            out.append(f"*{lab['claims']}:*")
            out += [f"• {c}" for c in claims]
        risks = [r for r in text.get("risks") or [] if r][:2]
        if risks:
            out.append(f"*{lab['risks']}:* " + " ".join(risks))
    if not out:
        return ""
    return "\n".join([*out, "", lab["pdf"]])
