"""A pack's manifest: `wirefly-pack.toml` at the root of its repository.

It says what the pack is (name, version, licence, description), which Wirefly and which systems it runs
on, which node files to load, the Python package and dependencies it ships, what the user installs by
hand (`[[system]]`, shown only, never run) and what its nodes download later. A repository without it is
not a pack. Unknown tables or keys are refused: a typo must not pass silently.
"""

from __future__ import annotations

import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any, Literal

from packaging.licenses import InvalidLicenseExpression, canonicalize_license_expression
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .. import __version__
from ..names import NAME_RE, PACK_NAME_RE, PACKAGE_RE
from . import deps

MANIFEST_FILE = "wirefly-pack.toml"
MAX_BYTES = 64 * 1024
PLATFORMS = ("linux", "macos", "windows")
PLATFORM_NAMES = {"linux": "Linux", "macos": "macOS", "windows": "Windows"}
# package manager -> the command that installs a package with it
INSTALLERS = {
    "arch": "sudo pacman -S {}",
    "debian": "sudo apt install {}",
    "fedora": "sudo dnf install {}",
    "brew": "brew install {}",
    "winget": "winget install {}",
}
Platform = Literal["linux", "macos", "windows"]
Installer = Literal["arch", "debian", "fedora", "brew", "winget"]


class ManifestError(ValueError):
    """The manifest is missing or refused: `problems` holds one message (and line, when known) each."""

    def __init__(self, problems: list[dict[str, Any]]) -> None:
        self.problems = problems
        super().__init__("; ".join(p["message"] for p in problems))


def this_platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux"


def _one_line(value: str, what: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError(f"{what} is one line")
    if not value.strip():
        raise ValueError(f"{what} must not be empty")
    return value


def _root_file(path: str) -> str:
    """A file of the repository, relative and inside it (`examples/x.yaml`)."""
    parts = path.replace("\\", "/").split("/")
    if not path or path.startswith(("/", "~")) or ":" in parts[0] or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"{path!r} is not a path inside the repository")
    return "/".join(parts)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PackInfo(_Strict):
    name: str
    title: str | None = Field(default=None, max_length=60)
    version: str
    description: str = Field(max_length=200)
    license: str
    authors: list[str] = []
    homepage: str | None = None
    wirefly: str
    platforms: list[Platform] = list(PLATFORMS)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not PACK_NAME_RE.match(v):
            raise ValueError("lowercase letters, digits, - and _, starting with a letter, at most 64 characters")
        return v

    @field_validator("title", "description")
    @classmethod
    def _line(cls, v: str | None) -> str | None:
        return None if v is None else _one_line(v, "it")

    @field_validator("version")
    @classmethod
    def _version(cls, v: str) -> str:
        try:
            Version(v)
        except InvalidVersion as exc:
            raise ValueError(f"{v!r} is not a version (PEP 440, e.g. 1.2.0)") from exc
        return v

    @field_validator("license")
    @classmethod
    def _license(cls, v: str) -> str:
        try:
            return str(canonicalize_license_expression(v))
        except InvalidLicenseExpression as exc:
            raise ValueError(f"{v!r} is not an SPDX licence expression (e.g. MIT, GPL-3.0-or-later)") from exc

    @field_validator("homepage")
    @classmethod
    def _homepage(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^https?://[^\s]+$", v):
            raise ValueError("an http:// or https:// address")
        return v

    @field_validator("wirefly")
    @classmethod
    def _wirefly(cls, v: str) -> str:
        try:
            SpecifierSet(v)
        except InvalidSpecifier as exc:
            raise ValueError(f"{v!r} is not a version specifier (e.g. >=0.7)") from exc
        if not v.strip():
            raise ValueError("a version specifier (e.g. >=0.7)")
        return v

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one of linux, macos, windows")
        if len(set(v)) != len(v):
            raise ValueError("a platform is listed twice")
        return v

    @field_validator("authors")
    @classmethod
    def _authors(cls, v: list[str]) -> list[str]:
        return [_one_line(a, "an author") for a in v]


class PythonInfo(_Strict):
    package: str | None = None
    requires: list[str] = []

    @field_validator("package")
    @classmethod
    def _package(cls, v: str | None) -> str | None:
        if v is not None and not PACKAGE_RE.match(v):
            raise ValueError("lowercase letters, digits and _, starting with a letter")
        return v

    @field_validator("requires")
    @classmethod
    def _requires(cls, v: list[str]) -> list[str]:
        out = [deps.parse_requirement(r) for r in v]
        if len(set(out)) != len(out):
            raise ValueError("a package is listed twice")
        return out


class NodesInfo(_Strict):
    files: list[str] = Field(min_length=1)

    @field_validator("files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        for f in v:
            if "/" in f or "\\" in f or not f.endswith(".py") or not NAME_RE.match(f[:-3]):
                raise ValueError(f"{f!r}: a node file at the root, named like my_node.py (lowercase letters, digits and _)")
        if len(set(v)) != len(v):
            raise ValueError("a file is listed twice")
        return v


class SystemNeed(_Strict):
    name: str = Field(max_length=60)
    why: str = Field(max_length=120)
    platforms: list[Platform] | None = None
    binary: str | None = None
    library: str | None = None
    install: dict[Installer, str] = {}

    @field_validator("name", "why")
    @classmethod
    def _line(cls, v: str) -> str:
        return _one_line(v, "it")

    @field_validator("binary")
    @classmethod
    def _binary(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$", v):
            raise ValueError("a command name, without a path")
        return v

    @field_validator("library")
    @classmethod
    def _library(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$", v):
            raise ValueError("a library name without lib, extension nor path, as the linker knows it (portaudio for libportaudio.so.2)")
        return v

    @field_validator("install")
    @classmethod
    def _install(cls, v: dict[str, str]) -> dict[str, str]:
        for pkg in v.values():
            if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+:@/-]{0,127}$", pkg):
                raise ValueError(f"{pkg!r} is not a package name")
        return v


class Download(_Strict):
    what: str = Field(max_length=80)
    size: str = Field(max_length=40)
    when: str | None = Field(default=None, max_length=120)


class ExamplesInfo(_Strict):
    flows: list[str] = []

    @field_validator("flows")
    @classmethod
    def _flows(cls, v: list[str]) -> list[str]:
        out = [_root_file(f) for f in v]
        if any(not f.endswith(".yaml") for f in out):
            raise ValueError("flow files end with .yaml")
        return out


class TestsInfo(_Strict):
    flows: str

    @field_validator("flows")
    @classmethod
    def _flows(cls, v: str) -> str:
        return _root_file(v)


class Manifest(_Strict):
    pack: PackInfo
    python: PythonInfo = PythonInfo()
    nodes: NodesInfo
    system: list[SystemNeed] = []
    downloads: list[Download] = []
    examples: ExamplesInfo | None = None
    tests: TestsInfo | None = None

    @model_validator(mode="after")
    def _package_is_not_a_node_file(self) -> Manifest:
        if self.python.package and f"{self.python.package}.py" in self.nodes.files:
            raise ValueError(f"{self.python.package!r} is both the package and a node file")
        return self

    # ---- what the checks and the UI use

    @property
    def title(self) -> str:
        return self.pack.title or self.pack.name

    def runs_on_this_wirefly(self, version: str = __version__) -> bool:
        return SpecifierSet(self.pack.wirefly).contains(version, prereleases=True)

    def runs_here(self, platform: str | None = None) -> bool:
        return (platform or this_platform()) in self.pack.platforms

    def needs_here(self, platform: str | None = None) -> list[SystemNeed]:
        p = platform or this_platform()
        return [s for s in self.system if s.platforms is None or p in s.platforms]


# ------------------------------------------------------------------ reading


def _where(loc: tuple[Any, ...]) -> str:
    """`pack.version`, `system[2].install` (TOML's names: arrays of tables are counted from 1)."""
    out = ""
    for part in loc:
        if part == "[key]":  # pydantic's mark for a dict key that is refused
            continue
        if isinstance(part, int):
            out += f"[{part + 1}]"
        else:
            out += f".{part}" if out else str(part)
    return out


def _message(error: dict[str, Any]) -> str:
    where = _where(error["loc"])
    kind = error["type"]
    if kind == "missing":
        return f"{where}: required"
    if kind == "extra_forbidden":
        return f"{where}: unknown key"
    if kind == "too_short":
        return f"{where}: must not be empty"
    if kind == "literal_error" and "[key]" in error["loc"]:
        return f"{where}: unknown package manager (arch, debian, fedora, brew or winget)"
    if kind == "literal_error":
        return f"{where}: {error['msg'].lower()}"
    msg = str(error["msg"]).removeprefix("Value error, ")
    return f"{where}: {msg}" if where else msg


def parse_manifest(text: str) -> Manifest:
    """The manifest in `text`. ManifestError with every problem found."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ManifestError([{"message": f"{MANIFEST_FILE} is larger than {MAX_BYTES // 1024} KiB", "line": None}])
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        found = re.search(r"\(at line (\d+), column \d+\)", str(exc))
        message = re.sub(r"\s*\(at line \d+, column \d+\)", "", str(exc))
        raise ManifestError([{"message": f"not valid TOML: {message}", "line": int(found.group(1)) if found else None}]) from exc
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        raise ManifestError([{"message": _message(e), "line": None} for e in exc.errors()]) from exc


def read_manifest(root: Path) -> Manifest:
    """The manifest of the pack checked out (or installed) in `root`."""
    f = root / MANIFEST_FILE
    if f.is_symlink():
        raise ManifestError([{"message": f"{MANIFEST_FILE} is a symbolic link", "line": None}])
    if not f.is_file():
        raise ManifestError([{"message": f"{MANIFEST_FILE} is missing at the root of the repository: this is not a Wirefly pack", "line": None}])
    if f.stat().st_size > MAX_BYTES:
        raise ManifestError([{"message": f"{MANIFEST_FILE} is larger than {MAX_BYTES // 1024} KiB", "line": None}])
    try:
        text = f.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError([{"message": f"{MANIFEST_FILE} is not UTF-8 text", "line": None}]) from exc
    return parse_manifest(text)


# ------------------------------------------------------------------ for the UI


def linux_family(os_release: Path = Path("/etc/os-release")) -> str | None:
    """`arch`, `debian` or `fedora` from /etc/os-release (ID and ID_LIKE), or None."""
    try:
        text = os_release.read_text(encoding="utf-8")
    except OSError:
        return None
    ids: list[str] = []
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key in ("ID", "ID_LIKE"):
            ids += value.strip().strip('"').lower().split()
    for family, names in (("arch", {"arch", "manjaro", "endeavouros"}), ("debian", {"debian", "ubuntu", "raspbian"}), ("fedora", {"fedora", "rhel", "centos"})):
        if names & set(ids):
            return family
    return None


def installer_here(platform: str | None = None) -> str | None:
    p = platform or this_platform()
    if p == "macos":
        return "brew"
    if p == "windows":
        return "winget"
    return linux_family()


def install_command(need: SystemNeed, installer: str | None) -> str | None:
    """The command that installs `need` on this machine, when the manifest names its package here."""
    if installer and installer in need.install:
        return INSTALLERS[installer].format(need.install[installer])  # type: ignore[index]
    return None


def found_here(need: SystemNeed, which: Any = shutil.which, find_library: Any = None) -> bool | None:
    """Whether `need` is on this machine: its `binary` on the PATH and its `library` where the linker finds
    it; None when the manifest names neither (then nothing tells)."""
    if need.binary is None and need.library is None:
        return None
    if find_library is None:
        from ctypes.util import find_library
    if need.binary is not None and which(need.binary) is None:
        return False
    return need.library is None or find_library(need.library) is not None


def describe(manifest: Manifest, platform: str | None = None, which: Any = shutil.which, find_library: Any = None) -> dict[str, Any]:
    """The manifest as the API shows it: `title` filled in, the system needs of this platform with
    `found` (when a `binary` or a `library` is given) and the `command` that installs them here (when known)."""
    installer = installer_here(platform)
    data = manifest.model_dump()
    data["pack"]["title"] = manifest.title
    data["system"] = [
        {
            **need.model_dump(),
            "found": found_here(need, which, find_library),
            "command": install_command(need, installer),
        }
        for need in manifest.needs_here(platform)
    ]
    return data
