"""Writing project files: atomic, one writer at a time, never a shared temporary file."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml

from wirefly import project as project_mod
from wirefly.project import Project, write_file
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef

REG = default_registry()


def flows() -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow", nodes=[NodeDef(id="dbg", type="debug", flow_id="f1", config={})])]


def leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.glob(".*.tmp"))


# ------------------------------------------------------------ write_file


def test_write_file_replaces_the_content_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "a.yaml"
    write_file(target, "one")
    write_file(target, "two")
    assert target.read_text() == "two"
    assert leftovers(tmp_path) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_write_file_applies_the_mode(tmp_path: Path) -> None:
    target = tmp_path / "secret.yaml"
    write_file(target, "x", 0o600)
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_a_failed_write_keeps_the_old_content_and_removes_its_temporary_file(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "a.yaml"
    write_file(target, "old")

    def broken_replace(src: Any, dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(project_mod.os, "replace", broken_replace)
    with pytest.raises(OSError, match="disk full"):
        write_file(target, "new")
    assert target.read_text() == "old"
    assert leftovers(tmp_path) == []


def test_writers_of_the_same_file_in_parallel_never_clobber_each_other(tmp_path: Path) -> None:
    target = tmp_path / "wirefly.yaml"
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(40):
                write_file(target, f"writer {n} round {i}\n")
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []  # a shared temporary name made os.replace fail (FileNotFoundError)
    assert target.read_text().startswith("writer ")
    assert leftovers(tmp_path) == []


# ------------------------------------------------------- one writer at a time


def test_settings_saved_during_a_deploy_are_not_lost(tmp_path: Path, monkeypatch) -> None:
    """A deploy rewrites wirefly.yaml from what it read; a settings change in between must survive."""
    proj = Project(tmp_path, REG)
    proj.save_settings({"theme": "dark"})
    real_dump = project_mod._dump
    deploy_writing = threading.Event()
    release = threading.Event()

    def slow_dump(data: Any) -> str:
        if threading.current_thread().name == "deploy" and isinstance(data, dict) and "flows" in data:
            deploy_writing.set()  # the deploy has read wirefly.yaml and is about to write it
            release.wait(5)
        return real_dump(data)

    monkeypatch.setattr(project_mod, "_dump", slow_dump)
    deploy = threading.Thread(target=proj.save_flows, args=(flows(),), name="deploy")
    deploy.start()
    assert deploy_writing.wait(5)
    settings = threading.Thread(target=proj.save_settings, args=({"theme": "light"},))
    settings.start()
    settings.join(0.3)
    assert settings.is_alive(), "the settings change must wait for the deploy"
    release.set()
    deploy.join(5)
    settings.join(5)

    data = yaml.safe_load((tmp_path / "wirefly.yaml").read_text())
    assert data["flows"] == ["f1"]
    assert data["settings"] == {"theme": "light"}


def test_nested_saves_do_not_deadlock(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    done = threading.Event()

    def save() -> None:
        proj.save_flows(flows(), [])  # save_flows calls save_subflows under the same lock
        done.set()

    threading.Thread(target=save, daemon=True).start()
    assert done.wait(5)
