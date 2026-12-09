"""A pack's Python dependencies (palette/deps.py)."""

from __future__ import annotations

import importlib.util
import re
import sys

import pytest

from wirefly.palette import deps
from wirefly.palette.deps import constraints, parse_requirement, platform_tag, requirements_hash

from .conftest import make_dist_info


@pytest.mark.parametrize(
    ("entry", "normalised"),
    [
        ("HAP-python>=4.9,<5", "HAP-python<5,>=4.9"),
        ("zeroconf[async] ; python_version >= '3.12'", 'zeroconf[async]; python_version >= "3.12"'),
        ("  numpy  ", "numpy"),
    ],
)
def test_parse_accepts_names_specifiers_extras_markers(entry: str, normalised: str) -> None:
    assert parse_requirement(entry) == normalised


@pytest.mark.parametrize("entry", ["-r other.txt", "-e .", "--index-url https://x", "pkg @ https://x/p.whl", "./local", "not a req!", "", "pkg # note"])
def test_parse_refuses(entry: str) -> None:
    with pytest.raises(ValueError, match="only package names with versions"):
        parse_requirement(entry)


def test_hash_ignores_order() -> None:
    assert requirements_hash(["a", "b"]) == requirements_hash(["b", "a"]) != requirements_hash(["a"])


def test_platform_tag_shape() -> None:
    assert re.fullmatch(r"[a-z0-9_]+", platform_tag())
    assert platform_tag().startswith(sys.implementation.cache_tag.replace("-", "_"))


def test_constraints_pin_wirefly_env_and_other_packs(tmp_path) -> None:
    other = tmp_path / "other"
    make_dist_info(other, "demo-dep", "1.2.0")
    text = constraints([other])
    assert "pydantic==" in text and "demo-dep==1.2.0" in text


def test_installed_hash(tmp_path) -> None:
    assert deps.installed_hash(tmp_path) is None
    (tmp_path / deps.MARKER).write_text('{"hash": "abc"}')
    assert deps.installed_hash(tmp_path) == "abc"
    (tmp_path / deps.MARKER).write_text("not json")
    assert deps.installed_hash(tmp_path) is None


def test_deps_path(tmp_path) -> None:
    assert deps.deps_path(tmp_path, "demo") == tmp_path / ".deps" / "demo" / platform_tag()
    assert deps.deps_path(tmp_path, "demo", "x") == tmp_path / ".deps" / "demo" / "x"


# ---- the installer


async def test_install_into_target(tmp_path, wheelhouse) -> None:
    target = tmp_path / "t"
    await deps.install(["demo-dep==1.0"], target, [])
    assert (target / "demo_dep" / "__init__.py").exists()
    assert deps.installed_hash(target) == deps.requirements_hash(["demo-dep==1.0"])


async def test_install_nothing_creates_nothing(tmp_path) -> None:
    await deps.install([], tmp_path / "t", [])
    assert not (tmp_path / "t").exists()


async def test_install_unknown_package_is_deps_error(tmp_path, wheelhouse) -> None:
    with pytest.raises(deps.DepsError):
        await deps.install(["no-such-package-xyz"], tmp_path / "t", [])


async def test_conflict_with_constraints_is_deps_error(tmp_path, wheelhouse) -> None:
    other = tmp_path / "other"
    make_dist_info(other, "demo-dep", "1.0")
    with pytest.raises(deps.DepsError):
        await deps.install(["demo-dep==2.0"], tmp_path / "t", [other])


async def test_pip_fallback_when_uv_missing(tmp_path, wheelhouse, monkeypatch) -> None:
    monkeypatch.setattr(deps.shutil, "which", lambda _name: None)
    if importlib.util.find_spec("pip") is None:
        with pytest.raises(deps.DepsUnavailable):
            deps.installer_command(tmp_path, tmp_path / "r", tmp_path / "c")
        return
    assert deps.installer_command(tmp_path, tmp_path / "r", tmp_path / "c")[:3] == [sys.executable, "-m", "pip"]
    await deps.install(["demo-dep==1.0"], tmp_path / "t", [])
    assert (tmp_path / "t" / "demo_dep").is_dir()


def test_uv_command(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(deps.shutil, "which", lambda _name: "/usr/bin/uv")
    cmd = deps.installer_command(tmp_path / "t", tmp_path / "r", tmp_path / "c")
    assert cmd[:3] == ["/usr/bin/uv", "pip", "install"]
    assert {"--target", "--only-binary", ":all:", "--python", sys.executable, "-c", "-r"} <= set(cmd)


def test_no_installer_is_unavailable(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(deps.shutil, "which", lambda _name: None)
    monkeypatch.setattr(deps.importlib.util, "find_spec", lambda _name: None)
    with pytest.raises(deps.DepsUnavailable, match="uv or pip"):
        deps.installer_command(tmp_path, tmp_path / "r", tmp_path / "c")


UV_NAME = "uv.exe" if sys.platform == "win32" else "uv"


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """A desktop (PyInstaller) app: its bundle folder holds uv and the list of the packages it bundles."""
    meipass = tmp_path / "meipass"
    (meipass / "uv").mkdir(parents=True)
    uv = meipass / "uv" / UV_NAME
    uv.write_text("")
    uv.chmod(0o755)
    (meipass / "bundled-packages.txt").write_text("pydantic==2.9.0\n")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("wirefly.desktop.data_dir", lambda: tmp_path / "data")
    return meipass


def fail_like_uv(path) -> None:
    path.write_text("#!/bin/sh\necho 'error: No interpreter found for Python 3.13' >&2\nexit 2\n")
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("system", "machine", "libc", "want"),
    [
        ("darwin", "x86_64", "", "cpython-3.13-macos-x86_64-none"),
        ("darwin", "arm64", "", "cpython-3.13-macos-aarch64-none"),
        ("linux", "x86_64", "glibc", "cpython-3.13-linux-x86_64-gnu"),
        ("linux", "aarch64", "glibc", "cpython-3.13-linux-aarch64-gnu"),
        ("win32", "AMD64", "", "cpython-3.13-windows-x86_64-none"),
        ("win32", "ARM64", "", "cpython-3.13-windows-aarch64-none"),
    ],
)
def test_python_request(system, machine, libc, want) -> None:
    assert deps.python_request(system, machine, libc, (3, 13)) == want


@pytest.mark.parametrize(
    ("system", "machine", "libc"),
    [("linux", "x86_64", ""), ("linux", "riscv64", "glibc"), ("freebsd14", "amd64", "")],  # musl, arch, OS
)
def test_python_request_refused(system, machine, libc) -> None:
    with pytest.raises(deps.DepsUnavailable):
        deps.python_request(system, machine, libc, (3, 13))


def test_frozen_command_uses_bundled_uv(tmp_path, frozen) -> None:
    cmd = deps.installer_command(tmp_path / "t", tmp_path / "r", tmp_path / "c")
    assert cmd[0] == str(frozen / "uv" / UV_NAME)
    assert cmd[1:5] == ["pip", "install", "--target", str(tmp_path / "t")]
    assert cmd[cmd.index("--python") + 1] == deps.python_request()
    assert cmd[-4:] == ["-c", str(tmp_path / "c"), "-r", str(tmp_path / "r")]
    assert "--only-binary" in cmd and sys.executable not in cmd


def test_frozen_without_uv_is_unavailable(tmp_path, frozen) -> None:
    (frozen / "uv").rename(frozen / "gone")
    with pytest.raises(deps.DepsUnavailable):
        deps.installer_command(tmp_path, tmp_path / "r", tmp_path / "c")


def test_frozen_env(tmp_path, frozen, monkeypatch) -> None:
    home = tmp_path / "Application Support" / "Wirefly"
    monkeypatch.setattr("wirefly.desktop.data_dir", lambda: home)
    env = deps.installer_env({"PATH": "/x", "LD_LIBRARY_PATH": "/app/_internal", "LD_LIBRARY_PATH_ORIG": "/mine"})
    assert env["UV_PYTHON_INSTALL_DIR"] == str(home / "uv" / "python")
    assert env["UV_CACHE_DIR"] == str(home / "uv" / "cache")
    assert (env["UV_PYTHON_DOWNLOADS"], env["UV_NO_CONFIG"], env["UV_PYTHON_PREFERENCE"]) == ("automatic", "1", "system")
    assert env["LD_LIBRARY_PATH"] == "/mine" and env["PATH"] == "/x"
    assert "LD_LIBRARY_PATH" not in deps.installer_env({"LD_LIBRARY_PATH": "/app/_internal"})


def test_env_not_frozen_has_no_uv_settings() -> None:
    env = deps.installer_env({"PATH": "/x", "LD_LIBRARY_PATH": "/keep"})
    assert not any(k.startswith("UV_PYTHON") for k in env) and env["LD_LIBRARY_PATH"] == "/keep"
    assert env["UV_NO_PROGRESS"] == "1"


def test_find_links_hook(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(deps.shutil, "which", lambda _name: "/usr/bin/uv")
    monkeypatch.setenv(deps.FIND_LINKS_ENV, str(tmp_path / "wheels"))
    cmd = deps.installer_command(tmp_path / "t", tmp_path / "r", tmp_path / "c")
    assert cmd[cmd.index("--find-links") + 1] == str(tmp_path / "wheels") and "--no-index" in cmd


@pytest.mark.skipif(sys.platform == "win32", reason="shell script as fake uv")
async def test_first_install_failure_mentions_python_download(tmp_path, frozen) -> None:
    fail_like_uv(frozen / "uv" / "uv")  # no Python installed yet under the data folder
    with pytest.raises(deps.DepsError, match="downloads Python"):
        await deps.install(["demo-dep"], tmp_path / "t", [])


@pytest.mark.skipif(sys.platform == "win32", reason="shell script as fake uv")
async def test_later_failure_does_not_mention_python(tmp_path, frozen) -> None:
    fail_like_uv(frozen / "uv" / "uv")
    (tmp_path / "data" / "uv" / "python" / "cpython-3.13").mkdir(parents=True)  # downloaded once already
    with pytest.raises(deps.DepsError) as err:
        await deps.install(["demo-dep"], tmp_path / "t", [])
    assert "downloads Python" not in str(err.value)


def test_timeout_is_900() -> None:
    assert deps.INSTALL_TIMEOUT == 900.0


def test_constraints_ignore_packs_deps_on_sys_path(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "nodes" / "packs" / ".deps" / "demo" / "tag"
    make_dist_info(folder, "demo-dep", "1.0")
    monkeypatch.setattr(sys, "path", [*sys.path, str(folder)])
    assert "demo-dep" not in constraints([])  # a pack's own old version must not pin its update


def test_bundled_pins_only_collected_distributions() -> None:
    owners = {"pydantic": ["pydantic"], "pydantic_core": ["pydantic-core"], "yaml": ["PyYAML"], "PyInstaller": ["pyinstaller"]}
    versions = {"pydantic": "2.9.0", "pydantic-core": "2.23.0", "PyYAML": "6.0.2", "pyinstaller": "6.0"}
    modules = ["pydantic.main", "pydantic", "pydantic_core._pydantic_core", "yaml", "launcher"]
    assert deps.bundled_pins(modules, owners, versions.__getitem__) == "pydantic==2.9.0\npydantic-core==2.23.0\npyyaml==6.0.2\n"


def test_frozen_constraints_from_bundled_list(tmp_path, frozen) -> None:
    (frozen / "bundled-packages.txt").write_text("numpy==2.1.0\npydantic==2.9.0\n")
    other = tmp_path / "other"
    make_dist_info(other, "numpy", "1.0")
    make_dist_info(other, "demo-dep", "1.2")
    assert deps.constraints([other]) == "demo-dep==1.2\nnumpy==2.1.0\npydantic==2.9.0\n"


def test_frozen_constraints_ignore_sys_path(frozen) -> None:
    assert "pytest" not in deps.constraints([])  # on sys.path, not in the bundled list


@pytest.mark.parametrize("content", [None, "", "\n"])
def test_frozen_without_bundled_list_is_unavailable(frozen, content) -> None:
    f = frozen / "bundled-packages.txt"
    if content is None:
        f.unlink()
    else:
        f.write_text(content)
    with pytest.raises(deps.DepsUnavailable):
        deps.constraints([])


@pytest.mark.skipif(sys.platform == "win32", reason="shell script as fake uv")
async def test_failed_download_leftovers_keep_the_python_hint(tmp_path, frozen) -> None:
    fail_like_uv(frozen / "uv" / "uv")
    python = tmp_path / "data" / "uv" / "python"
    for name in (".temp", ".lock", ".gitignore"):  # what uv leaves after a download that failed
        (python / name).parent.mkdir(parents=True, exist_ok=True)
        (python / name).mkdir() if name == ".temp" else (python / name).write_text("")
    with pytest.raises(deps.DepsError, match="downloads Python"):
        await deps.install(["demo-dep"], tmp_path / "t", [])
