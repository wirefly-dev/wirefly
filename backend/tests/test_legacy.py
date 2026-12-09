"""Wirefly was BlueNode until 0.6: what a BlueNode install left behind keeps working."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from wirefly import legacy
from wirefly.desktop import data_dir, install, migrate_data_dir
from wirefly.desktop.system import APP_ID
from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.widgets import BUILTIN_DIR, WidgetStore

# ====================================================================== environment


def test_old_variables_fill_the_new_ones() -> None:
    env = {"BLUENODE_PORT": "1900", "BLUENODE_MCP_TOKEN": "s3cret", "PATH": "/bin"}
    assert sorted(legacy.adopt_env(env)) == ["BLUENODE_MCP_TOKEN", "BLUENODE_PORT"]
    assert env["WIREFLY_PORT"] == "1900" and env["WIREFLY_MCP_TOKEN"] == "s3cret"
    assert env["BLUENODE_PORT"] == "1900"  # left as they are: a child process may still read them


def test_a_new_variable_wins_over_the_old_one() -> None:
    env = {"BLUENODE_PORT": "1900", "WIREFLY_PORT": "2000"}
    assert legacy.adopt_env(env) == []
    assert env["WIREFLY_PORT"] == "2000"


def test_an_empty_old_variable_is_still_adopted() -> None:
    env = {"BLUENODE_ALLOWED_ORIGINS": ""}
    legacy.adopt_env(env)
    assert env["WIREFLY_ALLOWED_ORIGINS"] == ""


def test_nothing_to_adopt() -> None:
    env = {"WIREFLY_PORT": "1890", "BLUENODEX": "1", "MY_BLUENODE_PORT": "2"}
    assert legacy.adopt_env(env) == []
    assert env == {"WIREFLY_PORT": "1890", "BLUENODEX": "1", "MY_BLUENODE_PORT": "2"}


def test_adopted_variables_are_named_in_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, "wirefly.legacy"):
        legacy.warn_env(["BLUENODE_PORT", "BLUENODE_GUI"])
        legacy.warn_env([])
    assert len(caplog.records) == 1
    assert "BLUENODE_GUI, BLUENODE_PORT" in caplog.text and "WIREFLY_" in caplog.text


def test_cli_serves_on_the_old_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`wirefly run` with only BLUENODE_PORT set serves on that port."""
    import uvicorn

    import wirefly.server
    from wirefly import cli

    served = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WIREFLY_PORT", "")  # recorded, so the port the CLI sets is undone after the test
    monkeypatch.delenv("WIREFLY_PORT")
    monkeypatch.setenv("BLUENODE_PORT", "1977")
    monkeypatch.setattr(sys, "argv", ["wirefly", "run", str(tmp_path / "home")])
    from types import SimpleNamespace

    app = SimpleNamespace(state=SimpleNamespace(auth=SimpleNamespace(setup_code=None, needs_setup=lambda: False)))
    monkeypatch.setattr(wirefly.server, "create_app", lambda *a, **k: app)
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: served.update(k))
    cli.main()
    assert served["port"] == 1977


# ====================================================================== project file


def test_project_file_is_renamed(tmp_path: Path) -> None:
    (tmp_path / "bluenode.yaml").write_text("name: My home\nflows: [a]\n")
    project = Project(tmp_path, default_registry())
    assert project.name == "My home"
    assert not (tmp_path / "bluenode.yaml").exists()
    assert (tmp_path / "wirefly.yaml").read_text() == "name: My home\nflows: [a]\n"


def test_project_file_of_wirefly_wins(tmp_path: Path) -> None:
    (tmp_path / "bluenode.yaml").write_text("name: Old\n")
    (tmp_path / "wirefly.yaml").write_text("name: New\n")
    assert Project(tmp_path, default_registry()).name == "New"
    assert (tmp_path / "bluenode.yaml").read_text() == "name: Old\n"  # not ours to delete


def test_new_project_has_no_old_file(tmp_path: Path) -> None:
    legacy.adopt_project_file(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_folder_named_like_the_old_file_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "bluenode.yaml").mkdir()
    legacy.adopt_project_file(tmp_path)
    assert (tmp_path / "bluenode.yaml").is_dir() and not (tmp_path / "wirefly.yaml").exists()


def test_project_file_rename_failure_is_logged_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "bluenode.yaml").write_text("name: x\n")
    monkeypatch.setattr(Path, "rename", lambda *a: (_ for _ in ()).throw(PermissionError("read-only")))
    with caplog.at_level(logging.WARNING, "wirefly.legacy"):
        legacy.adopt_project_file(tmp_path)
    assert "read-only" in caplog.text and (tmp_path / "bluenode.yaml").exists()


def test_a_saved_project_writes_the_new_file(tmp_path: Path) -> None:
    (tmp_path / "bluenode.yaml").write_text("name: x\nflows: []\n")
    project = Project(tmp_path, default_registry())
    project.save_flows([])
    assert sorted(p.name for p in tmp_path.glob("*.yaml")) == ["wirefly.yaml"]


# ====================================================================== desktop data folder


def test_folder_moved(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "deep" / "new"
    (old / "project").mkdir(parents=True)
    (old / "project" / "wirefly.yaml").write_text("x")
    assert legacy.adopt_folder(old, new) == new
    assert not old.exists() and (new / "project" / "wirefly.yaml").read_text() == "x"


def test_folder_not_moved_over_an_existing_one(tmp_path: Path) -> None:
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    assert legacy.adopt_folder(old, new) == new
    assert old.exists()


def test_folder_missing_old_one(tmp_path: Path) -> None:
    assert legacy.adopt_folder(tmp_path / "old", tmp_path / "new") == tmp_path / "new"
    assert not (tmp_path / "new").exists()


def test_folder_move_failure_keeps_the_old_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = tmp_path / "old"
    old.mkdir()
    monkeypatch.setattr(Path, "rename", lambda *a: (_ for _ in ()).throw(OSError("busy")))
    assert legacy.adopt_folder(old, tmp_path / "new") == old


@pytest.mark.parametrize(
    ("platform", "old", "new"),
    [("linux", "bluenode", "wirefly"), ("darwin", "BlueNode", "Wirefly"), ("win32", "BlueNode", "Wirefly")],
)
def test_desktop_data_folder_moved_per_os(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, old: str, new: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    base = tmp_path / "Library" / "Application Support" if platform == "darwin" else tmp_path
    (base / old / "project").mkdir(parents=True)
    assert data_dir("BlueNode") == base / old and data_dir() == base / new
    migrate_data_dir()
    assert (base / new / "project").is_dir() and not (base / old).exists()


# ====================================================================== launcher entry (Linux)


def test_old_launcher_entry_and_icon_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    old_entry = tmp_path / "applications" / f"{install.LEGACY_APP_ID}.desktop"
    old_icon = tmp_path / "icons/hicolor/512x512/apps" / f"{install.LEGACY_APP_ID}.png"
    for path in (old_entry, old_icon):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old")
    entry = install.install_desktop_entry(None, base=tmp_path)
    assert entry == tmp_path / "applications" / f"{APP_ID}.desktop"
    assert not old_entry.exists() and not old_icon.exists()


def test_no_old_launcher_entry_is_fine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert install.install_desktop_entry(None, base=tmp_path) is not None


# ====================================================================== widgets


def test_old_widget_names_are_wirefly_widgets(tmp_path: Path) -> None:
    store = WidgetStore(tmp_path, tmp_path / "nodes" / "packs")
    assert store.exists("bluenode/clock")
    assert store.read("bluenode/clock") == store.read("wirefly/clock") == (BUILTIN_DIR / "clock.html").read_text()


def test_a_pack_folder_named_bluenode_is_not_a_widget_pack(tmp_path: Path) -> None:
    packs = tmp_path / "nodes" / "packs"
    (packs / "bluenode" / "widgets").mkdir(parents=True)
    (packs / "bluenode" / "widgets" / "clock.html").write_text("impostor")
    store = WidgetStore(tmp_path, packs)
    assert store.read("bluenode/clock") != "impostor"
    assert all(not w.name.startswith("bluenode/") for w in store.list())


def test_old_widget_names_stay_read_only(tmp_path: Path) -> None:
    from wirefly.widgets import WidgetError

    with pytest.raises(WidgetError):
        WidgetStore(tmp_path, tmp_path / "packs").write("bluenode/clock", "x")
