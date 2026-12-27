"""Version control: a project in git, from the editor (status, commit, history, remote, push, pull)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly import vcs
from wirefly.server import create_app

pytestmark = pytest.mark.skipif(not vcs.available(), reason="git is not installed")


@pytest.fixture(autouse=True)
def no_user_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither the machine's nor the user's git config: the commits' identity is Wirefly's fallback."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)


def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def flows(*names: str) -> dict:
    nodes = [{"id": n, "type": "debug", "x": 0, "y": i * 40, "config": {"name": n}} for i, n in enumerate(names)]
    return {"tabs": [{"id": "main", "label": "Main", "nodes": nodes, "edges": []}]}


# ------------------------------------------------------------------ the module


def test_without_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vcs.shutil, "which", lambda _name: None)
    assert vcs.status(tmp_path) == {"available": False, "repository": False}
    with pytest.raises(vcs.GitError, match="not installed") as exc:
        vcs.init(tmp_path)
    assert exc.value.status == 501


def test_init_commit_log(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "wirefly.yaml").write_text("name: p\n")
    (root / "secrets.yaml").write_text("pw: x\n")
    assert vcs.status(root) == {"available": True, "repository": False}
    with pytest.raises(vcs.GitError, match="not in a git repository"):
        vcs.commit(root, "x")
    st = vcs.init(root)
    assert st["repository"] and st["own"] and not st["commits"] and st["remote"] == ""
    assert st["branch"] == "main"
    assert {"/secrets.yaml", "/auth.yaml"} <= set((root / ".gitignore").read_text().split())
    assert {c["path"] for c in st["changes"]} == {"wirefly.yaml", ".gitignore"}
    assert vcs.log(root) == []
    with pytest.raises(vcs.GitError, match="already in a git repository"):
        vcs.init(root)

    for bad in ("", "  \n"):
        with pytest.raises(vcs.GitError, match="write a message") as exc:
            vcs.commit(root, bad)
        assert exc.value.status == 422
    with pytest.raises(vcs.GitError, match="at most"):
        vcs.commit(root, "x" * (vcs.MAX_MESSAGE + 1))

    c = vcs.commit(root, "First flows", "alice")
    assert c["subject"] == "First flows" and c["author"] == "alice" and len(c["short"]) == 7
    assert sh(root, "log", "-1", "--format=%ae").strip() == "alice@wirefly.local"
    assert "secrets.yaml" not in sh(root, "ls-files")
    with pytest.raises(vcs.GitError, match="nothing to commit"):
        vcs.commit(root, "again")

    (root / "wirefly.yaml").write_text("name: q\n")
    (root / "flows").mkdir()
    (root / "flows" / "main.yaml").write_text("id: main\n")
    (root / ".gitignore").unlink()
    st = vcs.status(root)
    assert {(c["path"], c["change"]) for c in st["changes"]} == {
        ("wirefly.yaml", "modified"), ("flows/main.yaml", "added"), (".gitignore", "deleted"),
        ("secrets.yaml", "added"),  # the .gitignore is gone: shown, but the commit puts the .gitignore back first
    }
    vcs.commit(root, "Second", "bob o'Brien")  # the .gitignore comes back before the commit
    assert sh(root, "log", "-1", "--format=%an %ae").strip() == "bob o'Brien boboBrien@wirefly.local"
    assert [e["subject"] for e in vcs.log(root)] == ["Second", "First flows"]
    assert vcs.status(root)["changes"] == []


def test_a_tracked_secret_blocks_commits(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    sh(root, "init", "-q")
    (root / "secrets.yaml").write_text("pw: x\n")
    sh(root, "add", "secrets.yaml")
    sh(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "oops")
    assert vcs.status(root)["tracked_secrets"] == ["secrets.yaml"]
    (root / "a.yaml").write_text("a\n")
    with pytest.raises(vcs.GitError, match="git rm --cached secrets.yaml"):
        vcs.commit(root, "more")


def test_a_project_inside_a_larger_repository_commits_its_own_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    root = repo / "flows-project"
    root.mkdir(parents=True)
    sh(repo, "init", "-q")
    (repo / "other.txt").write_text("not the project\n")
    sh(repo, "add", "other.txt")  # staged by someone else: must not end in Wirefly's commit
    (root / "wirefly.yaml").write_text("name: p\n")
    st = vcs.status(root)
    assert st["repository"] and not st["own"] and Path(st["toplevel"]) == repo.resolve()
    assert [c["path"] for c in st["changes"]] == ["wirefly.yaml"]
    with pytest.raises(vcs.GitError, match="already"):
        vcs.init(root)
    vcs.commit(root, "project only")
    assert sh(repo, "show", "--name-only", "--format=", "HEAD").split() == [
        "flows-project/.gitignore", "flows-project/wirefly.yaml",
    ]
    assert "other.txt" in sh(repo, "diff", "--cached", "--name-only")
    assert [e["subject"] for e in vcs.log(root)] == ["project only"]


def test_remote_push_pull(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    root = tmp_path / "p"
    root.mkdir()
    vcs.init(root)
    with pytest.raises(vcs.GitError, match="set a remote"):
        vcs.push(root)
    with pytest.raises(vcs.GitError, match="URL") as exc:
        vcs.set_remote(root, "not a url")
    assert exc.value.status == 422
    assert vcs.set_remote(root, str(bare))["remote"] == str(bare)
    with pytest.raises(vcs.GitError, match="commit first"):
        vcs.push(root)
    (root / "a.yaml").write_text("1\n")
    vcs.commit(root, "one")
    st = vcs.push(root)
    assert st["upstream"] and (st["ahead"], st["behind"]) == (0, 0)

    # someone else pushes a commit
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    (other / "a.yaml").write_text("2\n")
    sh(other, "-c", "user.name=o", "-c", "user.email=o@o", "commit", "-qam", "two")
    sh(other, "push", "-q")
    sh(root, "fetch", "-q")
    assert vcs.status(root)["behind"] == 1

    (root / "b.yaml").write_text("local\n")
    with pytest.raises(vcs.GitError, match="commit the changes first"):
        vcs.pull(root)
    (root / "b.yaml").unlink()
    st = vcs.pull(root)
    assert (root / "a.yaml").read_text() == "2\n" and st["behind"] == 0

    # a remote that changed URL, then none
    assert vcs.set_remote(root, "https://example.com/x.git")["remote"] == "https://example.com/x.git"
    assert vcs.set_remote(root, "")["remote"] == ""
    assert vcs.set_remote(root, "")["remote"] == ""


def test_pull_without_upstream_sets_it(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    vcs.init(seed)
    (seed / "a.yaml").write_text("1\n")
    vcs.commit(seed, "one")
    vcs.set_remote(seed, str(bare))
    vcs.push(seed)

    root = tmp_path / "p"
    subprocess.run(["git", "clone", "-q", str(bare), str(root)], check=True)
    sh(root, "branch", "--unset-upstream")
    (seed / "a.yaml").write_text("2\n")
    vcs.commit(seed, "two")
    vcs.push(seed)
    assert not vcs.status(root)["upstream"]
    st = vcs.pull(root)
    assert (root / "a.yaml").read_text() == "2\n" and st["upstream"]


def test_a_push_that_needs_a_password_fails_instead_of_waiting(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    vcs.init(root)
    (root / "a").write_text("1")
    vcs.commit(root, "one")
    vcs.set_remote(root, "https://127.0.0.1:9/nobody.git")  # nothing listens there
    with pytest.raises(vcs.GitError):
        vcs.push(root)


# ------------------------------------------------------------------ API


def test_api_from_init_to_commit(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    with TestClient(create_app(root)) as c:
        assert c.put("/api/flows", json=flows("a")).status_code == 200
        st = c.get("/api/git").json()
        assert st["repository"] is False and "log" in st
        assert c.post("/api/git/init").json()["repository"] is True
        assert c.post("/api/git/init").status_code == 409
        assert c.post("/api/git/commit", json={"message": ""}).status_code == 422
        assert c.post("/api/git/commit", json={}).status_code == 422
        r = c.post("/api/git/commit", json={"message": "Flows"})
        assert r.status_code == 200 and r.json()["subject"] == "Flows"
        assert c.post("/api/git/commit", json={"message": "again"}).status_code == 409
        st = c.get("/api/git").json()
        assert st["changes"] == [] and [e["subject"] for e in st["log"]] == ["Flows"]
        assert c.put("/api/git/remote", json={"url": "bad url"}).status_code == 422
        assert c.post("/api/git/push").status_code == 409
        files = sh(root, "ls-files").split()
        assert "flows/main.yaml" in files and not any(f.startswith(("history/", "secrets", "auth")) for f in files)


def test_api_autocommit_on_deploy(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    with TestClient(create_app(root)) as c:
        c.post("/api/git/init")
        assert c.put("/api/flows", json=flows("a")).status_code == 200
        assert c.get("/api/git").json()["log"] == []  # off by default
        assert c.put("/api/settings", json={"git_autocommit": True}).json()["git_autocommit"] is True
        assert c.put("/api/flows", json=flows("a", "b")).status_code == 200
        log = c.get("/api/git").json()["log"]
        assert [e["subject"] for e in log] == ["Deploy"]
        assert c.put("/api/flows", json=flows("a", "b")).status_code == 200  # nothing changed: no empty commit
        assert len(c.get("/api/git").json()["log"]) == 1
        assert c.post("/api/history/" + c.get("/api/history").json()["entries"][-1]["id"] + "/restore").status_code == 200
        assert c.get("/api/git").json()["log"][0]["subject"].startswith("Deploy: restored the deploy of")


def test_api_autocommit_outside_a_repository_says_nothing(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        c.put("/api/settings", json={"git_autocommit": True})
        assert c.put("/api/flows", json=flows("a")).status_code == 200


def test_api_pull_runs_the_new_flows(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    root = tmp_path / "p"
    root.mkdir()
    app = create_app(root)
    with TestClient(app) as c:
        c.post("/api/git/init")
        assert c.put("/api/flows", json=flows("a")).status_code == 200
        c.post("/api/git/commit", json={"message": "a"})
        c.put("/api/git/remote", json={"url": str(bare)})
        assert c.post("/api/git/push").status_code == 200

        # another Wirefly adds a node and pushes
        other = tmp_path / "other"
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
        with TestClient(create_app(other)) as o:
            assert o.put("/api/flows", json=flows("a", "b")).status_code == 200
        sh(other, "-c", "user.name=o", "-c", "user.email=o@o", "commit", "-qam", "add b")
        sh(other, "add", "-A")
        sh(other, "-c", "user.name=o", "-c", "user.email=o@o", "commit", "-qm", "rest", "--allow-empty")
        sh(other, "push", "-q")

        rev = app.state.runtime.rev
        r = c.post("/api/git/pull").json()
        assert r["deploy"]["rev"] == rev + 1 and "b" in app.state.runtime.nodes
        assert [n["id"] for n in c.get("/api/flows").json()["tabs"][0]["nodes"]] == ["a", "b"]
        assert c.get("/api/history").json()["entries"][0]["note"].startswith("pulled ")
        assert "deploy" not in c.post("/api/git/pull").json()  # nothing new: nothing deployed again


# ------------------------------------------------------------------ SSH remotes


FAKE_SSH = """#!/bin/sh
# stands for ssh: notes its arguments, then runs the remote command here (git-receive-pack '<path>')
echo "$@" >> "$SSH_LOG"
while [ $# -gt 0 ]; do
  case "$1" in -o|-i|-p) shift 2 ;; -*) shift ;; *) break ;; esac
done
shift  # the host
exec sh -c "$*"
"""


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen is not installed")
def test_ssh_remote_pushes_with_the_project_deploy_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "wirefly.yaml").write_text("name: p\n")
    with pytest.raises(vcs.GitError, match="not in a git repository"):
        vcs.ssh_key(root)
    vcs.init(root)
    assert vcs.status(root)["ssh_key"] == ""

    key = vcs.ssh_key(root)["ssh_key"]
    assert key.startswith("ssh-ed25519 ") and key.endswith(" wirefly@p")
    assert vcs.ssh_key(root)["ssh_key"] == key  # made once
    assert (root / ".ssh" / "id_ed25519").stat().st_mode & 0o077 == 0
    assert "/.ssh/" in (root / ".gitignore").read_text().split()
    vcs.commit(root, "first")
    assert ".ssh/id_ed25519" not in sh(root, "ls-files")

    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH)
    (bin_dir / "ssh").chmod(0o755)
    log = tmp_path / "ssh.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("SSH_LOG", str(log))
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    vcs.set_remote(root, f"git@example.test:{bare}")
    assert vcs.push(root)["upstream"]
    assert sh(bare, "log", "--format=%s") == "first\n"
    used = log.read_text()
    assert f"-i {root / '.ssh' / 'id_ed25519'}" in used and "IdentitiesOnly=yes" in used
    assert f"UserKnownHostsFile={root / '.ssh' / 'known_hosts'}" in used and "StrictHostKeyChecking=accept-new" in used


def test_an_ssh_remote_without_ssh_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "wirefly.yaml").write_text("name: p\n")
    vcs.init(root)
    vcs.commit(root, "first")
    vcs.set_remote(root, "git@github.com:me/flows.git")
    which = shutil.which
    monkeypatch.setattr(vcs.shutil, "which", lambda name: None if name.startswith("ssh") else which(name))
    assert vcs.status(root)["ssh"] is False
    for action in (vcs.push, vcs.pull):
        with pytest.raises(vcs.GitError, match="ssh is not installed") as exc:
            action(root)
        assert exc.value.status == 501
    with pytest.raises(vcs.GitError, match="ssh-keygen not found"):
        vcs.ssh_key(root)


def test_api_ssh_key(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path))
    client.post("/api/git/init").raise_for_status()
    r = client.post("/api/git/ssh-key")
    if r.status_code == 501:
        pytest.skip("ssh-keygen is not installed")
    assert r.json()["ssh_key"].startswith("ssh-ed25519 ")
    assert client.get("/api/git").json()["ssh_key"] == r.json()["ssh_key"]


def test_a_remote_in_another_hash_algorithm_is_explained(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    vcs.init(root)
    (root / "a").write_text("1")
    vcs.commit(root, "one")
    bare = tmp_path / "remote.git"
    made = subprocess.run(["git", "init", "-q", "--bare", "--object-format=sha256", str(bare)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("this git cannot make a SHA-256 repository")
    vcs.set_remote(root, str(bare))
    with pytest.raises(vcs.GitError, match="remote repository stores its commits in SHA256, this one in SHA1"):
        vcs.push(root)


# ------------------------------------------------------------------ what a commit, or a pull, would change


def names(f: dict) -> list[str]:
    return [n["id"] for t in f["tabs"] for n in t["nodes"]]


def test_api_diff_of_the_files_with_the_last_commit(tmp_path: Path) -> None:
    root = tmp_path / "repo" / "house"  # a project inside a larger repository
    root.mkdir(parents=True)
    (root.parent / "flows").mkdir()
    (root.parent / "flows" / "other.yaml").write_text("id: other\nnodes: [{id: zz, type: debug}]\n")
    with TestClient(create_app(root)) as c:
        assert c.get("/api/git/diff").status_code == 409  # no repository yet
        sh(root.parent, "init", "-q")
        broker = {"id": "b", "type": "mqtt-broker", "x": 0, "y": 0, "config": {"name": "B", "password": "hidden-pw"}}
        code = {"id": "f", "type": "function", "x": 0, "y": 90, "config": {"code": "one = 1\n"}}
        env = {"id": "e", "type": "env", "x": 0, "y": 180, "config": {"vars": [{"name": "T", "value": "hidden-row", "secret": True}]}}
        first = {"tabs": [{"id": "main", "label": "Main", "nodes": [broker, code, env], "edges": []}]}
        assert c.put("/api/flows", json=first).status_code == 200
        d = c.get("/api/git/diff").json()
        assert d["from"]["tabs"] == [] and names(d["to"]) == ["b", "f", "e"]  # before the first commit
        assert "hidden" not in c.get("/api/git/diff").text

        sh(root.parent, "-c", "user.name=o", "-c", "user.email=o@o", "add", "-A", "flows")
        c.post("/api/git/commit", json={"message": "one"})
        same = c.get("/api/git/diff").json()
        assert same["from"]["tabs"] == same["to"]["tabs"] and same["files"] == []

        code["config"] = {"code": "two = 2\n"}
        first["tabs"][0]["nodes"] = [code, env]
        assert c.put("/api/flows", json=first).status_code == 200
        before = sh(root, "status", "--porcelain")
        d = c.get("/api/git/diff").json()
        assert names(d["from"]) == ["b", "f", "e"] and names(d["to"]) == ["f", "e"]
        assert d["from"]["tabs"][0]["nodes"][1]["config"]["code"] == "one = 1\n"
        assert d["to"]["tabs"][0]["nodes"][0]["config"]["code"] == "two = 2\n"
        assert {f["path"] for f in d["files"]} >= {"flows/main.yaml"}
        assert sh(root, "status", "--porcelain") == before

        (root / "flows" / "main.yaml").write_text("nodes: [")
        assert c.get("/api/git/diff").status_code == 422


def test_api_incoming_shows_a_pull_and_changes_nothing(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(bare)], check=True)
    root = tmp_path / "p"
    root.mkdir()
    app = create_app(root)
    with TestClient(app) as c:
        c.post("/api/git/init")
        assert c.post("/api/git/incoming").status_code == 409  # no remote
        c.put("/api/flows", json=flows("a"))
        c.put("/api/git/remote", json={"url": str(bare)})
        assert c.post("/api/git/incoming").status_code == 409  # no commit
        c.post("/api/git/commit", json={"message": "a"})
        assert c.post("/api/git/incoming").status_code == 409  # nothing on the remote
        c.post("/api/git/push")
        r = c.post("/api/git/incoming").json()
        assert (r["ahead"], r["behind"], r["files"]) == (0, 0, []) and r["from"] == r["to"]

        other = tmp_path / "other"
        subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
        with TestClient(create_app(other)) as o:
            o.put("/api/flows", json=flows("a", "b"))
            o.post("/api/git/commit", json={"message": "b"})
            assert o.post("/api/git/push").status_code == 200

        # a commit of our own too: only what the remote brings is shown
        c.put("/api/flows", json=flows("a", "mine"))
        c.post("/api/git/commit", json={"message": "mine"})
        head, rev = sh(root, "rev-parse", "HEAD"), app.state.runtime.rev
        r = c.post("/api/git/incoming").json()
        assert (r["ahead"], r["behind"]) == (1, 1)
        assert names(r["from"]) == ["a"] and names(r["to"]) == ["a", "b"]
        assert {f["path"]: f["change"] for f in r["files"]}["flows/main.yaml"] == "modified"
        assert (sh(root, "rev-parse", "HEAD"), app.state.runtime.rev) == (head, rev)


def test_a_version_with_a_link_out_of_the_project_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "p"
    (root / "flows").mkdir(parents=True)
    (tmp_path / "outside.yaml").write_text("id: x\nlabel: private\nnodes: []\n")
    (root / "flows" / "x.yaml").symlink_to("../../outside.yaml")
    sh(root, "init", "-q")
    vcs.commit(root, "a link")
    into = tmp_path / "into"
    into.mkdir()
    with pytest.raises(vcs.GitError, match="could not be read"):
        vcs.export(root, "HEAD", into)
