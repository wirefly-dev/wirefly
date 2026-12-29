"""Backups: what goes in the zip, what is encrypted, and a restoration that never leaves half a project."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from wirefly import backup as b
from wirefly.auth.roles import allowed
from wirefly.server import create_app

PHRASE = "correct horse"
FILES = {
    "wirefly.yaml": "name: home\nflows:\n- f1\n",
    "dashboard.yaml": "pages: [Home]\n",
    "flows/f1.yaml": "id: f1\nlabel: F\nnodes:\n- {id: d, type: debug, x: 0, y: 0, config: {}}\n",
    "nodes/mine.py": "# a node\n",
    "nodes/packs/packs.yaml": "linky: {url: 'https://example.org/x.git', commit: abc}\n",
    "nodes/packs/linky/linky_nodes.py": "X = 1\n",
    "context/context.json": '{"global": {"n": 1}, "flows": {}, "nodes": {}}',
    "charts/c1.json": "{}",
}
SECRET = {
    "secrets.yaml": "d: {password: s3cret}\n",
    "auth.yaml": "users: {}\n",
    "history/1234567890123.json": '{"s3cret": 1}',
    ".ssh/id": "s3cret key",
    "homekit/state.json": "s3cret pairing",
}
SKIPPED = {
    "nodes/packs/.deps/linky/x/lib.py": "",
    "nodes/__pycache__/mine.pyc": "",
    "backups/auto-old.zip": "",
    ".before-restore-1/secrets.yaml": "s3cret",
}
IGNORE = "/context/\n/charts/\n/history/\n/secrets.yaml\n/homekit/\n/nodes/packs/.deps/\n"


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): p.read_text() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    write(root, {**FILES, **SECRET, **SKIPPED, ".gitignore": IGNORE})
    return root


@pytest.fixture
def full(home: Path, tmp_path: Path) -> Path:
    b.create(home, tmp_path / "full.zip", PHRASE)
    return tmp_path / "full.zip"


# ------------------------------------------------------------------ the zip


def test_without_a_passphrase_no_secret_is_written(home: Path, tmp_path: Path) -> None:
    about = b.create(home, tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        names = {n for n in z.namelist() if not n.endswith("/")}
        assert names == {b.MANIFEST, "project/.gitignore", *(f"project/{n}" for n in FILES)}
        assert not any(b"s3cret" in z.read(n) for n in names)
        assert not any(n.split("/")[1] in (".ssh", "homekit", "history") for n in z.namelist() if "/" in n)
    assert (about["private"], about["left_out"], about["files"]) == (False, len(SECRET), len(FILES) + 1)
    assert stat.S_IMODE((tmp_path / "b.zip").stat().st_mode) == 0o600


def test_with_a_passphrase_they_are_encrypted_even_their_names(full: Path) -> None:
    assert b"s3cret" not in full.read_bytes()
    with zipfile.ZipFile(full) as z:
        assert not any("secrets" in n or "homekit" in n for n in z.namelist())
        assert b.SEALED in z.namelist()


def test_credentials_in_a_repository_address_are_private(home: Path, tmp_path: Path) -> None:
    write(home, {".git/config": "url = https://me:s3cret@example.org/x.git", "nodes/packs/linky/.git/config": "url = https://example.org/x"})
    b.create(home, tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        assert "project/.git/config" not in z.namelist() and "project/nodes/packs/linky/.git/config" in z.namelist()


@pytest.mark.parametrize(
    ("line", "path", "private"),
    [
        ("/data/", "data/x", True),
        ("/data/", "flows/data/x", False),
        ("*.key", "nodes/a.key", True),
        ("passwords.txt", "nodes/passwords.txt", True),
        ("nodes/x", "nodes/x/y.py", True),
        ("# data", "data/x", False),
        ("/context/", "context/context.json", False),
    ],
)
def test_what_is_kept_out_of_git_is_private(home: Path, line: str, path: str, private: bool) -> None:
    (home / ".gitignore").write_text(line + "\n")
    assert b._private(b.PurePosixPath(path), b._ignored(home)) is private


def test_a_short_passphrase_and_a_failure_leave_nothing(home: Path, tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / "out"
    out.mkdir()
    with pytest.raises(b.BackupError, match="8 characters"):
        b.create(home, out / "b.zip", "short")
    monkeypatch.setattr(b, "MAX_SIZE", 10)
    with pytest.raises(b.BackupError, match="larger"):
        b.create(home, out / "b.zip")
    assert list(out.iterdir()) == []


# ------------------------------------------------------------------ restore


def test_on_a_new_machine_everything_comes_back(full: Path, tmp_path: Path) -> None:
    new = tmp_path / "new"
    b.stage(new, full, PHRASE)
    assert b.staged(new) and not (new / "flows").exists()  # nothing in place before the start
    b.apply_staged(new)
    found = {k: v for k, v in tree(new).items() if not k.startswith(".before") and k != ".gitignore"}
    assert found == {**FILES, **SECRET}
    assert stat.S_IMODE((new / "secrets.yaml").stat().st_mode) == 0o600
    assert stat.S_IMODE((new / ".ssh").stat().st_mode) == 0o700
    assert b.staged(new) is None and not (new / b.STAGED).exists()


def test_what_it_replaces_is_kept_and_out_of_git(home: Path, full: Path) -> None:
    write(home, {"flows/f2.yaml": "id: f2\n", "secrets.yaml": "changed"})
    b.stage(home, full, PHRASE)
    b.apply_staged(home)
    assert not (home / "flows/f2.yaml").exists() and (home / "secrets.yaml").read_text() == SECRET["secrets.yaml"]
    (before,) = [p for p in home.glob(".before-restore-*") if p.name != ".before-restore-1"]
    assert (before / "flows/f2.yaml").exists() and (before / "secrets.yaml").read_text() == "changed"
    assert (home / "nodes/packs/.deps/linky/x/lib.py").exists()  # not installed again
    assert (home / "backups/auto-old.zip").exists()
    lines = (home / ".gitignore").read_text().splitlines()
    assert {"/.before-restore-*/", "/backups/", "/.restore*/"} <= set(lines)


def test_without_its_private_files_those_of_the_project_stay(home: Path, tmp_path: Path) -> None:
    b.create(home, tmp_path / "b.zip")
    write(home, {"auth.yaml": "mine", "dashboard.yaml": "pages: [New]"})
    b.stage(home, tmp_path / "b.zip")
    b.apply_staged(home)
    assert (home / "auth.yaml").read_text() == "mine" and (home / "homekit/state.json").exists()
    assert (home / "dashboard.yaml").read_text() == FILES["dashboard.yaml"]


def test_the_passphrase(home: Path, full: Path) -> None:
    before = tree(home)
    for phrase, text in (("", "needs its passphrase"), ("wrong horse", "wrong passphrase")):
        with pytest.raises(b.BackupError, match=text):
            b.stage(home, full, phrase)
        assert b.staged(home) is None
    assert {k: v for k, v in tree(home).items() if k != ".gitignore"} == {k: v for k, v in before.items() if k != ".gitignore"}
    assert b.stage(home, full, without_private=True)["private"] is False  # lost: the rest can still be had


def test_a_passphrase_for_a_backup_that_has_none_is_said(home: Path, tmp_path: Path) -> None:
    b.create(home, tmp_path / "b.zip")
    with pytest.raises(b.BackupError, match="has no passphrase"):
        b.stage(home, tmp_path / "b.zip", PHRASE)
    assert b.staged(home) is None


def bad_zip(path: Path, name: str, data: str = "x", **about) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(b.MANIFEST, json.dumps({"format": 1, "wirefly": "0.1.0", "created": "x", **about}))
        z.writestr("project/wirefly.yaml", "name: x")
        z.writestr(name, data)
    return path


@pytest.mark.parametrize(
    "name", ["project/../../evil", "project//etc/evil", "project/a/../b", "project/./a", "project/backups/x", "project/.restore/restore.json"]
)
def test_an_entry_that_would_leave_the_project_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(b.BackupError, match="not a safe backup"):
        b.stage(tmp_path / "new", bad_zip(tmp_path / "b.zip", name))
    assert not (tmp_path / "evil").exists() and b.staged(tmp_path / "new") is None


def test_what_is_not_a_backup_is_refused(tmp_path: Path, full: Path, monkeypatch) -> None:
    new = tmp_path / "new"
    (tmp_path / "t.zip").write_text("hello")
    with zipfile.ZipFile(tmp_path / "other.zip", "w") as z:
        z.writestr("a", "b")
    for name in ("t.zip", "other.zip"):
        with pytest.raises(b.BackupError, match="not a Wirefly backup"):
            b.stage(new, tmp_path / name)
    for about in ({"format": 2}, {"wirefly": "99.0.0"}):
        with pytest.raises(b.BackupError, match="update Wirefly first"):
            b.stage(new, bad_zip(tmp_path / "b.zip", "project/a", **about))
    with pytest.raises(b.BackupError, match=r"flows/a.yaml cannot be read"):
        b.stage(new, bad_zip(tmp_path / "b.zip", "project/flows/a.yaml", "a: [b"))
    raw = bytearray(full.read_bytes())
    at = raw.index(b"project/flows/f1.yaml") + 30
    raw[at : at + 20] = b"\0" * 20
    (tmp_path / "cut.zip").write_bytes(raw)
    with pytest.raises(b.BackupError, match="damaged"):
        b.stage(new, tmp_path / "cut.zip", PHRASE)
    monkeypatch.setattr(b, "MAX_SIZE", 10)
    with pytest.raises(b.BackupError, match="unpacks to more"):
        b.stage(new, full, PHRASE)
    assert b.staged(new) is None


@pytest.mark.parametrize("stop", range(1, 22))
def test_cut_short_anywhere_it_ends_at_the_next_start(home: Path, full: Path, monkeypatch, stop: int) -> None:
    """The power goes at the nth file moved: the next start finishes the job, and nothing is lost."""
    write(home, {"flows/f2.yaml": "id: f2\n"})
    b.stage(home, full, PHRASE)
    real, count = Path.rename, 0

    class Cut(BaseException):
        pass

    def rename(self: Path, target: Path) -> Path:
        nonlocal count
        count += 1
        if count == stop:
            raise Cut
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    try:
        b.apply_staged(home)
    except Cut:
        monkeypatch.setattr(Path, "rename", real)
        b.apply_staged(home)
    now = tree(home)
    assert {k: now.get(k) for k in {**FILES, **SECRET}} == {**FILES, **SECRET}
    assert "flows/f2.yaml" not in now and any(k.endswith("/flows/f2.yaml") for k in now)


@pytest.mark.parametrize("stop", range(1, 22))
def test_when_a_file_cannot_be_moved_the_project_is_put_back(home: Path, full: Path, monkeypatch, stop: int) -> None:
    write(home, {"flows/f2.yaml": "id: f2\n"})
    (home / "dashboard.yaml").unlink()  # the backup has one: it must not stay
    old = {k: v for k, v in tree(home).items() if k != ".gitignore"}
    b.stage(home, full, PHRASE)
    real, count = Path.rename, 0

    def rename(self: Path, target: Path) -> Path:
        nonlocal count
        count += 1
        if count == stop:
            raise PermissionError("no")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    b.apply_staged(home)
    if count >= stop:
        assert {k: v for k, v in tree(home).items() if k != ".gitignore"} == old
    assert b.staged(home) is None


@pytest.mark.skipif(not shutil.which("git"), reason="git is not installed")
def test_a_git_repository_still_works_once_restored(home: Path, tmp_path: Path) -> None:
    def git(root: Path, *args: str) -> str:
        return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", *args], cwd=root, check=True, capture_output=True, text=True).stdout

    git(home, "init", "-q")
    git(home, "add", "wirefly.yaml")
    git(home, "commit", "-qm", "one")
    git(home, "gc", "-q")  # leaves .git/refs empty: git wants the folder all the same
    b.create(home, tmp_path / "b.zip")
    b.stage(tmp_path / "new", tmp_path / "b.zip")
    b.apply_staged(tmp_path / "new")
    assert "one" in git(tmp_path / "new", "log", "--oneline")


# ------------------------------------------------------------------ every night


async def test_nightly(home: Path, monkeypatch) -> None:
    shutil.rmtree(home / "backups")
    events: list[dict] = []
    on = False
    nightly = b.NightlyBackup(home, lambda: on, events.append)
    now = datetime.now()
    await nightly.tick(now)
    assert b.automatic(home) == []
    on = True
    await nightly.tick(now)  # none since last night: late, but made
    await nightly.tick(now)
    (made,) = b.automatic(home)
    with zipfile.ZipFile(made) as z:
        assert b.SEALED not in z.namelist()
    await b.NightlyBackup(home, lambda: True, events.append).tick(now)  # after a restart: not again
    assert len(b.automatic(home)) == 1
    os.utime(made, ((now - timedelta(days=2)).timestamp(),) * 2)
    monkeypatch.setenv(b.PASSPHRASE_ENV, "short")
    again = b.NightlyBackup(home, lambda: True, events.append)
    await again.tick(now)
    await again.tick(now)
    assert [(e["level"], e["admins"]) for e in events] == [("error", True)]  # said once, not every ten minutes


def test_only_the_newest_automatic_ones_are_kept(home: Path, monkeypatch) -> None:
    write(home, {**{f"backups/auto-wirefly-2020-01-0{i}-030000.zip": "" for i in range(1, 9)}, "backups/mine.zip": ""})
    (home / "backups/auto-old.zip").unlink()
    monkeypatch.setenv(b.PASSPHRASE_ENV, PHRASE)
    made = b.create_automatic(home)
    kept = b.automatic(home)
    assert len(kept) == b.KEEP and kept[0] == made and (home / "backups/mine.zip").exists()
    with zipfile.ZipFile(made) as z:
        assert b.SEALED in z.namelist()


def test_the_night() -> None:
    assert b.last_night(datetime(2026, 1, 2, 4)) == datetime(2026, 1, 2, 3)
    assert b.last_night(datetime(2026, 1, 2, 2)) == datetime(2026, 1, 1, 3)


# ------------------------------------------------------------------ the API and the command


def test_the_api_from_one_wirefly_to_another(home: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv(b.PASSPHRASE_ENV, raising=False)
    (home / "nodes/packs/packs.yaml").unlink()
    phrase = "clé très secrète"
    with TestClient(create_app(home)) as c:
        assert c.post("/api/backup", json={"passphrase": "short"}).status_code == 422
        r = c.post("/api/backup", json={"passphrase": phrase})
        assert r.status_code == 200 and "wirefly-" in r.headers["content-disposition"]
        assert c.get("/api/backup").json()["waiting"] is None
    new = tmp_path / "new"
    with TestClient(create_app(new)) as c:
        url = "/api/backup/restore"

        def restore(**asked) -> httpx.Response:
            return c.post(url, content=json.dumps(asked).encode() + b"\n" + r.content)

        for body in (b"", b"nope", b"nope\n", b"x" * 20_000, b"x" * 20_000 + b"\n", b"{}\n", b"{}\nnope", r.content):
            assert c.post(url, content=body).status_code == 422
        assert "s3cret" not in c.post(url, content=b'{"passphrase": ["s3cret"]}\n').text
        assert "needs its passphrase" in restore().json()["detail"]
        assert "wrong passphrase" in restore(passphrase="wrong horse").json()["detail"]
        assert c.get("/api/backup").json()["waiting"] is None
        ok = restore(passphrase=phrase)
        assert ok.status_code == 200 and ok.json()["private"] is True
        assert c.get("/api/backup").json()["waiting"]["private"] is True
        assert c.get("/api/flows").json()["tabs"] == []  # the running project is not touched
        assert c.delete(url).status_code == 200 and c.get("/api/backup").json()["waiting"] is None
        assert restore(without_private=True).json()["private"] is False
    with TestClient(create_app(new)) as c:  # restarted
        assert [t["id"] for t in c.get("/api/flows").json()["tabs"]] == ["f1"]
        assert c.get("/api/context/global").status_code == 200 and '"n": 1' in (new / "context/context.json").read_text()


def test_admins_only() -> None:
    for role in ("dashboard", "view"):
        for method, path in (("GET", "/api/backup"), ("POST", "/api/backup"), ("POST", "/api/backup/restore"), ("DELETE", "/api/backup/restore")):
            assert not allowed(role, method, path)


def test_the_command(home: Path, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != b.PASSPHRASE_ENV}

    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        code = "from wirefly.cli import main; main()"
        return subprocess.run([sys.executable, "-c", code, *args], cwd=tmp_path, env=env, input=stdin, capture_output=True, text=True, check=False)

    assert "no passphrase" in run("backup", "home").stderr
    assert "not a Wirefly project" in run("backup", "nowhere", stdin=PHRASE).stderr
    out = run("backup", "home", "-o", "b.zip", stdin=PHRASE + "\n")
    assert out.returncode == 0 and "encrypted" in out.stdout
    shutil.rmtree(home / "backups")
    assert run("backup", "home", "-o", "home/backups/mine.zip", "--without-secrets").returncode == 0
    assert (home / "backups/mine.zip").exists() and "/backups/" in (home / ".gitignore").read_text().splitlines()
    assert run("restore", "b.zip", "new", stdin="wrong horse").returncode == 1
    out = run("restore", "b.zip", "new", stdin=PHRASE)
    assert out.returncode == 0 and "Start Wirefly" in out.stdout
    b.apply_staged(tmp_path / "new")
    assert (tmp_path / "new/secrets.yaml").read_text() == SECRET["secrets.yaml"]


@pytest.mark.parametrize("mode", ["delete", "wal"])
def test_a_database_being_written_is_copied_whole(home: Path, tmp_path: Path, mode: str) -> None:
    (home / "measures").mkdir()
    write(home, {"measures/notes-wal": "beside no database"})
    db = sqlite3.connect(home / "measures" / "measures.db")
    db.execute(f"PRAGMA journal_mode={mode}")
    db.execute("PRAGMA cache_size=1")  # what is not committed reaches the disk too
    db.execute("CREATE TABLE m (v TEXT)")
    db.executemany("INSERT INTO m VALUES (?)", [("kept" * 500,)] * 50)
    db.commit()
    if mode == "wal":
        db.executemany("INSERT INTO m VALUES (?)", [("half" * 500,)] * 50)  # a write in progress
    b.create(home, tmp_path / "b.zip")
    db.rollback()
    db.close()
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        names = [n for n in z.namelist() if "measures/" in n]
        assert sorted(names) == ["project/measures/", "project/measures/measures.db", "project/measures/notes-wal"]
        z.extractall(tmp_path / "out")
    copy = sqlite3.connect(tmp_path / "out" / "project" / "measures" / "measures.db")
    assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert copy.execute("SELECT COUNT(*), MIN(v) FROM m").fetchone() == (50, "kept" * 500)
    copy.close()


def test_a_damaged_database_does_not_stop_the_backup(home: Path, tmp_path: Path) -> None:
    broken = b.SQLITE + b"\xff" * 5000
    (home / "measures").mkdir()
    (home / "measures" / "measures.db").write_bytes(broken)
    b.create(home, tmp_path / "b.zip")
    with zipfile.ZipFile(tmp_path / "b.zip") as z:
        assert z.read("project/measures/measures.db") == broken
