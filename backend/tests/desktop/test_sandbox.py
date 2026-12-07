"""Qt WebEngine's sandbox: turned off only where the system blocks unprivileged user namespaces."""

from __future__ import annotations

from pathlib import Path

import pytest

from wirefly.desktop.sandbox import apply_sandbox_policy, userns_blocked

APPARMOR = "sys/kernel/apparmor_restrict_unprivileged_userns"
CLONE = "sys/kernel/unprivileged_userns_clone"


def proc(tmp_path: Path, **files: str) -> Path:
    for name, value in files.items():
        f = tmp_path / {"apparmor": APPARMOR, "clone": CLONE}[name]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(value)
    return tmp_path


def never() -> bool:
    raise AssertionError("the trial must not run when /proc answers")


def test_apparmor_restriction_blocks(tmp_path: Path) -> None:
    assert userns_blocked(proc(tmp_path, apparmor="1\n"), trial=never) is True


def test_apparmor_allows(tmp_path: Path) -> None:
    assert userns_blocked(proc(tmp_path, apparmor="0\n"), trial=never) is False


def test_debian_clone_switch_off_blocks(tmp_path: Path) -> None:
    assert userns_blocked(proc(tmp_path, clone="0\n"), trial=never) is True


@pytest.mark.parametrize(("works", "blocked"), [(False, True), (True, False)])
def test_missing_proc_files_fall_back_to_trial(tmp_path: Path, works: bool, blocked: bool) -> None:
    assert userns_blocked(tmp_path, trial=lambda: works) is blocked


def test_unreadable_file_is_missing(tmp_path: Path) -> None:
    (tmp_path / APPARMOR).mkdir(parents=True)  # a directory where the file should be
    assert userns_blocked(tmp_path, trial=lambda: True) is False


def test_user_setting_wins(tmp_path: Path) -> None:
    env = {"QTWEBENGINE_DISABLE_SANDBOX": "0"}
    assert apply_sandbox_policy(env, proc(tmp_path, apparmor="1"), trial=never) is False
    assert env == {"QTWEBENGINE_DISABLE_SANDBOX": "0"}


def test_policy_sets_variable(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    assert apply_sandbox_policy(env, proc(tmp_path, apparmor="1"), trial=never) is True
    assert env == {"QTWEBENGINE_DISABLE_SANDBOX": "1"}


def test_policy_leaves_a_working_sandbox(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    assert apply_sandbox_policy(env, proc(tmp_path, apparmor="0"), trial=never) is False
    assert env == {}
