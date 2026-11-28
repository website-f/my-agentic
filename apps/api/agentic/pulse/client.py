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
