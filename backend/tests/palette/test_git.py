"""Packs from a git repository (palette/git.py) over the API.

The repositories are local: a bare repository made in tmp_path is the "remote", its URL is its path
(no network). Commits are published from a working copy by the helpers below.
"""

from __future__ import annotations

import subprocess
import tempfile
import textwrap
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.palette import tokens
from wirefly.palette.git import pack_name
from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.studio.service import PACK_NAME_RE

PREVIEW = "/api/palette/install/git/preview"
INSTALL = "/api/palette/install/git"
PACKS = "/api/palette/packs"


def node(type_: str, label: str = "Pack node") -> str:
    return textwrap.dedent(
        f'''
        from wirefly.node import Node

        class PackNode(Node):
            """A node of a test pack."""
            type = {type_!r}
            label = {label!r}

            async def on_message(self, msg, send):
                await send(msg)
        '''
    ).lstrip("\n")


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    """The bare repository a pack is installed from: https://… in real life, a path here."""
    bare = tmp_path / "remote" / "demo-pack.git"
    bare.parent.mkdir()
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    return bare


def author(tmp_path: Path, bare: Path) -> Path:
    work = tmp_path / "author"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(bare))
    return work


def publish(work: Path, files: dict[str, str | None], branch: str = "main", message: str = "change") -> str:
    """Write (or, for None, delete) the files, commit and push to `branch`. Returns the commit."""
    for name, code in files.items():
        if code is None:
            (work / name).unlink(missing_ok=True)
        else:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(code)
    git(work, "add", "-A")
    git(work, "commit", "-q", "--allow-empty", "-m", message)
    git(work, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
    return git(work, "rev-parse", "HEAD")


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(tmp_path, registry=default_registry())) as c:
        yield c


def palette(client: TestClient) -> dict[str, dict]:
    return {t["type"]: t for t in client.get("/api/node-types").json()}


def install_demo(client: TestClient, tmp_path: Path, upstream: Path, files: dict[str, str]) -> dict:
    """Preview then install the pack at `upstream` from its default branch; returns the install's answer."""
    work = author(tmp_path, upstream)
    publish(work, files)
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    r = client.post(INSTALL, json={"token": p["token"]})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------- install / preview


def test_git_preview_and_install(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    commit = publish(work, {"demo_node.py": node("demo-pack-node", "Demo pack node"), "README.md": "docs\n"})

    r = client.post(PREVIEW, json={"url": str(upstream)})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["kind"] == "git"
    assert p["name"] == "demo-pack"
    assert p["url"] == str(upstream)
    assert p["commit"] == commit
    assert p["ok"] is True
    assert p["token"]
    assert p["warning"]
    assert "ref" not in p
    assert [f["file"] for f in p["files"]] == ["demo_node.py"]
    assert [n["type"] for n in p["files"][0]["nodes"]] == ["demo-pack-node"]
    assert not (tmp_path / "nodes" / "packs" / "demo-pack").exists()  # a preview installs nothing
    assert "demo-pack-node" not in palette(client)

    r = client.post(INSTALL, json={"token": p["token"]})
    assert r.status_code == 200, r.text
    assert r.json() == {"pack": "demo-pack", "types": ["demo-pack-node"]}
    pack_dir = tmp_path / "nodes" / "packs" / "demo-pack"
    assert (pack_dir / "demo_node.py").exists()
    assert (pack_dir / ".git").is_dir()
    assert palette(client)["demo-pack-node"]["source"] == "pack"
    assert palette(client)["demo-pack-node"]["pack"] == "demo-pack"

    (pack,) = client.get(PACKS).json()
    assert pack["pack"] == "demo-pack"
    assert pack["url"] == str(upstream)
    assert pack["ref"] is None
    assert pack["commit"] == commit
    assert isinstance(pack["installed"], float)
    assert pack["files"] == ["demo_node.py"]
    assert pack["types"] == ["demo-pack-node"]
    assert pack["problems"] == {}

    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 409  # single use


def test_git_preview_reports_problems_and_installs_nothing(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(
        work,
        {"good_node.py": node("good-node"), "broken.py": "def oops(:\n", "shadow.py": node("debug", "Shadow")},
    )

    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert p["ok"] is False
    by_file = {f["file"]: f for f in p["files"]}
    assert by_file["good_node.py"]["ok"] is True
    assert by_file["broken.py"]["ok"] is False
    assert by_file["broken.py"]["problems"][0]["line"] == 1
    assert by_file["shadow.py"]["ok"] is False
    assert any("already used by a builtin" in pr["message"] for pr in by_file["shadow.py"]["problems"])

    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 422
    assert not (tmp_path / "nodes" / "packs" / "demo-pack").exists()
    assert not (tmp_path / "nodes" / "packs" / "packs.yaml").exists()
    assert client.get(PACKS).json() == []
    assert "good-node" not in palette(client)


def test_git_ref_branch(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, {"main_node.py": node("main-node")})
    git(work, "checkout", "-q", "-b", "beta")
    beta = publish(work, {"beta_node.py": node("beta-node"), "main_node.py": None}, branch="beta")

    p = client.post(PREVIEW, json={"url": str(upstream), "ref": "beta"}).json()
    assert p["ref"] == "beta"
    assert p["commit"] == beta
    assert [f["file"] for f in p["files"]] == ["beta_node.py"]
    assert client.post(INSTALL, json={"token": p["token"]}).json()["types"] == ["beta-node"]
    (pack,) = client.get(PACKS).json()
    assert pack["ref"] == "beta"

    default = client.post(PREVIEW, json={"url": str(upstream)}).json()  # no ref: the default branch
    assert [f["file"] for f in default["files"]] == ["main_node.py"]


# ------------------------------------------------------------- update


def test_update_preview_and_install(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, {"demo_node.py": node("demo-pack-node", "Version one")})
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200
    new = publish(work, {"demo_node.py": node("demo-pack-node", "Version two")})

    u = client.post(f"{PACKS}/demo-pack/update/preview")
    assert u.status_code == 200, u.text
    up = u.json()
    assert up["kind"] == "update"
    assert up["name"] == "demo-pack"
    assert up["commit"] == new
    assert up["ok"] is True
    assert up["changed"] == ["demo_node.py"]
    assert up["removed_types"] == []
    assert "Version two" in up["files"][0]["code"]
    assert palette(client)["demo-pack-node"]["label"] == "Version one"  # nothing changes before the install

    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]})
    assert r.status_code == 200, r.text
    assert r.json() == {"pack": "demo-pack", "commit": new, "types": ["demo-pack-node"], "restart": False}
    assert palette(client)["demo-pack-node"]["label"] == "Version two"
    (pack,) = client.get(PACKS).json()
    assert pack["commit"] == new
    assert "Version two" in (tmp_path / "nodes" / "packs" / "demo-pack" / "demo_node.py").read_text()


def test_update_preview_lists_removed_types(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, {"keep_node.py": node("keep-node"), "gone_node.py": node("gone-node")})
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200
    publish(work, {"gone_node.py": None})

    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["removed_types"] == ["gone-node"]
    assert up["changed"] == ["gone_node.py"]
    assert [f["file"] for f in up["files"]] == ["keep_node.py"]

    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]})
    assert r.status_code == 200, r.text
    assert "gone-node" not in palette(client)
    assert palette(client)["keep-node"]["source"] == "pack"


# ------------------------------------------------------------- remove


def test_remove_pack(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    install_demo(client, tmp_path, upstream, {"demo_node.py": node("demo-pack-node")})
    assert "demo-pack-node" in palette(client)

    assert client.delete(f"{PACKS}/demo-pack").json() == {"ok": True, "restart": False}
    assert not (tmp_path / "nodes" / "packs" / "demo-pack").exists()
    assert "demo-pack-node" not in palette(client)
    assert client.get(PACKS).json() == []
    assert "demo-pack" not in (tmp_path / "nodes" / "packs" / "packs.yaml").read_text()
    assert client.delete(f"{PACKS}/demo-pack").status_code == 404


# ------------------------------------------------------- refusals & errors


def test_bad_url_and_dash_url(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    for body in [
        {"url": "--upload-pack=touch /tmp/x"},  # an option, not a repository
        {"url": "-x"},
        {"url": str(upstream), "ref": "--orphan"},
        {"url": str(tmp_path / "does-not-exist.git")},  # git refuses: a 400 with its message
    ]:
        r = client.post(PREVIEW, json=body)
        assert r.status_code == 400, (body, r.text)
    assert client.post(f"{PACKS}/nope/update/preview").status_code == 404
    assert client.delete(f"{PACKS}/nope").status_code == 404
    assert client.delete(f"{PACKS}/Bad-Name").status_code == 400


def test_git_missing(client: TestClient, upstream: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "no-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    r = client.post(PREVIEW, json={"url": str(upstream)})
    assert r.status_code == 503
    assert "git" in r.json()["detail"]


@pytest.mark.parametrize(
    ("url", "taken", "name"),
    [
        ("https://example.com/team/Demo.git", set(), "demo"),
        ("git@host:user/My_Pack.git", set(), "my_pack"),
        ("https://example.com/a.b.c.git/", set(), "a-b-c"),
        ("https://example.com/1-tools", set(), "tools"),
        ("https://example.com/---", set(), "pack"),
        ("https://example.com/" + "a" * 100 + ".git", set(), "a" * 64),
        ("https://example.com/demo.git", {"demo"}, "demo-2"),
        ("https://example.com/demo.git", {"demo", "demo-2"}, "demo-3"),
    ],
)
def test_pack_name_rules(url: str, taken: set[str], name: str) -> None:
    got = pack_name(url, taken)
    assert got == name
    assert PACK_NAME_RE.match(got)


def test_expired_git_preview_folder_is_deleted(tmp_path: Path, upstream: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))  # the previews' folder goes under it
    clock = {"now": 1000.0}
    monkeypatch.setattr(tokens, "time", types.SimpleNamespace(monotonic=lambda: clock["now"]))
    work = author(tmp_path, upstream)
    publish(work, {"demo_node.py": node("demo-pack-node")})

    project = tmp_path / "project"
    project.mkdir()
    with TestClient(create_app(project, registry=default_registry())) as client:
        assert client.post(PREVIEW, json={"url": str(upstream)}).status_code == 200
        (first,) = (scratch / "wirefly-palette").iterdir()
        clock["now"] += 601  # the first preview expires; the next use of the store deletes its folder
        assert client.post(PREVIEW, json={"url": str(upstream)}).status_code == 200
        remaining = list((scratch / "wirefly-palette").iterdir())
        assert len(remaining) == 1
        assert not first.exists()


def test_ext_transport_never_runs_a_command(client: TestClient, tmp_path: Path) -> None:
    """git's ext:: transport runs a program: it is never allowed, whatever the machine's git config."""
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {tmp_path / 'pwned'}\n")
    script.chmod(0o755)
    r = client.post(PREVIEW, json={"url": f"ext::{script}"})
    assert r.status_code == 400, r.text
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("repo", ["wirefly", "bluenode"])
def test_a_repository_named_wirefly_gets_another_pack_name(client: TestClient, tmp_path: Path, repo: str) -> None:
    """wirefly/<name> (bluenode/<name> before the rename) are Wirefly's own widgets: no pack takes either name."""
    bare = tmp_path / "remote" / f"{repo}.git"
    bare.parent.mkdir()
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    work = author(tmp_path, bare)
    publish(work, {"demo_node.py": node("demo-pack-node")})
    p = client.post(PREVIEW, json={"url": str(bare)}).json()
    assert p["name"] == f"{repo}-2"
