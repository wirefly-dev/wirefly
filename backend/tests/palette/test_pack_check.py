"""`wirefly pack check`: the install preview's checks on a pack being written (palette/local.py and the CLI).

It runs preview_git itself, so these tests are about what it adds: which files it checks (working tree as
it would be committed, or the last commit), its text report, its exit codes and its JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from wirefly import __version__
from wirefly.palette.local import DOCS, CheckError, check_folder, report, working_files

from .test_git import git, manifest, node, with_manifest

BAD_DEFAULT = textwrap.dedent(
    '''
    from wirefly.node import Node
    from wirefly.fields import Field

    class First(Node):
        """A node whose required fields have empty defaults."""
        type = "first-bad"
        label = "First"

        class Config(Node.Config):
            host: str = Field(default="", check="required")
            path: str = Field(default="", check="required")

        async def on_message(self, msg, send):
            await send(msg)


    class Second(Node):
        """Another one, in the same file."""
        type = "second-bad"
        label = "Second"

        class Config(Node.Config):
            image: str = Field(default="", check="required")

        async def on_message(self, msg, send):
            await send(msg)
    '''
).lstrip("\n")

NO_DOCSTRING = textwrap.dedent(
    """
    from wirefly.node import Node

    class Bare(Node):
        type = "bare-node"
        label = "Bare"

        async def on_message(self, msg, send):
            await send(msg)
    """
).lstrip("\n")


def write(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    return folder


def repo(tmp_path: Path, files: dict[str, str], commit: bool = True) -> Path:
    folder = tmp_path / "pack"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    write(folder, files)
    if commit:
        git(folder, "add", "-A")
        git(folder, "commit", "-q", "-m", "pack")
    return folder


def check(p: dict, id_: str) -> dict:
    (c,) = [c for c in p["checks"] if c["id"] == id_]
    return c


GOOD = with_manifest({"demo_node.py": node("demo-pack-node")})


async def test_a_good_pack_passes_the_same_checks_as_an_install(tmp_path) -> None:
    p = await check_folder(repo(tmp_path, GOOD))
    assert p["ok"] and p["summary"] == "6 checks passed"
    assert [c["id"] for c in p["checks"]] == ["manifest", "name", "wirefly", "platform", "links", "nodes"]
    assert p["checked"] == "working tree" and p["name"] == "demo-pack"


async def test_every_error_of_a_node_file_is_listed_not_just_the_first(tmp_path) -> None:
    p = await check_folder(repo(tmp_path, with_manifest({"bad_node.py": BAD_DEFAULT})))
    assert not p["ok"]
    detail = check(p, "nodes")["detail"].splitlines()
    assert [line.split(" breaks")[0] for line in detail] == [
        "bad_node.py: First.Config: default of 'host'",
        "bad_node.py: First.Config: default of 'path'",
        "bad_node.py: Second.Config: default of 'image'",
    ]


async def test_uncommitted_changes_are_checked_by_default(tmp_path) -> None:
    folder = repo(tmp_path, with_manifest({"bad_node.py": BAD_DEFAULT}))
    write(folder, {"bad_node.py": node("fixed-node")})  # fixed, not committed
    assert (await check_folder(folder))["ok"]
    assert not (await check_folder(folder, head=True))["ok"]  # the last commit is still broken


async def test_new_files_count_unless_git_ignores_them(tmp_path) -> None:
    folder = repo(tmp_path, {**GOOD, ".gitignore": "scratch_node.py\n"})
    write(folder, {"extra_node.py": node("extra-node"), "scratch_node.py": node("scratch-node")})
    assert "extra_node.py" in working_files(folder) and "scratch_node.py" not in working_files(folder)
    p = await check_folder(folder)
    assert check(p, "nodes")["state"] == "warning"
    assert check(p, "nodes")["detail"] == "extra_node.py is not in [nodes].files: not loaded"


async def test_a_folder_that_is_not_a_repository_is_checked_whole(tmp_path) -> None:
    folder = write(tmp_path / "plain", GOOD | {".venv/lib/x.py": "junk", "__pycache__/y.pyc": "junk"})
    assert working_files(folder) == ["demo_node.py", "wirefly-pack.toml"]
    assert (await check_folder(folder))["ok"]


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links need rights on Windows")
async def test_a_symbolic_link_in_the_working_tree_is_refused(tmp_path) -> None:
    folder = repo(tmp_path, GOOD)
    os.symlink("/etc/passwd", folder / "secrets.txt")
    p = await check_folder(folder)
    assert check(p, "links") == {"id": "links", "label": "No symbolic links", "state": "error", "detail": "secrets.txt is a symbolic link"}


async def test_head_needs_a_repository_root(tmp_path) -> None:
    with pytest.raises(CheckError, match="not the root of a git repository"):
        await check_folder(write(tmp_path / "plain", GOOD), head=True)
    with pytest.raises(CheckError, match="is not a folder"):
        await check_folder(tmp_path / "missing")


async def test_report_shows_marks_errors_warnings_and_where_the_rules_are(tmp_path) -> None:
    files = with_manifest({"bad_node.py": BAD_DEFAULT, "bare_node.py": NO_DOCSTRING})
    text = report(await check_folder(repo(tmp_path, files)), __version__)
    assert text.splitlines()[0] == "Pack demo-pack 1.0.0 — the working tree, uncommitted changes included"
    assert f"Wirefly {__version__}" in text.splitlines()[1]
    assert "  ✓ Manifest wirefly-pack.toml" in text and "  ✗ Node files (2 files, 3 nodes)" in text
    assert "      bad_node.py: Second.Config: default of 'image' breaks its own rule — required" in text
    assert "⚠ bare_node.py: Bare: add a docstring" in text
    assert text.splitlines()[-2] == "Not installable: 1 check failed"
    assert text.splitlines()[-1] == f"Rules: {DOCS}#nodes"


async def test_report_of_a_pack_without_manifest(tmp_path) -> None:
    text = report(await check_folder(repo(tmp_path, {"demo_node.py": node("x")})), __version__)
    assert text.startswith("Pack (no manifest)")
    assert "  ✗ Manifest wirefly-pack.toml" in text and "  – Name" in text
    assert text.endswith(f"Rules: {DOCS}#manifest")


# ---------------------------------------------------------------- the command


def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "wirefly.cli", "pack", "check", *args], cwd=cwd, capture_output=True, text=True, check=False)


def test_exit_codes(tmp_path) -> None:
    good = repo(tmp_path, GOOD)
    assert run(cwd=good).returncode == 0  # the current folder by default
    bad = write(tmp_path / "bad", {"demo_node.py": node("x"), "wirefly-pack.toml": manifest(files=["demo_node.py"], version="v?")})
    done = run(str(bad), cwd=tmp_path)
    assert done.returncode == 1 and "Not installable" in done.stdout
    done = run(str(tmp_path / "missing"), cwd=tmp_path)
    assert done.returncode == 2 and "is not a folder" in done.stderr


def test_json_leaves_out_code_and_paths(tmp_path) -> None:
    done = run("--json", cwd=repo(tmp_path, GOOD))
    data = json.loads(done.stdout)
    assert data["ok"] is True and data["checked"] == "working tree"
    assert "paths" not in data and "token" not in data and all("code" not in f for f in data["files"])
