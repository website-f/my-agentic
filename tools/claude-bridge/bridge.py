"""My Agentic <-> Claude Code bridge, run on the laptop.

It only calls out (no open port): long-polls My Agentic for jobs the owner asked for in the
chat or on WhatsApp, runs each as `claude -p` in an allow-listed project folder and posts the
answer back, which My Agentic posts into the chat. Standard library only (Python 3.10+).

    python bridge.py --init      write a config template (then fill in the token and folders)
    python bridge.py --check     check the config, the token and the claude command
    pythonw bridge.py            run in the background (see README.md)

Config: %USERPROFILE%\\.my-agentic\\claude-bridge.json (or --config / MY_AGENTIC_BRIDGE_CONFIG):

    {
      "server": "https://my.oriondesk.space",
      "token": "mab_...",                       (or env MY_AGENTIC_BRIDGE_TOKEN)
      "folders": {"my-agentic": "C:\\\\Users\\\\me\\\\code\\\\my-agentic"},
      "allow_subfolders": false,
      "claude": "claude",
      "timeout_minutes": 30,
      "permission_mode": null,                  (null = your own Claude Code settings)
      "allowed_tools": [],                      (e.g. ["Read", "Grep", "Glob", "Edit"])
      "model": null,
      "max_parallel": 2,
      "progress": true
    }

Safety: a job runs only in a folder listed here (by name, or its exact path; a path inside one
only with allow_subfolders); the prompt goes to claude on stdin (never through a shell or the
command line); no permission bypass unless you put it in permission_mode yourself.
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

VERSION = "1.0"
HOME = Path(os.environ.get("USERPROFILE") or Path.home())
DEFAULT_CONFIG = HOME / ".my-agentic" / "claude-bridge.json"
LOG_FILE = HOME / ".my-agentic" / "claude-bridge.log"
BEAT_EVERY = 30
PROGRESS_EVERY = 10  # seconds between progress posts
SESSION_ID = re.compile(r"^[A-Za-z0-9_\-]{8,100}$")
MAX_TEXT = 190_000

log = logging.getLogger("claude-bridge")

TEMPLATE = {
    "server": "https://my.oriondesk.space",
    "token": "",
    "folders": {"example": str(HOME / "code" / "example")},
    "allow_subfolders": False,
    "claude": "claude",
    "timeout_minutes": 30,
    "permission_mode": None,
    "allowed_tools": [],
    "model": None,
    "max_parallel": 2,
    "progress": True,
}


class Rejected(Exception):
    """A job this laptop will not run (the reason goes back to the chat)."""


# ---------------------------------------------------------------- config


def load_config(path: Path) -> dict[str, Any]:
    cfg = {**TEMPLATE, **json.loads(path.read_text(encoding="utf-8-sig"))}
    cfg["token"] = os.environ.get("MY_AGENTIC_BRIDGE_TOKEN") or cfg.get("token") or ""
    cfg["server"] = str(cfg["server"]).rstrip("/")
    if not isinstance(cfg.get("folders"), dict):
        raise ValueError("folders must be an object: {name: path}")
    return cfg


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(p))))


def folders_of(cfg: dict[str, Any]) -> list[dict[str, str]]:
    return [{"name": str(n), "path": str(p)} for n, p in cfg["folders"].items()]


def resolve_folder(cfg: dict[str, Any], folder: str) -> tuple[str, str]:
    """(name, real path) of an allowed folder, else Rejected. `folder` is a name from the
    config, or a path equal to one (inside one only with allow_subfolders)."""
    asked = (folder or "").strip().strip('"')
    if not asked:
        raise Rejected("no folder was given")
    names = ", ".join(cfg["folders"]) or "none"
    for name, path in cfg["folders"].items():
        if asked.lower() == str(name).lower():
            real = _norm(path)
            if not os.path.isdir(real):
                raise Rejected(f"the folder for '{name}' does not exist on the laptop")
            return str(name), real
    if any(sep in asked for sep in ("/", "\\", ":")):
        want = _norm(asked)
        for name, path in cfg["folders"].items():
            root = _norm(path)
            inside = want == root or (
                cfg.get("allow_subfolders") and os.path.commonpath([want, root]) == root
            )
            if inside and os.path.isdir(want):
                return str(name), want
    raise Rejected(f"'{asked}' is not an allowed folder on this laptop (allowed: {names})")


def claude_command(cfg: dict[str, Any]) -> list[str]:
    """The claude program (a list in tests: a fake one). The prompt is NOT in it (stdin)."""
    c = cfg.get("claude") or "claude"
    if isinstance(c, list):
        return [str(x) for x in c]
    found = shutil.which(str(c))
    if not found:
        raise Rejected(f"the '{c}' command was not found on the laptop")
    return [found]


def build_command(cfg: dict[str, Any], job: dict[str, Any]) -> list[str]:
    cmd = claude_command(cfg) + ["-p"]
    stream = bool(cfg.get("progress", True))
    cmd += (
        ["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
    )
    resume = job.get("resume")
    if resume:
        if not SESSION_ID.match(str(resume)):
            raise Rejected("the session to continue has an odd id")
        cmd += ["--resume", str(resume)]
    if cfg.get("permission_mode"):
        cmd += ["--permission-mode", str(cfg["permission_mode"])]
    if cfg.get("allowed_tools"):
        cmd += ["--allowedTools", ",".join(str(t) for t in cfg["allowed_tools"])]
    if cfg.get("model"):
        cmd += ["--model", str(cfg["model"])]
    return cmd


# ---------------------------------------------------------------- running one job


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":  # the npm shim starts node under cmd: take the whole tree
        subprocess.run(  # noqa: S603 - a fixed Windows command
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S607
            capture_output=True,
            check=False,
        )
    else:
        proc.kill()


def _describe(event: dict[str, Any]) -> list[str]:
    """Short progress lines from one stream-json event."""
    out = []
    if event.get("type") == "assistant":
        for part in (event.get("message") or {}).get("content") or []:
            if part.get("type") == "tool_use":
                inp = part.get("input") or {}
                what = (
                    inp.get("command")
                    or inp.get("file_path")
                    or inp.get("pattern")
                    or inp.get("description")
                    or ""
                )
                out.append(f"{part.get('name')}: {str(what)[:200]}".strip(": "))
            elif part.get("type") == "text" and part.get("text"):
                out.append(str(part["text"]).strip().replace("\n", " ")[:200])
    return out


def run_job(cfg: dict[str, Any], job: dict[str, Any], on_progress=None) -> dict[str, Any]:
    """Run one job; returns the result to post: {ok, text, error, session_id, cost_usd,
    duration_ms}. Never raises for the job's own failures."""
    started = time.time()
    try:
        name, path = resolve_folder(cfg, str(job.get("folder") or ""))
        cmd = build_command(cfg, job)
    except Rejected as e:
        return {"ok": False, "text": "", "error": f"Not run: {e}."}
    log.info("job %s: claude in %s (%s)", job.get("id"), name, path)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = {**os.environ, "MY_AGENTIC_JOB": str(job.get("id") or "")}
    try:
        proc = subprocess.Popen(  # noqa: S603 - the configured claude; the prompt goes on stdin
            cmd,
            cwd=path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
            env=env,
        )
    except OSError as e:
        return {"ok": False, "text": "", "error": f"Could not start claude: {e}"}
    timeout = float(cfg.get("timeout_minutes") or 30) * 60
    expired = threading.Event()

    def too_long() -> None:
        expired.set()
        _kill(proc)

    timer = threading.Timer(timeout, too_long)
    timer.daemon = True
    timer.start()
    err_lines: list[str] = []
    reader = threading.Thread(target=lambda: err_lines.extend(proc.stderr or []), daemon=True)
    reader.start()
    try:
        assert proc.stdin is not None
        proc.stdin.write(str(job.get("prompt") or ""))
        proc.stdin.close()
    except OSError:
        pass
    final: dict[str, Any] | None = None
    session_id = None
    texts: list[str] = []
    raw: list[str] = []
    for line in proc.stdout or []:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            raw.append(line)
            continue
        if not isinstance(ev, dict):
            continue
        session_id = ev.get("session_id") or session_id
        if ev.get("type") == "result":
            final = ev
        elif on_progress is not None:
            for p in _describe(ev):
                on_progress(p)
        if ev.get("type") == "assistant":
            for part in (ev.get("message") or {}).get("content") or []:
                if part.get("type") == "text" and part.get("text"):
                    texts.append(str(part["text"]))
    proc.wait()
    timer.cancel()
    reader.join(timeout=2)
    took = int((time.time() - started) * 1000)
    timed_out = expired.is_set()
    if final is not None and not timed_out:
        ok = not final.get("is_error") and final.get("subtype") == "success"
        text = str(final.get("result") or "") or "\n\n".join(texts)
        return {
            "ok": ok and proc.returncode == 0,
            "text": text[:MAX_TEXT],
            "error": "" if ok else f"Claude Code ended with: {final.get('subtype') or 'an error'}",
            "session_id": final.get("session_id") or session_id,
            "cost_usd": final.get("total_cost_usd"),
            "duration_ms": final.get("duration_ms") or took,
        }
    why = (
        f"stopped after {round(timeout / 60, 1):g} minutes (timeout_minutes)"
        if timed_out
        else f"claude exited with code {proc.returncode}"
    )
    tail = "".join(err_lines[-15:]).strip() or "\n".join(raw[-15:])
    return {
        "ok": False,
        "text": "\n\n".join(texts)[:MAX_TEXT],
        "error": f"{why}. {tail[-1500:]}".strip(),
        "session_id": session_id,
        "duration_ms": took,
    }


# ---------------------------------------------------------------- talking to My Agentic


class Api:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.base = cfg["server"]
        self.token = cfg["token"]

    def call(
        self, method: str, path: str, body: dict | None = None, timeout: float = 30
    ) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(  # noqa: S310 - the configured server (https)
            self.base + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": f"my-agentic-claude-bridge/{VERSION}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - the configured server
            raw = r.read()
        return json.loads(raw) if raw else {}


class Bridge:
    def __init__(self, cfg: dict[str, Any], api: Api | None = None) -> None:
        self.cfg = cfg
        self.api = api or Api(cfg)
        self.lock = threading.Lock()
        self.queues: dict[str, queue.Queue] = {}
        self.held: set[str] = set()
        self.running: set[str] = set()
        self.slots = threading.Semaphore(max(1, int(cfg.get("max_parallel") or 2)))
        self.stop = threading.Event()
        self.claude_version = ""

    # -- heartbeat
    def beat(self) -> None:
        with self.lock:
            held, running = sorted(self.held), sorted(self.running)
        self.api.call(
            "POST",
            "/api/claude-bridge/heartbeat",
            {
                "machine": platform.node()[:80],
                "folders": folders_of(self.cfg),
                "running": running,
                "held": held,
                "version": VERSION,
                "claude": self.claude_version,
            },
        )

    def beat_loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.beat()
            except Exception as e:  # noqa: BLE001 - keep beating; the server may be restarting
                log.warning("heartbeat failed: %s", e)
            self.stop.wait(BEAT_EVERY)

    # -- jobs
    def take(self, job: dict[str, Any]) -> None:
        """One job from the server: refused at once, or queued behind its folder's jobs."""
        try:
            name, _ = resolve_folder(self.cfg, str(job.get("folder") or ""))
        except Rejected as e:
            self.report(job, {"ok": False, "text": "", "error": f"Not run: {e}."})
            return
        with self.lock:
            self.held.add(job["id"])
            q = self.queues.get(name)
            if q is None:
                q = self.queues[name] = queue.Queue()
                threading.Thread(target=self.folder_worker, args=(q,), daemon=True).start()
        q.put(job)

    def folder_worker(self, q: queue.Queue) -> None:
        """One job at a time per folder."""
        while not self.stop.is_set():
            job = q.get()
            with self.slots:
                self.run_one(job)

    def run_one(self, job: dict[str, Any]) -> None:
        jid = job["id"]
        with self.lock:
            self.running.add(jid)
        pending: list[str] = []
        last_post = [0.0]

        def progress(text: str) -> None:
            pending.append(text)
            if time.time() - last_post[0] >= PROGRESS_EVERY:
                self.events(jid, [{"kind": "progress", "text": t} for t in pending[-5:]])
                pending.clear()
                last_post[0] = time.time()

        self.events(jid, [{"kind": "started", "text": f"on {platform.node()}"}])
        try:
            result = run_job(self.cfg, job, progress)
        except Exception as e:  # noqa: BLE001 - report, never die
            log.exception("job %s crashed", jid)
            result = {"ok": False, "text": "", "error": f"The bridge failed: {e}"}
        self.report(job, result)
        with self.lock:
            self.running.discard(jid)
            self.held.discard(jid)

    def events(self, jid: str, events: list[dict]) -> None:
        try:
            self.api.call("POST", f"/api/claude-bridge/jobs/{jid}/events", {"events": events})
        except Exception as e:  # noqa: BLE001 - progress is best effort
            log.info("progress for %s not sent: %s", jid, e)

    def report(self, job: dict[str, Any], result: dict[str, Any]) -> None:
        for attempt in range(6):  # the answer matters: retry for a few minutes
            try:
                self.api.call(
                    "POST", f"/api/claude-bridge/jobs/{job['id']}/result", result, timeout=60
                )
                log.info("job %s reported (ok=%s)", job["id"], result.get("ok"))
                return
            except urllib.error.HTTPError as e:
                if e.code in (400, 401, 404, 422):
                    log.warning("job %s result refused: %s", job["id"], e)
                    return
                log.warning("job %s result not sent (%s), retrying", job["id"], e)
            except Exception as e:  # noqa: BLE001
                log.warning("job %s result not sent (%s), retrying", job["id"], e)
            time.sleep(min(60, 5 * (attempt + 1)))

    def poll_once(self, wait: float = 25) -> bool:
        got = self.api.call("GET", f"/api/claude-bridge/next?wait={int(wait)}", timeout=wait + 30)
        job = got.get("job")
        if job:
            log.info("job %s for %s", job.get("id"), job.get("folder"))
            self.take(job)
            return True
        return False

    def run(self) -> None:
        try:
            out = subprocess.run(  # noqa: S603 - the configured claude
                claude_command(self.cfg) + ["--version"],
                capture_output=True,
                text=True,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
            self.claude_version = ("Claude Code " + out.stdout.strip())[:80]
        except Exception as e:  # noqa: BLE001
            log.warning("claude --version failed: %s", e)
        threading.Thread(target=self.beat_loop, daemon=True).start()
        backoff = 5
        while not self.stop.is_set():
            try:
                self.poll_once()
                backoff = 5
            except urllib.error.HTTPError as e:
                wait = 60 if e.code in (401, 403) else backoff
                if e.code in (401, 403):
                    log.error("My Agentic refused the token (HTTP %s). Make a new one.", e.code)
                else:
                    log.warning("poll failed: HTTP %s", e.code)
                self.stop.wait(wait)
                backoff = min(120, backoff * 2)
            except Exception as e:  # noqa: BLE001 - offline, sleeping laptop, server restart
                log.warning("poll failed: %s", e)
                self.stop.wait(backoff)
                backoff = min(120, backoff * 2)


# ---------------------------------------------------------------- command line


def setup_logging(verbose: bool) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if sys.stderr is not None and sys.stdout is not None:  # pythonw has neither
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="My Agentic <-> Claude Code bridge")
    ap.add_argument(
        "--config",
        default=os.environ.get("MY_AGENTIC_BRIDGE_CONFIG") or str(DEFAULT_CONFIG),
    )
    ap.add_argument("--init", action="store_true", help="write a config template")
    ap.add_argument("--check", action="store_true", help="check config, token and claude")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    path = Path(a.config)
    if a.init:
        if path.exists():
            print(f"{path} exists already; edit it.")
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(TEMPLATE, indent=2), encoding="utf-8")
        print(
            f"Wrote {path}. Put the token from My Agentic (Settings > Claude Code on my "
            "laptop) and your project folders in it, then run --check."
        )
        return 0
    setup_logging(a.verbose)
    try:
        cfg = load_config(path)
    except (OSError, ValueError) as e:
        print(f"Config problem ({path}): {e}. Run with --init to make one.", file=sys.stderr)
        return 2
    if not cfg["token"]:
        print("No token in the config (or MY_AGENTIC_BRIDGE_TOKEN).", file=sys.stderr)
        return 2
    if a.check:
        good = True
        for f in folders_of(cfg):
            here = os.path.isdir(_norm(f["path"]))
            good &= here
            print(f"folder {f['name']}: {f['path']} {'ok' if here else 'MISSING'}")
        try:
            print("claude:", " ".join(claude_command(cfg)))
        except Rejected as e:
            print("claude:", e)
            good = False
        try:
            Bridge(cfg).beat()
            print(f"server {cfg['server']}: token ok (the laptop shows online in Settings)")
        except Exception as e:  # noqa: BLE001
            print(f"server {cfg['server']}: {e}")
            good = False
        return 0 if good else 1
    log.info(
        "bridge %s starting for %s, folders: %s", VERSION, cfg["server"], ", ".join(cfg["folders"])
    )
    Bridge(cfg).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
