"""Packs: nodes installed from a git repository, kept as a working copy in nodes/packs/<pack>/.

Git runs through `asyncio.create_subprocess_exec` with an argument list (never a shell), `--` before the
URL, `GIT_TERMINAL_PROMPT=0` (it never waits for a password) and a 60 s timeout. The node files are the
`*.py` at the root of the repository whose names follow the Studio's rule; they are read from git objects
(`git cat-file`), so what the user sees in a preview is what is installed, and a symbolic link is refused.

Records of the installed packs (URL, ref, commit, installed time) are in nodes/packs/packs.yaml.

A pack may also ship one Python package (a root folder with `__init__.py`) and a `requirements.txt`
(see deps.py): both are shown in the preview, the requirements installed into a folder of the preview
first (so the files are validated with them), then moved to nodes/packs/.deps/<pack>/<tag>/.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException

from ..project import ignore_in_git, write_file
from ..studio.service import NAME_RE, Studio, pack_package
from . import deps
from .files import WARNING, first_error, problems_of
from ..widgets import BUILTIN, LEGACY_BUILTIN, check_folder as check_widgets

WARNING_DEPS = (
    "This code, and the Python packages it lists, will run on the Wirefly server, with the server's rights. "
    "Read it before you install it."
)

GIT_TIMEOUT = 60.0  # seconds
PACKS_FILE = "packs.yaml"


class GitMissing(RuntimeError):
    """The `git` executable is not on this server (503)."""


class GitError(RuntimeError):
    """git failed: a bad URL or ref, no network, a timeout… (400)."""


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()


async def git(*args: str, cwd: Path | None = None, timeout: float = GIT_TIMEOUT, env: dict[str, str] | None = None) -> str:
    """Run `git <args>` and return its standard output (`env`: more environment variables)."""
    # only the usual transports: never ext:: (it runs a command), whatever the machine's git config says
    env = {**os.environ, **(env or {}), "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:http:ssh:git:file"}
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise GitMissing("git is not installed on this server: packs need it") from exc
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError as exc:
        await _stop(proc)
        raise GitError(f"git stopped after {timeout:g} s: the repository is too slow or waits for input") from exc
    except BaseException:  # cancelled (the server stops): never leave git running
        await _stop(proc)
        raise
    if proc.returncode != 0:
        lines = err.decode(errors="replace").strip().splitlines()
        raise GitError("\n".join(lines[-4:]) or f"git {args[0]} failed")
    return out.decode(errors="replace")


# ------------------------------------------------------------ names & URLs


def check_url(url: str, ref: str | None) -> None:
    """Refuse what git could read as an option (`--upload-pack=…`) or what cannot be a URL or a ref."""
    if not url.strip() or url.startswith("-") or any(c.isspace() for c in url):
        raise ValueError("the repository address (https://…, ssh, or a local path) must not start with '-' or contain spaces")
    if ref is not None and (ref.startswith("-") or any(c.isspace() for c in ref)):
        raise ValueError("the branch or tag must not start with '-' or contain spaces")


def pack_name(url: str, taken: set[str]) -> str:
    """The pack's name: the repository's last URL segment, without `.git`, lower case, then unique."""
    last = re.split(r"[/:]", url.strip().rstrip("/"))[-1].lower().removesuffix(".git")
    base = re.sub(r"^[^a-z]+", "", re.sub(r"[^a-z0-9_-]", "-", last))[:64].rstrip("-_") or "pack"
    name, n = base, 2
    while name in taken:
        suffix = f"-{n}"
        name = base[: 64 - len(suffix)].rstrip("-_") + suffix
        n += 1
    return name


def _taken(studio: Studio) -> set[str]:
    names = {p.name for p in studio.packs_dir.iterdir()} if studio.packs_dir.is_dir() else set()
    return names | set(_records(studio)) | {BUILTIN, LEGACY_BUILTIN}  # wirefly/<name> (once bluenode/<name>) are Wirefly's own widgets


def _types(studio: Studio, pack: str) -> list[str]:
    prefix = f"packs/{pack}/"
    return [t for key, types in studio.loaded.items() if key.startswith(prefix) for t in types]


def _existing_pack(studio: Studio, pack: str) -> Path:
    """The folder of an installed pack, or 404."""
    path = studio.pack_path(pack)  # 400 for a bad name (StudioError)
    if not path.is_dir():
        raise HTTPException(404, f"no pack {pack!r}")
    return path


# ------------------------------------------------------------- records


def _records(studio: Studio) -> dict[str, dict[str, Any]]:
    f = studio.packs_dir / PACKS_FILE
    if not f.exists():
        return {}
    data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save_records(studio: Studio, records: dict[str, dict[str, Any]]) -> None:
    studio.packs_dir.mkdir(parents=True, exist_ok=True)
    write_file(studio.packs_dir / PACKS_FILE, yaml.safe_dump(records, sort_keys=True, allow_unicode=True))


# ------------------------------------------------------------- the files


async def node_entries(cwd: Path, rev: str) -> list[tuple[str, str]]:
    """(file name, git file mode) of the node files at the root of a commit."""
    found = []
    for line in (await git("ls-tree", rev, cwd=cwd)).splitlines():
        meta, _, name = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob" and name.endswith(".py") and "/" not in name and NAME_RE.match(name[:-3]):
            found.append((name, parts[0]))
    return sorted(found)


async def check_files(
    studio: Studio, pack: str, cwd: Path, rev: str, entries: list[tuple[str, str]], paths: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """Validate each node file of a commit in the Studio's worker (with `paths` importable).

    Returns the Preview's files and `ok`.
    """
    files: list[dict[str, Any]] = []
    first_type_file: dict[str, str] = {}  # type -> file, within this pack
    for name, mode in entries:
        if mode == "120000":  # a symbolic link would load whatever it points to on the server
            files.append({"file": name, "code": "", "ok": False, "nodes": [], "problems": [{"message": "a symbolic link is not a node file", "line": None, "kind": "error"}]})
            continue
        stem = name[:-3]
        code = await git("cat-file", "blob", f"{rev}:{name}", cwd=cwd)
        report = await studio.validate(stem, code, key=f"packs/{pack}/{stem}", paths=paths)
        problems = problems_of(report)
        ok = bool(report.get("ok"))
        for node in report.get("nodes", []):
            first = first_type_file.setdefault(node["type"], name)
            if first != name:
                ok = False
                problems.append({"message": f"type {node['type']!r} is also defined by {first} in this pack", "line": None, "kind": "error"})
        nodes = [{"type": n["type"], "label": n["label"], "category": n["category"]} for n in report.get("nodes", [])]
        files.append({"file": name, "code": code, "ok": ok, "nodes": nodes, "problems": problems})
    return files, bool(files) and all(f["ok"] for f in files)


# ------------------------------------------------------------ package & requirements


def _problem_file(name: str, message: str) -> dict[str, Any]:
    """A Preview entry for what is not a node file but blocks the install (a link, the requirements…)."""
    return {"file": name, "code": "", "ok": False, "nodes": [], "problems": [{"message": message, "line": None, "kind": "error"}]}


async def links(cwd: Path, rev: str) -> list[str]:
    """The symbolic links anywhere in a commit: they could point at the server's files (a package, the
    requirements…). Root node files are left out: `check_files` reports them already."""
    found = []
    for line in (await git("ls-tree", "-r", rev, cwd=cwd)).splitlines():
        meta, _, name = line.partition("\t")
        node_file = "/" not in name and name.endswith(".py") and NAME_RE.match(name[:-3])
        if meta.split()[0] == "120000" and not node_file:
            found.append(name)
    return found


def _other_deps(studio: Studio, pack: str) -> list[Path]:
    """The dependency folders of the other packs, for this machine (constraints of a new install)."""
    out = []
    for other in studio.pack_names():
        folder = deps.deps_path(studio.packs_dir, other)
        if other != pack and deps.installed_hash(folder) is not None:
            out.append(folder)
    return out


def _imported_from(folder: Path) -> bool:
    """True when a module loaded in this process comes from `folder` (it cannot be replaced live)."""
    prefix = str(folder.resolve()) + os.sep
    for module in list(sys.modules.values()):
        file = getattr(module, "__file__", None)
        if isinstance(file, str) and os.path.abspath(file).startswith(prefix):
            return True
    return False


async def check_pack(
    studio: Studio,
    pack: str,
    repo: Path,
    tree: Path,
    rev: str,
    folder: Path,
    previous: list[str] | None,
    own: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Links, package and requirements of the commit `rev` of `repo`, checked out in `tree`.

    Requirements that differ from `previous` (None: nothing installed) are installed into `folder / "deps"`.
    Returns `requirements`, `package`, `requirements_changed`, `paths` (for the worker) and `problems`
    (Preview entries).
    """
    problems = [_problem_file(name, "a symbolic link is refused in a pack") for name in await links(repo, rev)]
    widgets, widget_problems = check_widgets(tree)
    problems += [_problem_file(name, message) for name, message in widget_problems]
    paths: list[str] = []
    package = None
    try:
        package = pack_package(tree, own)
    except ValueError as exc:
        problems.append(_problem_file("package", str(exc)))
    if package:
        paths.append(str(tree))
    req_file = tree / deps.REQUIREMENTS_FILE
    # a link is reported above and never read: it could be any file of the server
    reqs = deps.parse_requirements(req_file.read_text(encoding="utf-8")) if req_file.is_file() and not req_file.is_symlink() else []  # ValueError → 400
    changed = previous is None or deps.requirements_hash(reqs) != deps.requirements_hash(previous)
    if not reqs:
        changed = bool(previous)
    elif changed:
        try:
            await deps.install(reqs, folder / "deps", _other_deps(studio, pack))
            paths.append(str(folder / "deps"))
        except deps.DepsError as exc:
            problems.append(_problem_file(deps.REQUIREMENTS_FILE, f"dependencies: {exc}"))
    elif deps.installed_hash(deps.deps_path(studio.packs_dir, pack)) is not None:
        paths.append(str(deps.deps_path(studio.packs_dir, pack)))
    return {
        "requirements": reqs,
        "package": package,
        "requirements_changed": changed,
        "paths": paths + studio.extra_paths(skip=pack),
        "problems": problems,
        "widgets": widgets,
    }


def _load(studio: Studio, pack: str) -> None:
    if studio.deps_ready(pack):
        studio.load_pack(pack)
    else:
        studio._changed()


# ------------------------------------------------------------ install


async def preview_git(studio: Studio, store_dir: Path, url: str, ref: str | None) -> dict[str, Any]:
    """Clone the repository (depth 1) into a temporary folder and validate its node files.

    The Preview, plus `dir`: the folder holding the clone, which the install moves into nodes/packs/.
    """
    ref = (ref or "").strip() or None
    check_url(url, ref)
    pack = pack_name(url, _taken(studio))
    store_dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="pack-", dir=store_dir))
    try:
        clone = folder / "pack"
        await git("clone", "--depth", "1", *(["--branch", ref] if ref else []), "--", url, str(clone))
        commit = (await git("rev-parse", "HEAD", cwd=clone)).strip()
        entries = await node_entries(clone, commit)
        if not entries:
            raise HTTPException(422, "no node file: the repository needs a *.py file at its root that defines a node")
        extra = await check_pack(studio, pack, clone, clone, commit, folder, None)
        files, ok = await check_files(studio, pack, clone, commit, entries, extra["paths"])
        files += extra["problems"]
        ok = ok and not extra["problems"]
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {
        "requirements": extra["requirements"],
        "widgets": extra["widgets"],
        "package": extra["package"],
        "paths": extra["paths"],
        "kind": "git",
        "name": pack,
        "url": url,
        **({"ref": ref} if ref else {}),
        "commit": commit,
        "files": files,
        "ok": ok,
        "warning": WARNING_DEPS if extra["requirements"] else WARNING,
        "dir": str(folder),
    }


async def install_git(studio: Studio, data: dict[str, Any]) -> dict[str, Any]:
    """Move the previewed clone into nodes/packs/<pack>/, record it, load it."""
    pack, folder = data["name"], Path(data["dir"])
    clone = folder / "pack"
    try:
        if not data["ok"]:
            raise HTTPException(422, f"not installed: {first_error(problems_of_files(data['files']))}")
        if studio.pack_path(pack).exists():
            raise HTTPException(409, f"a pack named {pack!r} is already installed")
        entries = await node_entries(clone, data["commit"])
        paths = [p for p in data["paths"] if Path(p).exists()]
        files, ok = await check_files(studio, pack, clone, data["commit"], entries, paths)  # again: the project may have changed
        if not ok:
            raise HTTPException(409, f"not installed, the project changed since the preview: {first_error(problems_of_files(files))}")
        studio.packs_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(clone), str(studio.pack_path(pack)))
        _place_deps(studio, pack, folder / "deps", pending=False)
        records = _records(studio)
        records[pack] = {"url": data["url"], "ref": data.get("ref"), "commit": data["commit"], "installed": time.time()}
        _save_records(studio, records)
        _load(studio, pack)
        return {"pack": pack, "types": _types(studio, pack)}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _place_deps(studio: Studio, pack: str, source: Path, pending: bool) -> None:
    """Move a preview's installed requirements to the pack's folder (or beside it, until the next start)."""
    if not source.is_dir():
        return
    target = deps.deps_path(studio.packs_dir, pack)
    if pending:
        target = target.with_name(target.name + ".new")
    shutil.rmtree(target, ignore_errors=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(target))
    ignore_in_git(studio.root, f"nodes/packs/{deps.DEPS_DIR}/")


def problems_of_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [p for f in files for p in f["problems"]]


# ------------------------------------------------------------- update


async def preview_update(studio: Studio, store_dir: Path, pack: str) -> dict[str, Any]:
    """Fetch the pack's branch (depth 1) into its folder and validate the new files. Nothing is changed yet.

    The new commit is checked out in a temporary folder (a local clone of the pack), where its package and
    new requirements are; the Preview's `dir` holds it until the update or the token's expiry.
    """
    path = _existing_pack(studio, pack)
    record = _records(studio).get(pack, {})
    ref = record.get("ref")
    await git("fetch", "--depth", "1", "origin", ref or "HEAD", cwd=path)
    commit = (await git("rev-parse", "FETCH_HEAD", cwd=path)).strip()
    previous = (await git("rev-parse", "HEAD", cwd=path)).strip()
    entries = await node_entries(path, commit)
    if not entries:
        raise HTTPException(422, "no node file: the new version has no *.py file at its root that defines a node")
    store_dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="update-", dir=store_dir))
    try:
        tree = folder / "tree"
        tree.mkdir()
        # the new commit's files, written by a separate index: the pack's own index and HEAD stay as they are
        index = {"GIT_INDEX_FILE": str(folder / "index")}
        await git("read-tree", commit, cwd=path, env=index)
        await git("checkout-index", "-a", f"--prefix={tree}{os.sep}", cwd=path, env=index)
        try:
            installed: list[str] | None = studio.pack_requirements(pack)
        except ValueError:
            installed = None
        if installed and deps.installed_hash(deps.deps_path(studio.packs_dir, pack)) != deps.requirements_hash(installed):
            installed = None  # not installed for this machine: install the new ones
        extra = await check_pack(studio, pack, path, tree, commit, folder, installed, own=(path,))
        files, ok = await check_files(studio, pack, path, commit, entries, extra["paths"])
        files += extra["problems"]
        ok = ok and not extra["problems"]
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    restart = extra["requirements_changed"] and _imported_from(deps.deps_path(studio.packs_dir, pack))

    old_entries = await node_entries(path, previous)
    old_names = {name for name, _ in old_entries}
    new_by_name = {f["file"]: f for f in files}
    changed = []
    for name in sorted(old_names | set(new_by_name)):
        if name not in old_names or name not in new_by_name:
            changed.append(name)  # added or removed
        elif (await git("cat-file", "blob", f"{previous}:{name}", cwd=path)) != new_by_name[name]["code"]:
            changed.append(name)
    new_types = {n["type"] for f in files for n in f["nodes"]}
    removed_types = sorted(set(_types(studio, pack)) - new_types)
    return {
        "kind": "update",
        "name": pack,
        "url": record.get("url"),
        **({"ref": ref} if ref else {}),
        "commit": commit,
        "changed": changed,
        "removed_types": removed_types,
        "requirements": extra["requirements"],
        "widgets": extra["widgets"],
        "package": extra["package"],
        "requirements_changed": extra["requirements_changed"],
        "restart": restart,
        "paths": extra["paths"],
        "files": files,
        "ok": ok,
        "warning": WARNING_DEPS if extra["requirements"] else WARNING,
        "dir": str(folder),
    }


async def install_update(studio: Studio, data: dict[str, Any]) -> dict[str, Any]:
    """Reset the pack's working copy to the previewed commit and reload it."""
    pack, commit, folder = data["name"], data["commit"], Path(data["dir"])
    try:
        path = _existing_pack(studio, pack)
        if not data["ok"]:
            raise HTTPException(422, f"not installed: {first_error(problems_of_files(data['files']))}")
        entries = await node_entries(path, commit)
        paths = [p for p in data["paths"] if Path(p).exists()]
        files, ok = await check_files(studio, pack, path, commit, entries, paths)  # again: the project may have changed
        if not ok:
            raise HTTPException(409, f"not updated, the project changed since the preview: {first_error(problems_of_files(files))}")
        await git("reset", "--hard", commit, cwd=path)
        records = _records(studio)
        records[pack] = {**records.get(pack, {}), "commit": commit}
        _save_records(studio, records)
        restart = bool(data["requirements_changed"]) and _imported_from(deps.deps_path(studio.packs_dir, pack))
        if data["requirements_changed"]:
            if data["requirements"]:
                _place_deps(studio, pack, folder / "deps", pending=restart)
            elif not restart:
                shutil.rmtree(deps.deps_path(studio.packs_dir, pack), ignore_errors=True)
        if restart:  # the old packages stay loaded: the old nodes keep running until Wirefly restarts
            studio.deps_state[pack] = {"state": "restart", "error": None}
            studio._changed()
        else:
            studio.unload_pack(pack)
            _load(studio, pack)
        return {"pack": pack, "commit": commit, "types": _types(studio, pack), "restart": restart}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------------------------- remove & list


def remove_pack(studio: Studio, pack: str) -> bool:
    """Unload the pack's nodes, delete its folder, its dependencies and its record.

    True when some of its dependencies were imported: they stay in memory until Wirefly restarts.
    """
    path = _existing_pack(studio, pack)
    restart = _imported_from(deps.deps_root(studio.packs_dir) / pack)
    studio.unload_pack(pack)
    shutil.rmtree(path)
    shutil.rmtree(deps.deps_root(studio.packs_dir) / pack, ignore_errors=True)
    studio.deps_state.pop(pack, None)
    records = _records(studio)
    records.pop(pack, None)
    _save_records(studio, records)
    return restart


def list_packs(studio: Studio) -> list[dict[str, Any]]:
    records = _records(studio)
    out = []
    for pack in studio.pack_names():
        record = records.get(pack, {})
        prefix = f"packs/{pack}/"
        problems = {
            f"{key[len(prefix):]}.py": found
            for key, found in studio.problems.items()
            if key.startswith(prefix) and found
        }
        out.append(
            {
                "pack": pack,
                "url": record.get("url"),
                "ref": record.get("ref"),
                "commit": record.get("commit"),
                "installed": record.get("installed"),
                "files": [f"{stem}.py" for stem in studio.pack_files(pack)],
                "types": _types(studio, pack),
                "problems": problems,
                "requirements": _requirements_or_none(studio, pack),
                "deps": studio.deps_state.get(pack, {}).get("state", "none"),
                "deps_error": studio.deps_state.get(pack, {}).get("error"),
            }
        )
    return out


def _requirements_or_none(studio: Studio, pack: str) -> list[str]:
    try:
        return studio.pack_requirements(pack)
    except (ValueError, OSError):
        return []


def discard(data: Any) -> None:
    """Delete the folder of a preview that expired or was dropped."""
    if isinstance(data, dict) and data.get("dir"):
        shutil.rmtree(data["dir"], ignore_errors=True)
