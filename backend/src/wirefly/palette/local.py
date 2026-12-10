"""`wirefly pack check`: the checks Manage palette runs before installing a pack, on a pack being written.

The same code as the install preview (`preview_git`), so a pack that passes here passes there, on the same
Wirefly version and platform. By default the working tree is checked as it would be committed (tracked
files with their changes, and new files that git does not ignore); `head=True` checks the last commit only.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..events import EventBus
from ..registry import default_registry
from ..studio.service import Studio
from .git import preview_git

DOCS = "https://wirefly.dev/nodes/pack-checks/"
SKIP = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", ".ruff_cache", ".mypy_cache"}


class CheckError(Exception):
    """The folder cannot be checked (not a folder, not a git repository with --head, git missing…)."""


def _git(*args: str, cwd: Path) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env, check=False)
    except FileNotFoundError:
        raise CheckError("git is not installed") from None
    if done.returncode != 0:
        raise CheckError(f"git {args[0]}: {done.stderr.strip() or 'failed'}")
    return done.stdout


def is_repo(folder: Path) -> bool:
    try:
        return _git("rev-parse", "--show-toplevel", cwd=folder).strip() == str(folder.resolve())
    except CheckError:
        return False


def working_files(folder: Path) -> list[str]:
    """What a commit of the working tree would hold: tracked files and new files git does not ignore
    (every file but caches and virtual environments, outside a git repository)."""
    if is_repo(folder):
        out = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard", cwd=folder)
        return sorted({f for f in out.split("\0") if f and os.path.lexists(folder / f)})
    found = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP]
        found += [str((Path(root) / f).relative_to(folder)) for f in files]
    return sorted(found)


def snapshot(folder: Path, into: Path) -> Path:
    """A one-commit repository of the working tree in `into`; symbolic links stay links (a check refuses them)."""
    repo = into / "tree"
    repo.mkdir(parents=True)
    for rel in working_files(folder):
        src, dst = folder / rel, repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            os.symlink(os.readlink(src), dst)
        elif src.is_file():
            shutil.copy2(src, dst)
    _git("init", "-q", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("-c", "user.name=wirefly", "-c", "user.email=pack-check@wirefly.invalid", "commit", "-q", "--allow-empty", "-m", "working tree", cwd=repo)
    return repo


async def check_folder(folder: Path, head: bool = False) -> dict[str, Any]:
    """The install preview of the pack in `folder` (its working tree, or its last commit with `head`)."""
    folder = folder.resolve()
    if not folder.is_dir():
        raise CheckError(f"{folder} is not a folder")
    if head and not is_repo(folder):
        raise CheckError(f"{folder} is not the root of a git repository: --head checks a commit")
    with tempfile.TemporaryDirectory(prefix="wirefly-pack-check-") as tmp:
        work = Path(tmp)
        source = folder if head else snapshot(folder, work)
        project = work / "project"
        project.mkdir()
        studio = Studio(project, default_registry(), EventBus())
        preview = await preview_git(studio, work / "previews", str(source), None)
        shutil.rmtree(preview.pop("dir"), ignore_errors=True)
    return {**preview, "folder": str(folder), "checked": "head" if head else "working tree"}


# ------------------------------------------------------------------ text report

MARKS = {"ok": "✓", "warning": "⚠", "error": "✗", "skipped": "–"}


def _lines(detail: Any) -> list[str]:
    if not detail:
        return []
    if isinstance(detail, str):
        return detail.splitlines()
    return [str(d) for d in detail]


def report(preview: dict[str, Any], version: str) -> str:
    """The checks as text, with every problem of the node files and where the rules are explained."""
    m = preview.get("manifest") or {}
    pack = m.get("pack", {}) if isinstance(m, dict) else {}
    title = f"{pack.get('name', '?')} {pack.get('version', '')}".strip() if pack else "(no manifest)"
    what = "the last commit" if preview["checked"] == "head" else "the working tree, uncommitted changes included"
    out = [f"Pack {title} — {what}", f"{preview['folder']} · Wirefly {version}", ""]
    for c in preview["checks"]:
        out.append(f"  {MARKS.get(c['state'], '?')} {c['label']}")
        if c["state"] != "ok" or c["id"] in ("requires", "system"):
            out += [f"      {line}" for line in _lines(c.get("detail"))]
        if c["id"] == "nodes":
            # the check lists the errors; the warnings of the files (no docstring…) are worth fixing too
            for f in preview.get("files", []):
                for p in f.get("problems", []):
                    if p.get("kind") == "warning":
                        where = f"{f['file']}:{p['line']}" if p.get("line") else f["file"]
                        out.append(f"      ⚠ {where}: {p['message']}")
    out.append("")
    out.append(preview["summary"])
    failed = [c["id"] for c in preview["checks"] if c["state"] in ("error", "warning")]
    if failed:
        out.append("Rules: " + ", ".join(f"{DOCS}#{i}" for i in dict.fromkeys(failed)))
    return "\n".join(out)
