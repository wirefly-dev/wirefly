"""Node Studio service: project nodes on disk, isolated validation/test runs,
test cases (+ generated pytest file) and export as a pip plugin.

Project layout:
    nodes/
      my_node.py               the node (one or more Node classes)
      my_node.tests.yaml       saved test cases
      tests/test_my_node.py    generated pytest file (replays the YAML cases)
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import keyword
import logging
import os
import signal
import subprocess
import sys
import types
import zipfile
from pathlib import Path
from typing import Any

import yaml

from ..events import EventBus
from .. import __version__
from ..names import NAME_RE, PACK_NAME_RE, PACKAGE_RE
from ..palette.manifest import MANIFEST_FILE, PLATFORM_NAMES, Manifest, ManifestError, read_manifest, this_platform
from ..palette import deps
from ..project import write_file
from ..registry import Registry
from .worker import node_classes, typed
from ..widgets import html_widget_of

log = logging.getLogger("wirefly.studio")

DEFAULT_TIMEOUT = 10.0
MODULE_PREFIX = "wirefly_project_nodes"
PACKS_MODULE_PREFIX = "wirefly_project.packs"


def _module_name(key: str) -> str:
    """The module name of a loaded file: a project node `name`, or a pack file `packs/<pack>/<file>`."""
    if key.startswith("packs/"):
        return f"{PACKS_MODULE_PREFIX}.{key.removeprefix('packs/').replace('/', '.')}"
    return f"{MODULE_PREFIX}.{key}"


class StudioError(ValueError):
    pass




def check_package(root: Path, name: str, own: tuple[Path, ...] = ()) -> None:
    """The package `name` that a pack's manifest names: a root folder with `__init__.py`, alone.

    ValueError when it is missing, when another root folder is a package too (the pack's root goes on
    sys.path: it would be importable as well), or when the name is already importable from somewhere else
    than `root` or `own` (the installed copy of the same pack, during an update): it would shadow, or be
    shadowed.
    """
    if not PACKAGE_RE.match(name) or keyword.iskeyword(name):
        raise ValueError(f"package {name!r}: lowercase letters, digits and _, starting with a letter")
    folder = root / name
    if folder.is_symlink() or not folder.is_dir() or not (folder / "__init__.py").is_file():
        raise ValueError(f"the folder {name}/ with an __init__.py is missing")
    others = sorted(p.name for p in root.iterdir() if p.name != name and p.is_dir() and not p.is_symlink() and (p / "__init__.py").is_file())
    if others:
        raise ValueError(f"{', '.join(f'{o}/' for o in others)} {'is a Python package' if len(others) == 1 else 'are Python packages'} too: a pack ships one, the one named in [python].package")
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        spec = None
    if spec is not None:
        origin = Path(spec.origin or next(iter(spec.submodule_search_locations or []), "")).resolve()
        if not any(origin.is_relative_to(r.resolve()) for r in (root, *own)):
            raise ValueError(f"package {name!r} would clash with the module {name!r} already installed: rename it")


def check_name(name: str) -> str:
    if not NAME_RE.match(name) or keyword.iskeyword(name):
        raise StudioError(
            "node file name: lowercase letters, digits and _ (e.g. my_node), starting with a letter, not a Python keyword"
        )
    return name


# ------------------------------------------------------------- the worker


WORKER_FLAG = "--studio-worker"


def worker_command() -> list[str]:
    """How to start the worker: `python -m …`, or the frozen desktop binary with a flag."""
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_FLAG]
    return [sys.executable, "-m", "wirefly.studio.worker"]


def _own_group() -> dict[str, Any]:
    """Start the worker as the head of its own process group, so that it can be stopped with its children."""
    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}


async def _stop_tree(proc: asyncio.subprocess.Process) -> None:
    """Stop the worker and every process it started (node code may start its own), then reap it.

    POSIX: the whole process group, even once the worker itself is gone. Windows: the worker's tree
    (`taskkill /T`), which needs the worker still running. A child that leaves the group on purpose
    (setsid, a detached process) is out of reach: Node Studio isolates against mistakes, it is no sandbox.
    """
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif proc.returncode is None:
        with contextlib.suppress(OSError):
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/F", "/T", "/PID", str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()


async def call_worker(request: dict[str, Any], timeout: float = DEFAULT_TIMEOUT, cwd: Path | None = None) -> dict[str, Any]:
    """Run the isolated worker; kill it if it exceeds `timeout` seconds."""
    proc = await asyncio.create_subprocess_exec(
        *worker_command(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        **_own_group(),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(json.dumps(request).encode()), timeout)
    except BaseException as exc:
        # timeout, or the request was cancelled (server stopping): never leave a worker or its children running
        await asyncio.shield(_stop_tree(proc))
        if not isinstance(exc, TimeoutError):
            raise
        return {
            "ok": False,
            "timeout": True,
            "problems": [{"message": f"stopped after {timeout:g}s — infinite loop or blocking call?", "line": None, "column": None, "kind": "error"}],
            "events": [],
            "logs": [],
        }
    await _stop_tree(proc)  # the worker is done: whatever it left running in the background goes too
    if proc.returncode != 0 or not out:
        text = err.decode(errors="replace").strip().splitlines()
        return {
            "ok": False,
            "problems": [{"message": f"worker crashed: {text[-1] if text else proc.returncode}", "line": None, "column": None, "kind": "error"}],
            "events": [],
            "logs": [],
        }
    try:
        return json.loads(out)
    except ValueError:
        return {
            "ok": False,
            "problems": [{"message": "worker crashed: unreadable report", "line": None, "column": None, "kind": "error"}],
            "events": [],
            "logs": [],
        }


# ------------------------------------------------------------- the service


class Studio:
    def __init__(self, project_root: Path, registry: Registry, bus: EventBus) -> None:
        self.dir = project_root / "nodes"
        self.packs_dir = self.dir / "packs"
        self.root = project_root
        self.registry = registry
        self.bus = bus
        # file name -> node types it registered (to unregister on reload/delete)
        self.loaded: dict[str, list[str]] = {}
        self.problems: dict[str, list[dict[str, Any]]] = {}
        # pack -> {"state": none | installed | installing | failed | restart, "error": str | None}
        self.deps_state: dict[str, dict[str, Any]] = {}
        self._packages: dict[str, str] = {}  # pack -> the package it loaded (forgotten on unload)
        self.blocked: dict[str, str] = {}  # pack -> why it is not loaded (its manifest, its Wirefly version…)

    # ---- files

    def path(self, name: str) -> Path:
        return self.dir / f"{check_name(name)}.py"

    def cases_path(self, name: str) -> Path:
        return self.dir / f"{check_name(name)}.tests.yaml"

    def names(self) -> list[str]:
        if not self.dir.exists():
            return []
        return sorted(p.stem for p in self.dir.glob("*.py") if NAME_RE.match(p.stem))

    def read(self, name: str) -> str:
        p = self.path(name)
        if not p.exists():
            raise FileNotFoundError(name)
        return p.read_text(encoding="utf-8")

    def list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": n,
                "types": self.loaded.get(n, []),
                "ok": n in self.loaded and not any(p["kind"] == "error" for p in self.problems.get(n, [])),
                "problems": self.problems.get(n, []),
                "cases": len(self.load_cases(n)),
            }
            for n in self.names()
        ]

    # ---- validation & runs (isolated)

    async def validate(self, name: str, code: str, key: str | None = None, paths: list[str] | None = None) -> dict[str, Any]:
        req = {"action": "describe", "code": code, "filename": f"{check_name(name)}.py", "paths": self.extra_paths() if paths is None else paths}
        report = await call_worker(req, cwd=self.root)
        # a project node must not shadow a built-in or a plugin node
        for desc in report.get("nodes", []):
            src = self.registry.source(desc["type"])
            if src in ("builtin", "plugin"):
                report["ok"] = False
                report.setdefault("problems", []).append(
                    {"message": f"type {desc['type']!r} is already used by a {src} node — pick another `type`", "line": None, "column": None, "kind": "error"}
                )
            for other, types in self.loaded.items():
                if other != (key or name) and desc["type"] in types:
                    report["ok"] = False
                    report.setdefault("problems", []).append(
                        {"message": f"type {desc['type']!r} is already defined in nodes/{other}.py", "line": None, "column": None, "kind": "error"}
                    )
        return report

    async def run(self, name: str, code: str, type_: str | None, config: dict[str, Any], steps: list[dict[str, Any]], timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
        req = {"action": "run", "code": code, "filename": f"{check_name(name)}.py", "type": type_, "config": config, "steps": steps, "paths": self.extra_paths()}
        return await call_worker(req, timeout=timeout, cwd=self.root)

    # ---- save / delete / hot reload

    async def save(self, name: str, code: str) -> dict[str, Any]:
        """Always write the file (never lose work); register the node only if it is valid."""
        report = await self.validate(name, code)
        self.dir.mkdir(parents=True, exist_ok=True)
        write_file(self.path(name), code)
        self.problems[name] = report.get("problems", [])
        if report.get("ok"):
            try:
                self._load(name)
            except Exception as exc:  # noqa: BLE001 - validated in the worker, but stay defensive
                report["ok"] = False
                self.problems[name] = [{"message": f"{type(exc).__name__}: {exc}", "line": None, "column": None, "kind": "error"}]
        else:
            self._unload(name)
        self._changed()
        return report

    def delete(self, name: str) -> None:
        self._unload(name)
        for p in (self.path(name), self.cases_path(name), self.dir / "tests" / f"test_{name}.py"):
            p.unlink(missing_ok=True)
        self.problems.pop(name, None)
        self._retry_failed()  # a file blocked by a type clash with this one may load now
        self._changed()

    def load_all(self) -> None:
        """Load every project node at startup (broken files are reported, not fatal), then the packs."""
        for name in self.names():
            try:
                self._load(name)
                self.problems[name] = []
            except Exception as exc:  # noqa: BLE001
                log.warning("project node nodes/%s.py failed to load: %s", name, exc)
                self.problems[name] = [{"message": f"{type(exc).__name__}: {exc}", "line": None, "column": None, "kind": "error"}]
        self.load_packs()

    # ---- packs: git working copies in nodes/packs/<pack>/ (see palette/)

    def pack_path(self, pack: str) -> Path:
        if not PACK_NAME_RE.match(pack):
            raise StudioError("pack name: lowercase letters, digits, - and _ (e.g. my-pack), starting with a letter")
        return self.packs_dir / pack

    def pack_names(self) -> list[str]:
        if not self.packs_dir.is_dir():
            return []
        return sorted(p.name for p in self.packs_dir.iterdir() if p.is_dir() and PACK_NAME_RE.match(p.name))

    def pack_manifest(self, pack: str) -> Manifest:
        """The installed pack's manifest. ManifestError (a ValueError) when missing or refused."""
        return read_manifest(self.pack_path(pack))

    def pack_problem(self, pack: str) -> str | None:
        """Why the installed pack cannot be loaded here, or None."""
        try:
            m = self.pack_manifest(pack)
        except ManifestError as exc:
            if not (self.pack_path(pack) / MANIFEST_FILE).exists():
                return f"made for an older Wirefly (no {MANIFEST_FILE}): update it"
            return f"{MANIFEST_FILE}: {exc}"
        if m.pack.name != pack:
            return f"its manifest names it {m.pack.name!r}: remove it and install it again"
        if not m.runs_on_this_wirefly():
            return f"needs Wirefly {m.pack.wirefly}, this is {__version__}"
        if not m.runs_here():
            return f"does not run on {PLATFORM_NAMES[this_platform()]}"
        return None

    def pack_files(self, pack: str) -> list[str]:
        """The node files of a pack (stems): those its manifest lists ([] when it has no valid manifest)."""
        try:
            return [f[:-3] for f in self.pack_manifest(pack).nodes.files]
        except (ManifestError, StudioError):
            return []

    def pack_of(self, type_: str) -> str | None:
        return self.registry.pack(type_)

    def pack_requirements(self, pack: str) -> list[str]:
        """The installed pack's Python dependencies (its manifest's [python].requires). ValueError when it
        has no valid manifest."""
        return list(self.pack_manifest(pack).python.requires)

    def pack_package_name(self, pack: str, root: Path | None = None) -> str | None:
        try:
            return read_manifest(root or self.pack_path(pack)).python.package
        except ManifestError:
            return None

    def pack_paths(self, pack: str, root: Path | None = None) -> list[Path]:
        """What a pack needs on sys.path: its root if it ships a package, its dependencies if installed here."""
        root = root or self.pack_path(pack)
        out = []
        if self.pack_package_name(pack, root):
            out.append(root)
        folder = deps.deps_path(self.packs_dir, pack)
        if deps.installed_hash(folder) is not None:
            out.append(folder)
        return out

    def extra_paths(self, skip: str | None = None) -> list[str]:
        """Every installed pack's paths (but `skip`'s), for the worker."""
        out: list[str] = []
        for pack in self.pack_names():
            if pack != skip:
                out += [str(p) for p in self.pack_paths(pack) if str(p) not in out]
        return out

    def deps_ready(self, pack: str) -> bool:
        """Check the pack's requirements against what is installed for this machine; set its deps_state."""
        try:
            reqs = self.pack_requirements(pack)
        except (ValueError, OSError) as exc:
            self._waiting(pack, "failed", str(exc))
            return False
        if not reqs:
            self.deps_state[pack] = {"state": "none", "error": None}
            return True
        if deps.installed_hash(deps.deps_path(self.packs_dir, pack)) != deps.requirements_hash(reqs):
            self._waiting(pack, "installing", None)
            return False
        self.deps_state[pack] = {"state": "installed", "error": None}
        return True

    def _waiting(self, pack: str, state: str, error: str | None) -> None:
        """The pack's files are not loaded: each says why."""
        self.deps_state[pack] = {"state": state, "error": error}
        message = "installing dependencies…" if state == "installing" else f"dependencies: {error}"
        kind = "warning" if state == "installing" else "error"
        for stem in self.pack_files(pack):
            self.problems[f"packs/{pack}/{stem}"] = [{"message": message, "line": None, "column": None, "kind": kind}]

    def load_packs(self) -> None:
        for pack in self.pack_names():
            self.try_load_pack(pack)

    def try_load_pack(self, pack: str) -> bool:
        """Load the pack if its manifest allows it here and its dependencies are installed. True if loaded."""
        problem = self.pack_problem(pack)
        if problem is not None:
            self.blocked[pack] = problem
            self.deps_state.pop(pack, None)
            self._changed()
            return False
        self.blocked.pop(pack, None)
        if not self.deps_ready(pack):
            self._changed()
            return False
        self.load_pack(pack)
        return True

    def load_pack(self, pack: str) -> None:
        """Load every node file of a pack (broken ones are reported, not fatal)."""
        for path in self.pack_paths(pack):  # appended: Wirefly's own packages always win
            if str(path) not in sys.path:
                sys.path.append(str(path))
        if package := self.pack_package_name(pack):
            self._packages[pack] = package
        for stem in self.pack_files(pack):
            key = f"packs/{pack}/{stem}"
            try:
                self._load_file(key, self.pack_path(pack) / f"{stem}.py", "pack", pack)
                self.problems[key] = []
            except Exception as exc:  # noqa: BLE001 - validated in the worker, but stay defensive
                log.warning("pack node nodes/%s failed to load: %s", key, exc)
                self.problems[key] = [{"message": f"{type(exc).__name__}: {exc}", "line": None, "column": None, "kind": "error"}]
        self._changed()

    def unload_pack(self, pack: str) -> None:
        """Unregister the nodes of a pack (its files stay on disk)."""
        prefix = f"packs/{pack}/"
        for key in [k for k in {*self.loaded, *self.problems} if k.startswith(prefix)]:
            self._unload(key)
            self.problems.pop(key, None)
        if package := self._packages.pop(pack, None):  # pure Python: the next load reads the new code
            for name in [m for m in sys.modules if m == package or m.startswith(f"{package}.")]:
                sys.modules.pop(name, None)
        self._changed()

    def _retry_failed(self) -> None:
        for other in self.names():
            if other not in self.loaded:
                try:
                    self._load(other)
                    self.problems[other] = []
                except Exception:  # noqa: BLE001 - still broken: keep its problems
                    pass

    def _load(self, name: str) -> None:
        self._load_file(name, self.path(name), "project")

    def _load_file(self, key: str, path: Path, source: str, pack: str | None = None) -> None:
        """Load one node file under `key` (a project node's name, or `packs/<pack>/<file>`)."""
        mod_name = _module_name(key)
        # compile + exec ourselves: no __pycache__ in the user's project, tracebacks point at the file
        module = types.ModuleType(mod_name)
        module.__file__ = str(path)
        sys.modules[mod_name] = module
        try:
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), module.__dict__)  # noqa: S102
        except BaseException:
            sys.modules.pop(mod_name, None)
            raise
        classes = typed(node_classes(module))
        if not classes:
            raise ValueError("no Node subclass found (with a `type`)")
        clash = [c.type for c in classes if self.registry.source(c.type) in ("builtin", "plugin")]
        if clash:
            raise ValueError(f"type(s) {clash} already used by built-in or plugin nodes")
        for other, types_ in self.loaded.items():
            dup = [c.type for c in classes if c.type in types_]
            if other != key and dup:
                raise ValueError(f"type(s) {dup} already defined in nodes/{other}.py")
        self._unload(key)
        for cls in classes:
            self.registry.register(cls, source, pack)
        self.loaded[key] = [c.type for c in classes]

    def _unload(self, key: str) -> None:
        for t in self.loaded.pop(key, []):
            if self.registry.source(t) in ("project", "pack"):
                self.registry.unregister(t)
        sys.modules.pop(_module_name(key), None)

    def _changed(self) -> None:
        self.bus.emit({"t": "catalog"})

    # ---- test cases

    def load_cases(self, name: str) -> list[dict[str, Any]]:
        p = self.cases_path(name)
        if not p.exists():
            return []
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            log.warning("nodes/%s.tests.yaml is not valid YAML", name)
            return []
        cases = data.get("cases") if isinstance(data, dict) else None
        return [c for c in cases if isinstance(c, dict)] if isinstance(cases, list) else []

    def save_cases(self, name: str, cases: list[dict[str, Any]]) -> Path | None:
        if not self.path(name).exists():
            raise FileNotFoundError(name)  # no orphan cases for a node that doesn't exist
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self.cases_path(name)
        if not cases:
            p.unlink(missing_ok=True)
            (self.dir / "tests" / f"test_{name}.py").unlink(missing_ok=True)
            return None
        write_file(p, yaml.safe_dump({"cases": cases}, sort_keys=False, allow_unicode=True))
        return self.write_pytest(name)

    def write_pytest(self, name: str) -> Path:
        tests = self.dir / "tests"
        tests.mkdir(parents=True, exist_ok=True)
        target = tests / f"test_{name}.py"
        write_file(target, PYTEST_TEMPLATE.format(name=name))
        return target

    async def run_cases(self, name: str, code: str | None = None) -> list[dict[str, Any]]:
        code = code if code is not None else self.read(name)
        results = []
        for case in self.load_cases(name):
            report = await self.run(name, code, case.get("type"), case.get("config") or {}, case.get("steps") or [])
            actual = outcome(report)
            expected = case.get("expect") or {"outputs": [], "errors": []}
            results.append({"name": case.get("name", "?"), "passed": actual == normalize(expected), "expected": normalize(expected), "actual": actual})
        return results

    # ---- export

    def export_plugin(self, name: str) -> bytes:
        """A pip-installable package (zip) containing the node and its tests."""
        code = self.read(name)
        pkg = f"wirefly_{name}"
        dist = pkg.replace("_", "-")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            root = f"{dist}/"
            z.writestr(root + "pyproject.toml", PYPROJECT_TEMPLATE.format(dist=dist, pkg=pkg, name=name))
            z.writestr(root + f"src/{pkg}/__init__.py", PLUGIN_INIT_TEMPLATE.format(name=name))
            z.writestr(root + f"src/{pkg}/{name}.py", code)
            cases = self.cases_path(name)
            if cases.exists():
                z.writestr(root + f"src/{pkg}/{name}.tests.yaml", cases.read_text(encoding="utf-8"))
                z.writestr(root + f"tests/test_{name}.py", PLUGIN_TEST_TEMPLATE.format(name=name, pkg=pkg))
            readme = f"# {dist}\n\nA Wirefly node, exported from the Node Studio.\n\n```bash\npip install .\n```\n"
            widget = html_widget_of(code)
            widget_file = self.root / "widgets" / f"{widget}.html" if widget else None
            if widget_file and widget_file.is_file() and not widget_file.is_symlink():
                z.writestr(root + f"widgets/{widget}.html", widget_file.read_text(encoding="utf-8"))
                readme += (
                    f"\nIts dashboard widget is `widgets/{widget}.html`: copy it into your project's `widgets/` folder"
                    " (a pip plugin does not install widgets).\n"
                )
            z.writestr(root + "README.md", readme)
        return buf.getvalue()


# ----------------------------------------------------------- comparisons


def _strip(msg: Any) -> Any:
    if isinstance(msg, dict):
        return {k: v for k, v in msg.items() if k != "_msgid"}
    return msg


def outcome(report: dict[str, Any]) -> dict[str, Any]:
    """What a test case asserts: messages per output, in order, and error messages."""
    events = report.get("events") or []
    errors = [e["message"] for e in events if e["kind"] == "error"]
    errors += [p["message"] for p in report.get("problems") or [] if p.get("kind") in ("error", "config")]
    return {
        "outputs": [{"output": e["output"], "msg": _strip(e["msg"])} for e in events if e["kind"] == "output"],
        "errors": errors,
    }


def normalize(expect: dict[str, Any]) -> dict[str, Any]:
    return {
        "outputs": [{"output": o.get("output", 0), "msg": _strip(o.get("msg"))} for o in expect.get("outputs") or []],
        "errors": list(expect.get("errors") or []),
    }


# ------------------------------------------------------------- templates

PYTEST_TEMPLATE = '''\
"""Generated by the Wirefly Node Studio from ../{name}.tests.yaml — regenerated on save, do not edit.

Run with:  pytest nodes/tests
"""

import asyncio
import importlib.util
from pathlib import Path

import pytest
import yaml

from wirefly.events import sanitize
from wirefly.testing import NodeHarness
from wirefly.studio.worker import node_classes, typed

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("{name}", HERE.parent / "{name}.py")
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
CLASSES = {{c.type: c for c in typed(node_classes(_module))}}
CASES = (yaml.safe_load((HERE.parent / "{name}.tests.yaml").read_text(encoding="utf-8")) or {{}}).get("cases") or []


def _strip(msg):
    msg = sanitize(msg)  # same normalisation as the Studio (bytes, tuples, long strings)
    return {{k: v for k, v in msg.items() if k != "_msgid"}} if isinstance(msg, dict) else msg


async def _replay(case):
    cls = CLASSES[case["type"]] if case.get("type") else next(iter(CLASSES.values()))
    h = NodeHarness(cls, case.get("config") or {{}}, node_id="studio")
    errors = []
    try:
        await h.node.on_start()
    except Exception as exc:  # noqa: BLE001 - like the Studio: report it, run no step
        return {{"outputs": [], "errors": [f"{{type(exc).__name__}}: {{exc}}"]}}
    for i, step in enumerate(case.get("steps") or []):
        try:
            if "input" in step:
                msg = dict(step["input"]) if isinstance(step["input"], dict) else {{"payload": step["input"]}}
                msg.setdefault("_msgid", f"test{{i}}")
                await h.input(msg)
            elif "wait" in step:
                await asyncio.sleep(float(step["wait"]))
            elif "widget" in step:
                await h.widget(step["widget"])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{{type(exc).__name__}}: {{exc}}")
        await asyncio.sleep(0)
    await h.stop()
    errors += [f"{{type(e).__name__}}: {{e}}" for _, e, _ in h.rt.errors]
    return {{"outputs": [{{"output": o, "msg": _strip(m)}} for o, m in h.sent], "errors": errors}}


@pytest.mark.parametrize("case", CASES, ids=[c.get("name", str(i)) for i, c in enumerate(CASES)])
def test_case(case):
    expect = case.get("expect") or {{}}
    expected = {{
        "outputs": [{{"output": o.get("output", 0), "msg": _strip(o.get("msg"))}} for o in expect.get("outputs") or []],
        "errors": list(expect.get("errors") or []),
    }}
    assert asyncio.run(_replay(case)) == expected
'''

PYPROJECT_TEMPLATE = """\
[project]
name = "{dist}"
version = "0.1.0"
description = "Wirefly node: {name}"
requires-python = ">=3.13"
dependencies = ["wirefly"]

[project.entry-points."wirefly.nodes"]
{name} = "{pkg}"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{pkg}"]
"""

PLUGIN_INIT_TEMPLATE = """\
\"\"\"Wirefly plugin generated by the Node Studio.\"\"\"

from wirefly.studio.worker import node_classes, typed

from . import {name} as _module

NODES = typed(node_classes(_module))
"""

PLUGIN_TEST_TEMPLATE = PYTEST_TEMPLATE.replace(
    'HERE.parent / "{name}.py"', 'HERE.parent / "src" / "{pkg}" / "{name}.py"'
).replace('HERE.parent / "{name}.tests.yaml"', 'HERE.parent / "src" / "{pkg}" / "{name}.tests.yaml"')
