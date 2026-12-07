"""The palette keeps git previews in the system's temporary folder: in tests, a folder of the test's own."""

import tempfile
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _own_temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "system-tmp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))


def make_dist_info(folder: Path, name: str, version: str) -> None:
    """A minimal installed distribution in `folder` (what importlib.metadata reads)."""
    info = folder / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")


def build_wheel(folder: Path, name: str, version: str, code: str = "") -> Path:
    """A pure-Python wheel `name-version-py3-none-any.whl` holding the package `name` (no network needed)."""
    import zipfile

    pkg = name.replace("-", "_")
    info = f"{pkg}-{version}.dist-info"
    files = {
        f"{pkg}/__init__.py": code or f'VERSION = "{version}"\n',
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: wirefly-tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{info}/RECORD"] = "".join(f"{p},,\n" for p in files) + f"{info}/RECORD,,\n"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{pkg}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for p, text in files.items():
            z.writestr(p, text)
    return path


@pytest.fixture
def wheelhouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A local index of demo-dep 1.0 and 2.0; installs read only from it."""
    from wirefly.palette import deps

    folder = tmp_path / "wheelhouse"
    build_wheel(folder, "demo-dep", "1.0")
    build_wheel(folder, "demo-dep", "2.0")
    monkeypatch.setattr(deps, "EXTRA_ARGS", ["--no-index", "--find-links", str(folder)])
    return folder
