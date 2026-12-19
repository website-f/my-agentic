"""My Agentic: a skill as a zip file in the open Agent Skills layout, out and in.

Export (any installed skill): <name>/SKILL.md (frontmatter name + description, then the
skill's own instructions) and <name>/references/... (its supporting files). What the app
added on import is taken out again: the "In this office" and "Tools for this skill" sections
and the pointer to instructions-continued.md, whose text is put back at the end of SKILL.md
(Claude Code and other agents have no 12,000-character limit). The generated tools.md is left
out (the scripts are not in the app). Private data stays out unless asked for
(folder_import.PRIVATE_FILES / PRIVATE_SECTIONS), so a zip can be shared.

Such a zip installs as it is in Claude Code (unzip into ~/.claude/skills/), in another My
Agentic (the Skills page or import_zip below), or in any agent that reads SKILL.md folders.

Import (owner only, from the Skills page): the zip is unpacked into a temporary folder with
limits (size, number of files, no paths outside the folder, no links), then brought in by
folder_import exactly as a folder would be (safety scan, versions, private data only when
asked).
"""

import io
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import folder_import as fi
from . import format as fmt

MAX_ZIP = 5_000_000  # bytes uploaded
MAX_FILES = 400
MAX_TOTAL = 8_000_000  # bytes unpacked
KEEP_SUFFIXES = (".md", *fi.SCRIPT_SUFFIXES)
INJECTED = (fi.OFFICE_HEADING, fi.GUIDE_HEADING, fi.REST_HEADING)


class BundleError(ValueError):
    pass


def own_text(body: str, continued: str | None = None) -> str:
    """The skill's own instructions: the app's added sections out, the continued part back."""
    keep: list[str] = []
    dropping = False
    for block in fmt.sections(body):
        head = fmt.heading_of(block)
        if block.startswith(("# ", "## ")):
            dropping = head in INJECTED
        if not dropping:
            keep.append(block)
    text = "".join(keep).strip()
    if continued:
        rest = continued.split("\n\n", 2)[2] if continued.count("\n\n") >= 2 else continued
        rest = re.sub(r"^## .+ \(continued\)\n+", "", rest.lstrip())
        text = f"{text}\n\n{rest.strip()}"
    return text + "\n"


async def export_zip(
    db: AsyncSession, workspace_id: str, skill: Any, private: bool = False
) -> bytes:
    from ..models import BrainPage
    from .store import vault_path

    prefix = f"skills/{skill.name}/"
    rows = (
        await db.execute(
            select(BrainPage.path, BrainPage.body).where(
                BrainPage.workspace_id == workspace_id,
                BrainPage.path.startswith(prefix, autoescape=True),
                BrainPage.path != vault_path(skill.name),
            )
        )
    ).all()
    files = {p.removeprefix(prefix): b for p, b in rows}
    continued = files.pop(fi.CONTINUED, None)
    files.pop(fi.TOOLS_PAGE, None)  # generated: lists scripts that are not in the app
    skill_md = fmt.render(
        {"name": skill.name, "description": skill.description},
        own_text(skill.body, continued),
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{skill.name}/SKILL.md", skill_md)
        for rel, body in sorted(files.items()):
            # My Agentic: a page script goes back out as the .js file it came from.
            if rel.startswith(f"{fi.PAGE_SCRIPTS_DIR}/") and rel.endswith(fi.PAGE_SCRIPT_PAGE):
                code = fi.page_script_code(body)
                if code is not None:
                    z.writestr(f"{skill.name}/{rel.removesuffix('.md')}", code)
                    continue
            if not private:
                kept = fi.private_text(rel, body)
                if kept is None:
                    continue
                body = kept
            path = rel if "/" in rel else f"{fi.REFERENCES}/{rel}"
            z.writestr(f"{skill.name}/{path}", body)
    return buf.getvalue()


def _safe(name: str) -> PurePosixPath | None:
    p = PurePosixPath(name.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or (p.parts and ":" in p.parts[0]):
        return None
    return p


def unpack(data: bytes, dest: Path) -> Path:
    """The skill folder (the one holding SKILL.md) from a zip, written under `dest`."""
    if len(data) > MAX_ZIP:
        raise BundleError(f"The zip is too big (limit {MAX_ZIP // 1_000_000} MB).")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise BundleError("That is not a zip file.") from e
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES:
            raise BundleError(f"The zip has too many files (limit {MAX_FILES}).")
        skills = sorted(
            (p for i in infos if (p := _safe(i.filename)) and p.name == "SKILL.md"),
            key=lambda p: len(p.parts),
        )
        if not skills or len(skills[0].parts) > 2:
            raise BundleError("The zip needs a SKILL.md at its top or in one folder.")
        root = skills[0].parent
        total = 0
        for i in infos:
            p = _safe(i.filename)
            if p is None:
                raise BundleError(f"The zip holds a path outside its folder: {i.filename}")
            if stat.S_ISLNK(i.external_attr >> 16):
                continue  # links are never followed
            if root.parts and p.parts[: len(root.parts)] != root.parts:
                continue
            if p.suffix.lower() not in KEEP_SUFFIXES:
                continue
            total += i.file_size
            if total > MAX_TOTAL:
                raise BundleError("The zip unpacks too large.")
            out = dest.joinpath(*p.parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src:
                body = src.read(MAX_TOTAL + 1)
            out.write_bytes(body)
    return dest.joinpath(*root.parts) if root.parts else dest


async def import_zip(
    db: AsyncSession,
    ws: Any,
    data: bytes,
    filename: str,
    *,
    force: bool = False,
    private: bool = False,
) -> dict[str, Any]:
    """Bring a skill zip into this workspace (as folder_import does with a folder)."""
    with tempfile.TemporaryDirectory(prefix="skill-zip-") as tmp:
        folder = unpack(data, Path(tmp) / "skill")
        plan = fi.read_folder(folder, None, (), private)
        plan.source = (re.sub(r"[^\w .()-]", "_", filename or "skill.zip"))[:120]
    return await fi.apply(db, ws, plan, link=None, force=force, dry_run=False)
