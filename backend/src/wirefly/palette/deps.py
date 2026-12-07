"""A pack's Python dependencies: `requirements.txt` at the root of its repository.

They are installed into the project, never into Wirefly's environment:
`nodes/packs/.deps/<pack>/<tag>/`, where `<tag>` names the interpreter and the platform (compiled packages
only work there; a project copied to another machine gets them installed again). The folder is appended
to `sys.path`, so Wirefly's own packages always win, and the install is resolved with every package
Wirefly and the other packs already have as constraints: one interpreter cannot hold two versions.

Only named packages from the index are accepted (no `-r`, `-e`, options, URLs or paths), and only as
binaries (`--only-binary :all:`): nothing of a package runs while it is installed.

The desktop app (PyInstaller, "frozen") is not a Python uv could install for: it runs the uv it ships with a
Python pinned to its own version and architecture (a matching Python of the machine, else one uv downloads
into Wirefly's data folder the first time), and resolves against the list of the packages it bundles,
written at build time.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

REQUIREMENTS_FILE = "requirements.txt"
DEPS_DIR = ".deps"
MARKER = ".wirefly-deps.json"
BUNDLED_FILE = "bundled-packages.txt"  # in the desktop app's bundle folder, written at build time
INSTALL_TIMEOUT = 900.0  # seconds (faster-whisper and its dependencies weigh about 375 MB)
EXTRA_ARGS: list[str] = []  # tests: ["--no-index", "--find-links", <folder>]
FIND_LINKS_ENV = "WIREFLY_DEPS_FIND_LINKS"  # a folder of wheels used instead of the index (CI smoke test)
FIRST_PYTHON_HINT = "(the first install also downloads Python, which needs the network)"


class DepsError(RuntimeError):
    """The dependencies could not be installed: a missing package, a conflict, no network… (a problem)."""


class DepsUnavailable(RuntimeError):
    """This Wirefly cannot install dependencies: no uv, no pip, or the standalone build (503)."""


def parse_requirements(text: str) -> list[str]:
    """The requirement lines, normalised. ValueError names the first line that is not a named package."""
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        error = f"requirements.txt line {n}: only package names with versions are accepted ({raw.strip()!r})"
        if line.startswith("-"):
            raise ValueError(error)
        try:
            req = Requirement(line)
        except InvalidRequirement as exc:
            raise ValueError(error) from exc
        if req.url:
            raise ValueError(error)
        out.append(str(req))
    return out


def requirements_hash(reqs: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(reqs)).encode()).hexdigest()


def platform_tag() -> str:
    """The interpreter and platform the installed packages are for, e.g. `cpython_313_linux_x86_64`."""
    return re.sub(r"[^a-z0-9_]", "_", f"{sys.implementation.cache_tag}-{sysconfig.get_platform()}".lower())


def deps_root(packs_dir: Path) -> Path:
    return packs_dir / DEPS_DIR


def deps_path(packs_dir: Path, pack: str, tag: str | None = None) -> Path:
    return deps_root(packs_dir) / pack / (tag or platform_tag())


def installed_hash(folder: Path) -> str | None:
    """The hash of the requirements installed in `folder`, or None (nothing installed, or unreadable)."""
    try:
        value = json.loads((folder / MARKER).read_text(encoding="utf-8")).get("hash")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def bundled_pins(
    modules: Iterable[str],
    owners: Mapping[str, list[str]] | None = None,
    version: Callable[[str], str] = importlib.metadata.version,
) -> str:
    """Build time: `name==version` of the distributions owning `modules` (what PyInstaller collected).

    Only those: the build tools (pyinstaller, uv…) are not in the app, so a pack may still install them.
    """
    owners = importlib.metadata.packages_distributions() if owners is None else owners
    pins: dict[str, str] = {}
    for top in {m.split(".", 1)[0] for m in modules}:
        for dist in owners.get(top, []):
            pins.setdefault(canonicalize_name(dist), version(dist))
    return "".join(f"{name}=={v}\n" for name, v in sorted(pins.items()))


def _own_pins() -> dict[str, str]:
    """Wirefly's own packages: the list the desktop app was built with, else this Python's environment."""
    pins: dict[str, str] = {}
    if frozen():
        try:
            text = (Path(getattr(sys, "_MEIPASS", "")) / BUNDLED_FILE).read_text(encoding="utf-8")
        except OSError:
            text = ""
        for line in text.splitlines():
            name, sep, ver = line.strip().partition("==")
            if sep and name and ver:
                pins.setdefault(canonicalize_name(name), ver)
        if not pins:  # installing without them could replace pydantic or numpy under the app
            raise DepsUnavailable("this desktop build does not list the packages it bundles: rebuild it")
        return pins
    own = [p for p in sys.path if DEPS_DIR not in Path(p).parts]  # Wirefly's environment, not the packs' folders
    for dist in importlib.metadata.distributions(path=own):
        name = dist.metadata["Name"]
        if name and dist.version:
            pins.setdefault(canonicalize_name(name), dist.version)
    return pins


def constraints(extra_dirs: list[Path]) -> str:
    """`name==version` of every package of Wirefly, then of `extra_dirs` (first one wins)."""
    pins = _own_pins()
    for d in extra_dirs:
        for dist in importlib.metadata.distributions(path=[str(d)]):
            name = dist.metadata["Name"]
            if name and dist.version:
                pins.setdefault(canonicalize_name(name), dist.version)
    return "".join(f"{name}=={version}\n" for name, version in sorted(pins.items()))


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


_OS = {"darwin": "macos", "linux": "linux", "win32": "windows"}
_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}


def python_request(
    system: str = sys.platform,
    machine: str | None = None,
    libc: str | None = None,
    version: tuple[int, int] = (sys.version_info.major, sys.version_info.minor),
) -> str:
    """The Python the desktop app's packages are installed for, as uv names it: this app's version, OS and
    architecture (an Intel app under Rosetta gets x86_64 wheels), e.g. `cpython-3.13-macos-x86_64-none`."""
    machine = platform.machine() if machine is None else machine
    os_name, arch = _OS.get(system), _ARCH.get(machine.lower())
    if os_name is None or arch is None:
        raise DepsUnavailable(
            f"the desktop app cannot install a pack's dependencies on {system} {machine}: run Wirefly with Python"
        )
    variant = "none"
    if os_name == "linux":
        libc = platform.libc_ver()[0] if libc is None else libc
        if libc != "glibc":
            raise DepsUnavailable(
                "the desktop app installs a pack's dependencies on glibc Linux only (musl is not supported): run Wirefly with Python"
            )
        variant = "gnu"
    return f"cpython-{version[0]}.{version[1]}-{os_name}-{arch}-{variant}"


def bundled_uv() -> Path:
    """The uv the desktop app ships, in its bundle folder."""
    uv = Path(getattr(sys, "_MEIPASS", "")) / "uv" / ("uv.exe" if sys.platform == "win32" else "uv")
    if not uv.is_file():
        raise DepsUnavailable("this desktop build has no uv to install a pack's dependencies: rebuild it")
    return uv


def uv_home() -> Path:
    """Where the desktop app's uv keeps its Python and its cache: Wirefly's data folder."""
    from ..desktop import data_dir

    return data_dir() / "uv"


def _find_links() -> list[str]:
    folder = os.environ.get(FIND_LINKS_ENV)
    return ["--no-index", "--find-links", folder] if folder else []


def installer_command(target: Path, req_file: Path, constraints_file: Path) -> list[str]:
    """The install command: the desktop app's own uv; else uv when it is on the PATH, else this Python's pip."""
    files = ["-c", str(constraints_file), "-r", str(req_file)]
    extra = [*EXTRA_ARGS, *_find_links()]
    if frozen():
        return [str(bundled_uv()), "pip", "install", "--target", str(target), "--python", python_request(), "--only-binary", ":all:", *extra, *files]
    uv = shutil.which("uv")
    if uv:
        return [uv, "pip", "install", "--target", str(target), "--python", sys.executable, "--only-binary", ":all:", *extra, *files]
    if importlib.util.find_spec("pip") is None:
        raise DepsUnavailable("installing a pack's dependencies needs uv or pip on this server")
    return [sys.executable, "-m", "pip", "install", "--target", str(target), "--only-binary=:all:", "--no-input", *extra, *files]


def installer_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of the install process.

    Desktop app: uv keeps its Python and cache in Wirefly's data folder, reads no config file, uses a
    matching Python of the machine or downloads one; and it gets the library path the user had, not the one
    PyInstaller set for the app's own libraries (a downloaded Python must not load them).
    """
    env = dict(os.environ if environ is None else environ)
    env.update(UV_NO_PROGRESS="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    if frozen():
        home = uv_home()
        env.update(
            UV_PYTHON_INSTALL_DIR=str(home / "python"),
            UV_CACHE_DIR=str(home / "cache"),
            UV_PYTHON_DOWNLOADS="automatic",
            UV_NO_CONFIG="1",
            UV_PYTHON_PREFERENCE="system",
        )
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is not None:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def _no_python_yet() -> bool:
    """Desktop app: no Python downloaded by its uv so far (the next install may download one)."""
    folder = uv_home() / "python"
    try:
        return not any(not entry.name.startswith(".") for entry in folder.iterdir())  # uv's .lock, .temp…
    except OSError:
        return True


async def install(reqs: list[str], target: Path, extra_dirs: list[Path]) -> None:
    """Install `reqs` into `target` (created), resolved against Wirefly's packages and `extra_dirs`."""
    if not reqs:
        return
    with tempfile.TemporaryDirectory(prefix="wirefly-deps-") as tmp:
        req_file, constraints_file = Path(tmp) / "requirements.txt", Path(tmp) / "constraints.txt"
        req_file.write_text("".join(f"{r}\n" for r in reqs), encoding="utf-8")
        constraints_file.write_text(constraints(extra_dirs), encoding="utf-8")
        cmd = installer_command(target, req_file, constraints_file)
        first = frozen() and _no_python_yet()
        target.mkdir(parents=True, exist_ok=True)
        env = installer_env()
        proc = await asyncio.create_subprocess_exec(
            *cmd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            _out, err = await asyncio.wait_for(proc.communicate(), INSTALL_TIMEOUT)
        except TimeoutError as exc:
            await _stop(proc)
            raise DepsError(f"the install stopped after {INSTALL_TIMEOUT:g} s") from exc
        except BaseException:  # cancelled (the server stops): never leave the installer running
            await _stop(proc)
            raise
    if proc.returncode != 0:
        lines = [line for line in err.decode(errors="replace").strip().splitlines() if line.strip()]
        message = "\n".join(lines[-6:]) or "the install failed"
        raise DepsError(f"{message}\n{FIRST_PYTHON_HINT}" if first else message)
    (target / MARKER).write_text(json.dumps({"hash": requirements_hash(reqs), "requirements": reqs, "tag": platform_tag()}), encoding="utf-8")


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()
