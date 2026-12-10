"""Packs: nodes installed from a git repository, kept as a working copy in nodes/packs/<pack>/.

Git runs through `asyncio.create_subprocess_exec` with an argument list (never a shell), `--` before the
URL, `GIT_TERMINAL_PROMPT=0` (it never waits for a password) and a 60 s timeout. A pack says what it is in
its manifest, `wirefly-pack.toml` (see manifest.py): its name, version, licence, the Wirefly it needs, its
node files, its Python package and dependencies. The node files are read from git objects (`git cat-file`),
so what the user sees in a preview is what is installed, and a symbolic link is refused.

A preview runs every check (checks.py) and shows them all, passed or failed. The dependencies are installed
into a folder of the preview first (so the files are validated with them), then moved to
nodes/packs/.deps/<pack>/<tag>/.

Records of the installed packs (URL, ref, commit, installed time) are in nodes/packs/packs.yaml.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml
from fastapi import HTTPException

from ..project import ignore_in_git, write_file
from .. import __version__
from ..studio.service import NAME_RE, Studio, check_package
from . import deps
from .checks import Checks, summary
from .manifest import MANIFEST_FILE, PLATFORM_NAMES, Manifest, ManifestError, describe, read_manifest, this_platform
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


async def root_files(cwd: Path, rev: str) -> dict[str, str]:
    """file name -> git file mode, for the files at the root of a commit."""
    found = {}
    for line in (await git("ls-tree", rev, cwd=cwd)).splitlines():
        meta, _, name = line.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            found[name] = parts[0]
    return found


async def node_entries(cwd: Path, rev: str, listed: list[str] | None = None) -> list[tuple[str, str]]:
    """(file name, git file mode) of the node files of a commit: the `listed` ones that exist, or (None)
    every `*.py` at its root named like a node file (what a commit without a manifest held, for the
    changed files of an update)."""
    root = await root_files(cwd, rev)
    if listed is not None:
        return [(name, root[name]) for name in listed if name in root]
    return sorted((name, mode) for name, mode in root.items() if name.endswith(".py") and NAME_RE.match(name[:-3]))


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


async def links(cwd: Path, rev: str, node_files: set[str]) -> list[str]:
    """The symbolic links anywhere in a commit: they could point at the server's files (a package, the
    manifest…). Listed node files are left out: the nodes check reports them."""
    found = []
    for line in (await git("ls-tree", "-r", rev, cwd=cwd)).splitlines():
        meta, _, name = line.partition("\t")
        if meta.split()[0] == "120000" and name not in node_files:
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


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _problem_lines(problems: list[dict[str, Any]]) -> list[str]:
    return [f"line {p['line']}: {p['message']}" if p.get("line") else p["message"] for p in problems]


async def inspect(
    studio: Studio,
    repo: Path,
    tree: Path,
    rev: str,
    folder: Path,
    previous: list[str] | None,
    own: tuple[Path, ...] = (),
    installed: str | None = None,
) -> dict[str, Any]:
    """Every check of the commit `rev` of `repo`, checked out in `tree` (`installed`: the pack's name, for
    an update).

    Requirements that differ from `previous` (None: nothing installed) are installed into `folder / "deps"`.
    Returns `manifest` (None when refused), `name`, `checks`, `summary`, `ok`, `files` (the node files, with
    their code and problems), `requirements`, `package`, `requirements_changed`, `paths` (for the worker)
    and `widgets`.
    """
    checks = Checks()
    manifest: Manifest | None = None
    try:
        manifest = read_manifest(tree)
        checks.add("manifest", f"Manifest {MANIFEST_FILE}", "ok", f"{manifest.pack.name} {manifest.pack.version} · {manifest.pack.license}")
    except ManifestError as exc:
        checks.add("manifest", f"Manifest {MANIFEST_FILE}", "error", _problem_lines(exc.problems))

    name = manifest.pack.name if manifest else installed
    if manifest is None:
        for id_, label in (("name", "Name"), ("wirefly", "Runs on this Wirefly"), ("platform", "Runs on this computer"), ("nodes", "Node files")):
            checks.skip(id_, label)
    else:
        n = manifest.pack.name
        if installed is not None:
            if n != installed:
                checks.add("name", f'Name "{n}"', "error", f"the pack is now named {n!r}, it was {installed!r}: remove it and install it again")
            else:
                checks.add("name", f'Name "{n}"', "ok", "the installed pack's name")
        elif n in (BUILTIN, LEGACY_BUILTIN):
            checks.add("name", f'Name "{n}" is free', "error", f"{n!r} is reserved for Wirefly's own widgets")
        elif n in _taken(studio):
            checks.add("name", f'Name "{n}" is free', "error", f"a pack named {n!r} is already installed")
        else:
            checks.add("name", f'Name "{n}" is free', "ok")
        wf = "ok" if manifest.runs_on_this_wirefly() else "error"
        checks.add("wirefly", "Runs on this Wirefly", wf, f"needs {manifest.pack.wirefly}, this is {__version__}")
        here = PLATFORM_NAMES[this_platform()]
        if manifest.runs_here():
            checks.add("platform", f"Runs on {here}", "ok", ", ".join(PLATFORM_NAMES[p] for p in manifest.pack.platforms))
        else:
            checks.add("platform", f"Runs on {here}", "error", f"made for {', '.join(PLATFORM_NAMES[p] for p in manifest.pack.platforms)} only")

    listed = list(manifest.nodes.files) if manifest else []
    found_links = await links(repo, rev, set(listed))
    checks.add("links", "No symbolic links", "error" if found_links else "ok", [f"{f} is a symbolic link" for f in found_links])

    # ---- package and dependencies first: the node files are validated with them
    paths: list[str] = []
    package = manifest.python.package if manifest else None
    if package:
        try:
            check_package(tree, package, own)
            checks.add("package", f"Python package {package}", "ok")
            paths.append(str(tree))
        except ValueError as exc:
            checks.add("package", f"Python package {package}", "error", str(exc))

    reqs = list(manifest.python.requires) if manifest else []
    changed = previous is None or deps.requirements_hash(reqs) != deps.requirements_hash(previous)
    if not reqs:
        changed = bool(previous)
    legacy = (tree / "requirements.txt").exists()
    if manifest is not None and (reqs or legacy):
        label = f"Python dependencies ({len(reqs)})"
        notes = ["requirements.txt is ignored: list the packages in [python].requires"] if legacy else []
        if not reqs:
            checks.add("requires", label, "warning", notes)
        elif changed:
            try:
                await deps.install(reqs, folder / "deps", _other_deps(studio, name or ""))
                paths.append(str(folder / "deps"))
                checks.add("requires", label, "warning" if notes else "ok", ["installed in the preview", *notes])
            except deps.DepsError as exc:
                checks.add("requires", label, "error", [f"not installed: {exc}", *notes])
        else:
            if name and deps.installed_hash(deps.deps_path(studio.packs_dir, name)) is not None:
                paths.append(str(deps.deps_path(studio.packs_dir, name)))
            checks.add("requires", label, "warning" if notes else "ok", ["unchanged, already installed", *notes])

    # ---- node files
    files: list[dict[str, Any]] = []
    if manifest is not None:
        entries = await node_entries(repo, rev, listed)
        missing = [f for f in listed if f not in dict(entries)]
        files, files_ok = await check_files(studio, name or "", repo, rev, entries, paths + studio.extra_paths(skip=name))
        root = await root_files(repo, rev)
        unlisted = sorted(f for f in root if f.endswith(".py") and NAME_RE.match(f[:-3]) and f not in listed)
        nodes = sum(len(f["nodes"]) for f in files)
        lines = [f"{f} is listed but missing" for f in missing]
        for f in files:
            if not f["ok"]:  # every error of the file, not just the first: fixing one at a time is slow
                errors = [p for p in f["problems"] if p.get("kind", "error") == "error"]
                lines += [f"{f['file']}: {line}" for line in (_problem_lines(errors) or ["refused"])]
        warn = [f"{f} is not in [nodes].files: not loaded" for f in unlisted]
        state = "error" if missing or not files_ok else ("warning" if warn else "ok")
        checks.add("nodes", f"Node files ({_plural(len(entries), 'file')}, {_plural(nodes, 'node')})", state, lines + warn)

    widgets, widget_problems = check_widgets(tree)
    if widgets or widget_problems:
        checks.add("widgets", f"Widgets ({len(widgets)})", "error" if widget_problems else "ok", [f"{p}: {m}" for p, m in widget_problems])

    described = describe(manifest) if manifest else None
    if described and described["system"]:
        lines = []
        for need in described["system"]:
            where = "found" if need["found"] else ("missing" if need["found"] is False else "install it yourself")
            how = f" — {need['command']}" if need["found"] is not True and need["command"] else ""
            lines.append(f"{need['name']} ({need['why']}): {where}{how}")
        missing_any = any(need["found"] is False for need in described["system"])
        checks.add("system", "Needs on this computer", "warning" if missing_any else "ok", lines)

    if manifest is not None and manifest.examples and manifest.examples.flows:
        bad = [f for f in manifest.examples.flows if (tree / f).is_symlink() or not (tree / f).is_file()]
        checks.add("examples", f"Example flows ({len(manifest.examples.flows)})", "error" if bad else "ok", [f"{f} is missing" for f in bad])
    if manifest is not None and manifest.tests:
        t = tree / manifest.tests.flows
        ok = t.is_dir() and not t.is_symlink() and (t / "wirefly.yaml").is_file()
        checks.add("tests", "Test flows", "ok" if ok else "error", manifest.tests.flows if ok else f"{manifest.tests.flows}/wirefly.yaml is missing")

    items = checks.items()
    return {
        "manifest": described,
        "name": name,
        "checks": items,
        "summary": summary(items),
        "ok": checks.ok,
        "files": files,
        "requirements": reqs,
        "package": package,
        "requirements_changed": changed,
        "paths": paths + studio.extra_paths(skip=name),
        "widgets": widgets,
    }


def _load(studio: Studio, pack: str) -> None:
    studio.try_load_pack(pack)


# ------------------------------------------------------------ install


async def preview_git(studio: Studio, store_dir: Path, url: str, ref: str | None) -> dict[str, Any]:
    """Clone the repository (depth 1) into a temporary folder and run every check.

    The Preview, plus `dir`: the folder holding the clone, which the install moves into nodes/packs/.
    """
    ref = (ref or "").strip() or None
    check_url(url, ref)
    store_dir.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="pack-", dir=store_dir))
    try:
        clone = folder / "pack"
        await git("clone", "--depth", "1", *(["--branch", ref] if ref else []), "--", url, str(clone))
        commit = (await git("rev-parse", "HEAD", cwd=clone)).strip()
        found = await inspect(studio, clone, clone, commit, folder, None)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {
        **_shown(found),
        "paths": found["paths"],
        "kind": "git",
        "name": found["name"],
        "url": url,
        **({"ref": ref} if ref else {}),
        "commit": commit,
        "warning": WARNING_DEPS if found["requirements"] else WARNING,
        "dir": str(folder),
    }


def _shown(found: dict[str, Any]) -> dict[str, Any]:
    """What a preview shows of `inspect`'s answer."""
    keys = ("manifest", "checks", "summary", "ok", "files", "requirements", "package", "widgets")
    return {k: found[k] for k in keys}


async def install_git(studio: Studio, data: dict[str, Any]) -> dict[str, Any]:
    """Move the previewed clone into nodes/packs/<pack>/, record it, load it."""
    pack, folder = data["name"], Path(data["dir"])
    clone = folder / "pack"
    try:
        if not data["ok"]:
            raise HTTPException(422, f"not installed: {_first_failed(data)}")
        if studio.pack_path(pack).exists():
            raise HTTPException(409, f"a pack named {pack!r} is already installed")
        entries = await node_entries(clone, data["commit"], data["manifest"]["nodes"]["files"])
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


def _first_failed(data: dict[str, Any]) -> str:
    for c in data.get("checks", []):
        if c["state"] == "error":
            return f"{c['label']}: {c['detail'].splitlines()[0] if c['detail'] else 'failed'}"
    return "a check failed"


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
    """Fetch the pack's branch (depth 1) into its folder and run every check. Nothing is changed yet.

    The new commit is checked out in a temporary folder (a local clone of the pack), where its package and
    new requirements are; the Preview's `dir` holds it until the update or the token's expiry.
    """
    path = _existing_pack(studio, pack)
    record = _records(studio).get(pack, {})
    ref = record.get("ref")
    await git("fetch", "--depth", "1", "origin", ref or "HEAD", cwd=path)
    commit = (await git("rev-parse", "FETCH_HEAD", cwd=path)).strip()
    previous = (await git("rev-parse", "HEAD", cwd=path)).strip()
    try:
        before: Manifest | None = studio.pack_manifest(pack)
    except ManifestError:
        before = None  # installed before manifests, or broken: the update brings one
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
        found = await inspect(studio, path, tree, commit, folder, installed, own=(path,), installed=pack)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    restart = found["requirements_changed"] and _imported_from(deps.deps_path(studio.packs_dir, pack))

    old_entries = await node_entries(path, previous, list(before.nodes.files) if before else None)
    old_names = {name for name, _ in old_entries}
    new_by_name = {f["file"]: f for f in found["files"]}
    changed = []
    for name in sorted(old_names | set(new_by_name)):
        if name not in old_names or name not in new_by_name:
            changed.append(name)  # added or removed
        elif (await git("cat-file", "blob", f"{previous}:{name}", cwd=path)) != new_by_name[name]["code"]:
            changed.append(name)
    new_types = {n["type"] for f in found["files"] for n in f["nodes"]}
    removed_types = sorted(set(_types(studio, pack)) - new_types)
    return {
        **_shown(found),
        "kind": "update",
        "name": pack,
        "url": record.get("url"),
        **({"ref": ref} if ref else {}),
        "commit": commit,
        "previous": {"version": before.pack.version, "license": before.pack.license} if before else None,
        "changed": changed,
        "removed_types": removed_types,
        "requirements_changed": found["requirements_changed"],
        "restart": restart,
        "paths": found["paths"],
        "warning": WARNING_DEPS if found["requirements"] else WARNING,
        "dir": str(folder),
    }


async def install_update(studio: Studio, data: dict[str, Any]) -> dict[str, Any]:
    """Reset the pack's working copy to the previewed commit and reload it."""
    pack, commit, folder = data["name"], data["commit"], Path(data["dir"])
    try:
        path = _existing_pack(studio, pack)
        if not data["ok"]:
            raise HTTPException(422, f"not installed: {_first_failed(data)}")
        entries = await node_entries(path, commit, data["manifest"]["nodes"]["files"])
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
    studio.blocked.pop(pack, None)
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
        try:
            manifest: dict[str, Any] | None = describe(studio.pack_manifest(pack))
        except ManifestError:
            manifest = None
        out.append(
            {
                "pack": pack,
                "manifest": manifest,
                "blocked": studio.blocked.get(pack),
                "url": record.get("url"),
                "ref": None if record.get("ref") is None else str(record["ref"]),
                "commit": str(record.get("commit") or ""),  # text, even when YAML read a commit of digits as a number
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
