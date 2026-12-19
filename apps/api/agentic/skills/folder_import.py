"""P102: bring a skill in from a folder (a SKILL.md with its reference files) into one office.

Run by the operator inside the api container, with the skill's folder copied in first:

    python -m agentic.skills.folder_import --workspace <id or slug> --src <folder> --dry-run
    python -m agentic.skills.folder_import --workspace <id or slug> --src <folder> \\
        --link eperolehan-tender

What comes in (nothing of the folder is kept in this repository; it goes into that office's
own database and vault):
- SKILL.md: the skill's instructions (name and description from its frontmatter), with a short
  "In this office" section in front: how its files load, that scripts and example folders are
  not here, notes go to office pages, messages to outsiders are drafts a person sends. It must
  fit the office's skill size (format.MAX_BODY).
- every markdown file under references/ (subfolders too) and under any --include folder: the
  skill's supporting files, brain pages skills/<name>/<file> that an agent loads with
  use_skill(name, file=...) only when a step needs one (use_skill lists them).
- tools/: the office has no sandbox for a skill's own scripts (they need PDF libraries, fonts
  and a browser on the person's computer), so no code comes in: a generated tools.md names
  each script and what its docstring says it does, so an agent can tell the person which to
  run.
- never: dot folders (.git), _bak* / _rev and build or check folders, anything that is not
  markdown (PDF, PNG, Office files), other top-level folders unless --include names them.

The operator reviewed the folder, so the skill is published straight away as an "official"
skill: on the Skills page, versioned (every changed run is a new version) and revertable;
an outside skill brought in from the Skills page still waits for review (importer.py). The
safety scan still runs on the instructions (a "block" finding stops the import) and on every
file (an injection stops it; a possible personal number or password word is reported).

My Agentic additions:
- instructions longer than a skill may be keep their first sections; the rest becomes the
  supporting file instructions-continued.md that they point to (cut at headings);
- a skill the app has its own tools for (tender-fulfillment: agents/tender_tools.py) gets a
  "Tools for this skill" section with the steps, so a small model knows what to call;
- private data stays out unless --private: references/bidder-profile.md, suppliers.md and
  lessons-learned.md, section 8 of corpus-notes.md (contacts), tenders/ (refused without it)
  and tools/build_company_profiles.py (never). A later run without --private removes the
  private files it brought in before.

Running it again updates in place: unchanged text is no new version, changed files are
rewritten, files gone from the folder are removed. A skill a person changed in the office
since the last import (or one of the same name made in the office) is not overwritten
without --force. --link <skill> links this skill to another (workspace settings
"skill_links"): work that gets that skill is told to use this one too (eperolehan.attach),
and ePerolehan work is given both (agents/skill_grant.match).

My Agentic, page scripts and reviewed imports (eperolehan-skills):
- scripts/*.js are page scripts a browser runs in a site's page (Claude Code ran them with
  evaluate_script). They come in as supporting files scripts/<name>.js.md (the code in a js
  fence, a line saying how it runs), so browser_run_script and the eperolehan flow tools run
  the skill's own code in the task's browser, never on the server and never code the model
  wrote. Other files in scripts/ (launch_edge.ps1) are listed in tools.md like tools/.
- --reviewed: the operator read the folder. A "secret" finding that is only words about
  passwords ("never store the eP password", a "Kata Laluan" field) is then a warning; a real
  value (a key, "password: xyz", an IC or card number, a private key) still stops the import.
"""

import argparse
import ast
import asyncio
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..brain.facts import _SECRET
from ..brain.pages import MAX_PAGE_CHARS, PathError, digest, normalize_path
from ..core import threats
from . import format as fmt

ACTOR = "system:skill-import"
IMPORTS = "skill_imports"  # workspace settings: {name: {"hash", "files", "source", "at"}}
REFERENCES = "references"
# My Agentic: company and supplier data a skill folder may hold. They come in only with
# --private (the owner's own database); the skill's method comes in without them.
PRIVATE_FILES = frozenset({"bidder-profile.md", "suppliers.md", "lessons-learned.md"})
PRIVATE_SECTIONS = {"corpus-notes.md": re.compile(r"^8[.\s]")}  # "## 8. Hardware ... contacts"
PRIVATE_DIRS = frozenset({"tenders"})
EXCLUDE_SCRIPTS = frozenset({"build_company_profiles.py"})
TOOLS_DIR = "tools"
TOOLS_PAGE = "tools.md"
SKIP_DIRS = frozenset({"build", "check", "rev", "node_modules", "__pycache__", "edge-profile"})
SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".ts", ".sh", ".ps1")
PAGE_SCRIPTS_DIR = "scripts"  # My Agentic: browser page scripts (see the docstring)
PAGE_SCRIPT_SUFFIX = ".js"
PAGE_SCRIPT_PAGE = ".js.md"  # how a page script is stored (brain pages end in .md)


class FolderImportError(ValueError):
    pass


@dataclass
class File:
    path: str  # inside the skill, e.g. references/guide.md
    text: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class Plan:
    name: str
    description: str
    body: str
    files: list[File]
    skipped: list[tuple[str, str]]  # (path, why)
    findings: list[dict[str, Any]]  # the safety scan of the instructions
    source: str


# ---------------------------------------------------------------- reading the folder


def _skip_part(part: str) -> bool:
    low = part.lower()
    return low.startswith((".", "_")) or low in SKIP_DIRS or low.endswith("profile")


def _description(raw: str) -> str:
    text = " ".join(str(raw or "").split())
    if len(text) > fmt.MAX_DESCRIPTION:
        text = text[: fmt.MAX_DESCRIPTION - 3].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    return text


def office_notes(
    name: str, link: str | None, *, files: bool, tools: bool, page_scripts: bool = False
) -> str:
    """The short section put in front of an imported skill's own instructions."""
    lines = ["## In this office"]
    if files:
        lines.append(
            f"- Its reference files load with use_skill(name='{name}', file='<file>'); "
            "use_skill lists them. Open one only when a step needs it."
        )
    if page_scripts:
        lines.append(
            f"- Its page scripts (scripts/*.js) are here: a read-only one runs in your task's "
            f"browser page with browser_run_script(skill='{name}', script='<name>', "
            "args=[...]); the ones that click or fill run inside the flow tools below. Never "
            "write or paste page code yourself."
        )
    missing = "Scripts, worked examples and per-case folders it mentions are not in the office"
    if page_scripts:
        missing = "Other scripts and per-case folders it mentions are not in the office"
    lines.append(
        f"- {missing}: {TOOLS_PAGE} says what each script does, and a person runs it on their "
        "own computer."
        if tools
        else f"- {missing}."
    )
    lines.append(
        "- Keep working notes as office pages (write_page, under wiki/). Never change this "
        "skill or its files: say what you learned in your result, and a person updates it."
    )
    lines.append(
        "- Emails and messages to people outside the office are drafts: a person reads and "
        "sends them."
    )
    if link:
        lines.append(f"- Work on a portal also follows the skill {link} and the site's playbook.")
    return "\n".join(lines) + "\n"


# My Agentic: sections the import adds (and a skill export takes out again, skills/bundle.py).
OFFICE_HEADING = "In this office"
GUIDE_HEADING = "Tools for this skill"
REST_HEADING = "The rest of this skill"
CONTINUED = "instructions-continued.md"
CONTINUED_HEAD = (
    "# {name}: the rest of its instructions\n\n"
    "This continues the skill's own instructions; use_skill(name='{name}') gives the first "
    "part.\n\n"
)


def tool_guide(name: str) -> str:
    """Step-by-step use of the app's own tools for a known skill (e.g. the tender tools for
    tender-fulfillment), put in front of its instructions so a small model knows what to call."""
    from ..agents import tools  # first: it loads every tool module (tender_tools too)
    from ..agents.eperolehan_tools import SKILL_GUIDES as EP_GUIDES
    from ..agents.tender_tools import SKILL_GUIDES

    assert tools.TOOLS
    guide = {**SKILL_GUIDES, **EP_GUIDES}.get(name, "").strip()
    return f"## {GUIDE_HEADING}\n{guide}\n" if guide else ""


def fit(name: str, head: str, own: str) -> tuple[str, str | None]:
    """(instructions, the text for CONTINUED or None). Instructions too long for a skill keep
    their first sections up to the limit; the rest becomes a supporting file the
    instructions point to (cut at headings, so no step is split)."""
    body = f"{head}\n{own.strip()}\n"
    if len(body) <= fmt.MAX_BODY:
        return body, None
    blocks = fmt.sections(own.strip() + "\n")
    pointer = (
        f'\n## {REST_HEADING}\nThe next sections (from "{{first}}") are in '
        f"use_skill(name='{name}', file='{CONTINUED}'). Load it when you reach them.\n"
    )
    room = fmt.MAX_BODY - len(head) - len(pointer) - 200
    kept: list[str] = []
    for b in blocks:
        if sum(map(len, kept)) + len(b) > room:
            break
        kept.append(b)
    rest = blocks[len(kept) :]
    parent = ""
    if rest and rest[0].startswith("### "):
        tops = [b for b in kept if b.startswith("## ")]
        if tops:
            parent = f"## {fmt.heading_of(tops[-1])} (continued)\n\n"
    first = fmt.heading_of(rest[0]) or "the next step"
    body = f"{head}\n{''.join(kept).strip()}\n" + pointer.replace("{first}", first[:80])
    return body, CONTINUED_HEAD.format(name=name) + parent + "".join(rest)


def _script_line(path: Path) -> str:
    """What a script says it does: the first line of its docstring (parsed, never run); for
    another kind of script, its first comment line."""
    if path.suffix != ".py":
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:2000]
        except OSError:
            return ""
        for line in head.splitlines():
            m = re.match(r"^\s*(?://|#)\s*(\S.*)$", line)
            if m:
                return " ".join(m.group(1).split())[:200]
            if line.strip():
                break
        return ""
    try:
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8", errors="replace")))
    except (SyntaxError, ValueError):
        return ""
    return " ".join((doc or "").strip().split("\n", 1)[0].split())[:200]


def _tools_page(name: str, scripts: list[tuple[str, int, str]]) -> str:
    rows = "\n".join(
        f"- `{p}` ({n:,} bytes){': ' + what if what else ''}" for p, n, what in scripts
    )
    return (
        f"# Scripts of the skill {name}\n\n"
        "These scripts belong to the skill's own build kit. They are not in the office and "
        "office agents cannot run them: they run on the person's own computer (Python and "
        "the libraries the skill names). When a step needs one, tell the person which script "
        "to run and with which files, and carry on with what the office can do.\n\n"
        f"{rows}\n"
    )


def page_script_file(name: str, rel: str, code: str) -> File:
    """A page script as the supporting file it is stored as: scripts/<x>.js.md, its code in a
    js fence (longer than any backtick run inside it) and one line on how it runs."""
    stem = rel.rsplit("/", 1)[-1].removesuffix(PAGE_SCRIPT_SUFFIX)
    ticks = "`" * max(3, max((len(m) for m in re.findall(r"`+", code)), default=0) + 1)
    text = (
        f"# Page script {rel} (skill {name})\n\n"
        "A page script: it runs in the browser's page on the site, never on the server. Run "
        f"it with browser_run_script(skill='{name}', script='{stem}', args=[...]) when it only "
        "reads the page; scripts that click or fill run only inside the flow tools.\n\n"
        f"{ticks}js\n{code.rstrip()}\n{ticks}\n"
    )
    return File(f"{rel}.md", text)


_FENCE_OPEN = re.compile(r"^(`{3,})js[ \t]*$", re.M)


def page_script_code(text: str) -> str | None:
    """The code of a stored page script (None: not one)."""
    m = _FENCE_OPEN.search(text or "")
    if m is None:
        return None
    end = re.compile(rf"^{m.group(1)}[ \t]*$", re.M).search(text, m.end())
    if end is None:
        return None
    return text[m.end() + 1 : end.start()].rstrip("\n") + "\n"


# Patterns a reference text trips by describing its subject ("leave without approval" in a
# guide to attendance rules): reported for the operator, not a stop. Anything else the scan
# finds (overriding the rules, moving secrets out, hidden characters) stops the import.
WARN_ONLY = frozenset({"skip_approval", "html_comment_injection"})


def _check_file(text: str) -> tuple[list[str], str | None]:
    """(warnings, why it may not come in)."""
    found = threats.scan(text, "strict")
    if hard := [t for t in found if t not in WARN_ONLY]:
        return [], f"the safety scan found {', '.join(hard)}"
    warnings = [
        f"mentions {t.replace('_', ' ')} (read it: a subject, not an order?)" for t in found
    ]
    if _SECRET.search(text):
        warnings.append("may hold a personal number, a card number or a password word")
    return warnings, None


# My Agentic (--reviewed): what a real secret VALUE looks like, as opposed to words about one.
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY|\b\d{6}-\d{2}-\d{4}\b"
    r"|\b(?:\d[ -]?){13,19}\b"
    r"|\b(?:password|passwd|pwd|kata\s*laluan|api[_ -]?key|secret|token)\b[\"']?\s*[:=]\s*"
    r"[\"'`]?(?![<{$*%(\[]|x{3}|\.\.\.)[^\s\"'`,;)]{4,})",
    re.I,
)


def secret_values(text: str) -> list[str]:
    """Real secret values in a text (a key, a password assignment, an IC or card number),
    shown masked; words about passwords are not one."""
    out = []
    for m in _SECRET_VALUE.finditer(text or ""):
        v = m.group(0)
        out.append(v[:6] + "..." if len(v) > 6 else "...")
    return out[:5]


def relax_reviewed(findings: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """--reviewed: a "secret" block that is only words about passwords becomes a warning."""
    if secret_values(text):
        return findings
    out = []
    for f in findings:
        if f["level"] == "block" and f["code"] == "secret":
            f = {
                "level": "warn",
                "code": "secret_mention",
                "message": "Mentions passwords or keys (no value found; the operator reviewed it).",
            }
        out.append(f)
    return out


def private_text(rel: str, text: str) -> str | None:
    """A reference file without its private parts (None: the whole file is private)."""
    base = rel.rsplit("/", 1)[-1].lower()
    if base in PRIVATE_FILES:
        return None
    cut = PRIVATE_SECTIONS.get(base)
    if not cut:
        return text
    keep: list[str] = []
    dropping = False
    for block in fmt.sections(text):
        if block.startswith(("# ", "## ")):
            dropping = bool(cut.match(fmt.heading_of(block)))
        if not dropping:
            keep.append(block)
    return "".join(keep)


def read_folder(
    src: Path,
    link: str | None = None,
    include: tuple[str, ...] = (),
    private: bool = False,
    reviewed: bool = False,
) -> Plan:
    """What would come in from this folder. Raises FolderImportError for a folder that is not a
    skill or instructions that do not fit; nothing is written. reviewed: the operator read the
    folder (relax_reviewed)."""
    from .scan import scan
    from .store import known_tools

    skill_md = src / "SKILL.md"
    if not skill_md.is_file():
        raise FolderImportError(f"{src} has no SKILL.md.")
    meta, own = fmt.parse(skill_md.read_text(encoding="utf-8"))
    name = fmt.slug(str(meta.get("name") or src.name))
    description = _description(str(meta.get("description") or ""))
    if not name or not description:
        raise FolderImportError("SKILL.md needs frontmatter with a name and a description.")
    allowed = {REFERENCES, *(d.strip("/\\") for d in include)}
    if not private and allowed & PRIVATE_DIRS:
        raise FolderImportError(
            "tenders/ holds per-tender data (costs, quotes): bring it in only with --private."
        )
    files: list[File] = []
    skipped: list[tuple[str, str]] = []
    scripts: list[tuple[str, int, str]] = []
    page_scripts = 0
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src).as_posix()
        parts = rel.split("/")
        if rel == "SKILL.md":
            continue
        if any(_skip_part(p) for p in parts[:-1]) or parts[-1].startswith("."):
            skipped.append((rel, "build, backup or hidden folder"))
            continue
        if parts[0] == PAGE_SCRIPTS_DIR and len(parts) > 1:
            if path.suffix.lower() != PAGE_SCRIPT_SUFFIX:
                if path.suffix.lower() in SCRIPT_SUFFIXES:
                    scripts.append((rel, path.stat().st_size, _script_line(path)))
                skipped.append((rel, "script: listed in tools.md, not brought in"))
                continue
            code = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            if len(code) > MAX_PAGE_CHARS - 1_000:
                skipped.append((rel, f"over {MAX_PAGE_CHARS:,} characters"))
                continue
            try:
                normalize_path(f"skills/{name}/{rel}.md")
            except PathError:
                skipped.append((rel, "a name the office cannot store"))
                continue
            warnings, why = _check_file(code)
            if why:
                raise FolderImportError(f"{rel}: {why}. Fix the file first.")
            page = page_script_file(name, rel, code)
            page.warnings = warnings
            files.append(page)
            page_scripts += 1
            continue
        if parts[0] == TOOLS_DIR and len(parts) > 1:
            if parts[-1] in EXCLUDE_SCRIPTS:
                skipped.append((rel, "script with private paths: left out"))
                continue
            if path.suffix.lower() in SCRIPT_SUFFIXES:
                scripts.append((rel, path.stat().st_size, _script_line(path)))
            skipped.append((rel, "script: listed in tools.md, not brought in"))
            continue
        if len(parts) == 1 or parts[0] not in allowed:
            skipped.append((rel, "not a reference file"))
            continue
        if path.suffix.lower() != ".md":
            skipped.append((rel, "not markdown"))
            continue
        text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        if not private:
            kept = private_text(rel, text)
            if kept is None:
                skipped.append((rel, "private (company or supplier data): only with --private"))
                continue
            text = kept
        if len(text) > MAX_PAGE_CHARS:
            skipped.append((rel, f"over {MAX_PAGE_CHARS:,} characters"))
            continue
        try:
            normalize_path(f"skills/{name}/{rel}")
        except PathError:
            skipped.append((rel, "a name the office cannot store"))
            continue
        warnings, why = _check_file(text)
        if why:
            raise FolderImportError(f"{rel}: {why}. Fix the file first.")
        files.append(File(rel, text, warnings))
    if scripts:
        files.append(File(TOOLS_PAGE, _tools_page(name, scripts)))
    guide = tool_guide(name)
    longer = len(guide) + len(own) + 1_000 > fmt.MAX_BODY
    notes = office_notes(
        name, link, files=bool(files) or longer, tools=bool(scripts), page_scripts=page_scripts > 0
    )
    head = f"{notes}\n{guide}" if guide else notes
    body, rest = fit(name, head, own)
    if rest is not None:  # My Agentic: what does not fit is a supporting file, not refused
        files.append(File(CONTINUED, rest))
        files.sort(key=lambda f: f.path)
    if "when to use" not in own.lower():
        with_when = f"## When to use\n{description}\n\n{body}"
        if len(with_when) <= fmt.MAX_BODY:
            body = with_when  # only when it fits: the section is a nicety, the text is not
    fmt.check(name, description, body)
    findings = scan(body, description, known_tools())
    if reviewed:
        findings = relax_reviewed(findings, f"{description}\n{body}")
    files.sort(key=lambda f: f.path)
    return Plan(name, description, body, files, skipped, findings, src.name)


# ---------------------------------------------------------------- writing it


async def _workspace(db: Any, key: str) -> Any:
    from sqlalchemy import or_, select

    from ..models import Workspace

    ws = await db.scalar(select(Workspace).where(or_(Workspace.id == key, Workspace.slug == key)))
    if ws is None:
        rows = (await db.execute(select(Workspace.id, Workspace.slug, Workspace.name))).all()
        have = "; ".join(f"{i} ({s}, {n})" for i, s, n in rows) or "none"
        raise FolderImportError(f"No workspace {key!r}. Workspaces: {have}.")
    return ws


async def _pages(db: Any, ws_id: str, name: str) -> dict[str, str]:
    """The skill's supporting files in the office now: {file: hash}."""
    from sqlalchemy import select

    from ..models import BrainPage
    from .store import vault_path

    prefix = f"skills/{name}/"
    rows = (
        await db.execute(
            select(BrainPage.path, BrainPage.hash).where(
                BrainPage.workspace_id == ws_id,
                BrainPage.path.startswith(prefix, autoescape=True),
                BrainPage.path != vault_path(name),
            )
        )
    ).all()
    return {p.removeprefix(prefix): h for p, h in rows}


def _guard(skill: Any, record: dict[str, Any] | None, force: bool) -> str | None:
    """Why this run may not overwrite the office's skill (None: it may)."""
    if skill is None or force:
        return None
    if record is None:
        return (
            f"The office already has a skill called {skill.name} that this import did not "
            "make. Use --force to replace its text (its versions stay)."
        )
    if digest(skill.body) != record.get("hash"):
        return (
            f"{skill.name} was changed in the office since the last import (now version "
            f"{skill.version}). Look at it on the Skills page; use --force to replace it."
        )
    if skill.status != "active":
        return f"{skill.name} was retired in the office. Use --force to bring it back."
    return None


async def apply(
    db: Any, ws: Any, plan: Plan, *, link: str | None, force: bool, dry_run: bool
) -> dict[str, Any]:
    """Create or update the skill and its files in this workspace. In dry_run, only say
    what would happen. Raises FolderImportError when it may not."""
    from ..brain import embed
    from ..brain import store as brain_store
    from ..models import Skill, SkillVersion
    from ..services import audit, events
    from . import store
    from .scan import blocked

    if blocked(plan.findings):
        raise FolderImportError(
            "The safety scan blocked the instructions: "
            + "; ".join(f["message"] for f in plan.findings if f["level"] == "block")
        )
    if not dry_run:
        await store.ensure_builtin(db, ws)
    seeds = {b[0] for b in store.BUILTIN} if dry_run else set()  # seeded on a real run
    if link and link not in seeds and await store.find(db, ws.id, link) is None:
        raise FolderImportError(f"There is no skill {link!r} in this office to link to.")
    skill = await store.find(db, ws.id, plan.name)
    record = ((ws.settings or {}).get(IMPORTS) or {}).get(plan.name)
    if why := _guard(skill, record, force):
        raise FolderImportError(why)
    now_pages = await _pages(db, ws.id, plan.name)
    new_paths = {f.path for f in plan.files}
    write = [f for f in plan.files if now_pages.get(f.path) != digest(f.text)]
    remove = sorted(set((record or {}).get("files") or []) & set(now_pages) - new_paths)
    changed = (
        skill is None
        or skill.body.strip() != plan.body.strip()
        or skill.description != plan.description
        or skill.status != "active"
    )
    links = dict((ws.settings or {}).get("skill_links") or {})
    linked = list(links.get(link) or []) if link else []
    out: dict[str, Any] = {
        "skill": plan.name,
        "action": "create" if skill is None else "update" if changed else "unchanged",
        "version": (1 if skill is None else skill.version + 1) if changed else skill.version,
        "files_written": [f.path for f in write],
        "files_unchanged": len(plan.files) - len(write),
        "files_removed": remove,
        "link": link if link and plan.name not in linked else None,
    }
    if dry_run:
        return out
    if not (changed or write or remove or out["link"]) and record is not None:
        return out  # nothing to do: no version, no audit line
    author = brain_store.Author(ACTOR, "Skill import")
    now = datetime.now(UTC)
    note = f"Imported from the folder {plan.source} ({len(plan.files)} files)"
    if changed:
        vec = await embed.embed_one(f"{plan.name}: {plan.description}")
        if skill is None:
            skill = Skill(
                workspace_id=ws.id,
                name=plan.name,
                description=plan.description,
                body=plan.body,
                version=1,
                trust="official",
                created_by=ACTOR,
                approved_by=ACTOR,
                embedding=vec,
            )
            db.add(skill)
            await db.flush()
        else:
            skill.version += 1
            skill.description, skill.body, skill.status = plan.description, plan.body, "active"
            skill.approved_by, skill.embedding = ACTOR, vec
        db.add(
            SkillVersion(
                skill_id=skill.id,
                version=skill.version,
                description=plan.description,
                body=plan.body,
                created_by=ACTOR,
                approved_by=ACTOR,
                note=note[:300],
                created_at=now,
            )
        )
    await db.refresh(ws, ["settings"], with_for_update={"key_share": True})
    settings = dict(ws.settings or {})
    imports = dict(settings.get(IMPORTS) or {})
    imports[plan.name] = {
        "hash": digest(plan.body),
        "files": sorted(new_paths),
        "source": plan.source,
        "at": now.isoformat(timespec="seconds"),
    }
    settings[IMPORTS] = imports
    if link:
        links = dict(settings.get("skill_links") or {})
        links[link] = list(dict.fromkeys([*(links.get(link) or []), plan.name]))
        settings["skill_links"] = links
    ws.settings = settings
    await audit.record(
        db,
        ws.id,
        ACTOR,
        "skill.imported",
        target=skill.id,
        after={
            "name": plan.name,
            "version": skill.version,
            "files": len(plan.files),
            "written": len(write),
            "removed": len(remove),
            "link": link,
        },
        note=note,
    )
    if changed:  # the vault copy (commits, with everything above)
        await store.mirror(db, ws, skill, f"skills: v{skill.version} {plan.name} (import)", author)
    for f in write:
        await brain_store.save_page(
            db, ws, f"skills/{plan.name}/{f.path}", f.text, author, f"skills: {plan.name} {f.path}"
        )
    for path in remove:
        await brain_store.delete_page(db, ws, f"skills/{plan.name}/{path}", author)
    await db.commit()
    await events.publish(ws.id, "skill.updated", {"skill_id": skill.id, "name": plan.name})
    return out


# ---------------------------------------------------------------- the command


def _report(plan: Plan) -> str:
    """Names and sizes only: never the content."""
    lines = [
        f"Skill {plan.name}: instructions {len(plan.body):,} characters "
        f"(limit {fmt.MAX_BODY:,}), description {len(plan.description)} characters.",
        f"Files to bring in ({len(plan.files)}):",
    ]
    lines += [f"  {f.path}  {len(f.text):,} characters" for f in plan.files]
    for f in plan.files:
        lines += [f"  note: {f.path} {w}" for w in f.warnings]
    lines.append(f"Left out ({len(plan.skipped)}):")
    by_why: dict[str, list[str]] = {}
    for path, why in plan.skipped:
        by_why.setdefault(why, []).append(path)
    for why, paths in by_why.items():
        shown = ", ".join(paths[:8]) + (f" and {len(paths) - 8} more" if len(paths) > 8 else "")
        lines.append(f"  {len(paths)} {why}: {shown}")
    if plan.findings:
        lines.append("Safety scan of the instructions:")
        lines += [f"  {f['level']}: {f['code']}" for f in plan.findings]
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m agentic.skills.folder_import",
        description="Bring a skill folder (SKILL.md + references/) into one office.",
    )
    p.add_argument("--src", required=True, help="the skill's folder (with SKILL.md)")
    p.add_argument("--workspace", help="the office: its id or slug")
    p.add_argument("--link", help="link it to this office skill, e.g. eperolehan-tender")
    p.add_argument("--include", action="append", default=[], help="another folder to bring in")
    p.add_argument("--dry-run", action="store_true", help="say what would happen, write nothing")
    p.add_argument("--force", action="store_true", help="replace a skill changed in the office")
    p.add_argument(
        "--private",
        action="store_true",
        help="also bring in company and supplier data (bidder profile, suppliers, lessons)",
    )
    p.add_argument(
        "--reviewed",
        action="store_true",
        help="you read the folder: words about passwords are a warning (real values still stop)",
    )
    return p


async def _run(args: argparse.Namespace, plan: Plan) -> dict[str, Any]:
    from ..core.db import SessionLocal, engine

    try:
        async with SessionLocal() as db:
            ws = await _workspace(db, args.workspace)
            return await apply(db, ws, plan, link=args.link, force=args.force, dry_run=args.dry_run)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    src = Path(args.src)
    try:
        plan = read_folder(src, args.link, tuple(args.include), args.private, args.reviewed)
    except (FolderImportError, fmt.SkillFormatError) as e:
        print(f"Not imported: {e}", file=sys.stderr)
        return 1
    print(_report(plan))
    if not args.workspace:
        if not args.dry_run:
            print("Give --workspace to import it.", file=sys.stderr)
            return 1
        return 0
    try:
        out = asyncio.run(_run(args, plan))
    except FolderImportError as e:
        print(f"Not imported: {e}", file=sys.stderr)
        return 1
    head = "Would" if args.dry_run else "Done:"
    print(
        f"{head} {out['action']} {out['skill']} (version {out['version']}); files written "
        f"{len(out['files_written'])}, unchanged {out['files_unchanged']}, removed "
        f"{len(out['files_removed'])}" + (f"; linked to {out['link']}" if out["link"] else "") + "."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
