"""Pack updates (palette/updates.py): each pack's repository asked for a newer commit, now and then."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from wirefly.palette import updates as updates_mod
from wirefly.palette.updates import UpdateChecker, latest_of

from .test_git import INSTALL, PACKS, PREVIEW, author, client, git, node, publish, upstream, with_manifest  # noqa: F401 (fixtures)

UPDATES = "/api/palette/updates"
CHECK = "/api/palette/updates/check"
FILES = {"demo_node.py": node("demo-pack-node")}


def install(client: TestClient, url: Path, ref: str | None = None) -> None:
    p = client.post(PREVIEW, json={"url": str(url), **({"ref": ref} if ref else {})}).json()
    assert client.post(INSTALL, json={"token": p["token"]}).status_code == 200


# ------------------------------------------------------------- ls-remote


def test_latest_of_reads_branches_and_peeled_tags() -> None:
    listing = "\n".join(
        [
            "aaa\tHEAD",
            "bbb\trefs/heads/dev",
            "ccc\trefs/tags/v1",
            "ddd\trefs/tags/v1^{}",
            "eee\trefs/remotes/origin/dev",
        ]
    )
    assert latest_of(listing, None) == "aaa"
    assert latest_of(listing, "dev") == "bbb"
    assert latest_of(listing, "v1") == "ddd"  # the commit an annotated tag points at
    assert latest_of(listing, "0123abc") is None  # a commit id: no branch of that name, no update
    assert latest_of("", None) is None


# ------------------------------------------------------------- over the API


def test_nothing_checked_until_asked(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    commit = publish(work, with_manifest(FILES))
    install(client, upstream)
    snap = client.get(UPDATES).json()
    assert snap["checked"] is None and snap["every"] == 86400  # the default: once a day
    assert snap["packs"]["demo-pack"] == {"installed": commit, "latest": None, "error": None, "available": False}


def test_a_newer_commit_is_an_update_until_installed(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    first = publish(work, with_manifest(FILES))
    install(client, upstream)
    snap = client.post(CHECK).json()
    assert snap["checked"] is not None and not snap["checking"]
    assert snap["packs"]["demo-pack"] == {"installed": first, "latest": first, "error": None, "available": False}

    second = publish(work, with_manifest({**FILES, "README.md": "new\n"}))
    pack = client.post(CHECK).json()["packs"]["demo-pack"]
    assert pack["latest"] == second and pack["available"]
    assert client.get(UPDATES).json()["packs"]["demo-pack"]["available"]  # kept for the next editor

    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).status_code == 200
    assert client.get(UPDATES).json()["packs"]["demo-pack"] == {"installed": second, "latest": second, "error": None, "available": False}


def test_a_pack_follows_its_own_branch(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest(FILES))
    publish(work, with_manifest(FILES), branch="dev")
    install(client, upstream, ref="dev")
    publish(work, with_manifest({**FILES, "README.md": "main only\n"}))  # main moves: not this pack's branch
    assert not client.post(CHECK).json()["packs"]["demo-pack"]["available"]
    newer = publish(work, with_manifest({**FILES, "README.md": "dev too\n"}), branch="dev")
    pack = client.post(CHECK).json()["packs"]["demo-pack"]
    assert pack["available"] and pack["latest"] == newer


def test_an_unreachable_repository_is_an_error_not_an_update(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest(FILES))
    install(client, upstream)
    git(tmp_path / "nodes" / "packs" / "demo-pack", "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    pack = client.post(CHECK).json()["packs"]["demo-pack"]
    assert pack["error"] and pack["latest"] is None and not pack["available"]


def test_a_removed_pack_leaves_the_list(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest(FILES))
    install(client, upstream)
    client.post(CHECK)
    assert client.delete(f"{PACKS}/demo-pack").status_code == 200
    assert client.get(UPDATES).json()["packs"] == {}


def test_a_commit_of_digits_stays_text(client: TestClient, tmp_path: Path, upstream: Path) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest(FILES))
    install(client, upstream)
    f = tmp_path / "nodes" / "packs" / "packs.yaml"
    records = yaml.safe_load(f.read_text())
    records["demo-pack"]["commit"] = int("1" * 40)  # what YAML reads for a commit id made of digits
    f.write_text(yaml.safe_dump(records))
    assert client.get(PACKS).json()[0]["commit"] == "1" * 40
    pack = client.post(CHECK).json()["packs"]["demo-pack"]
    assert pack["installed"] == "1" * 40 and pack["available"]


def test_no_pack_no_check_needed(client: TestClient) -> None:
    snap = client.post(CHECK).json()
    assert snap["packs"] == {} and snap["checked"] is not None


# ------------------------------------------------------------- settings


def test_settings_default_and_saved_in_the_project(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/api/settings").json() == {"pack_updates": "1d", "git_autocommit": False, "nightly_backup": False}
    r = client.put("/api/settings", json={"pack_updates": "7d"})
    assert r.status_code == 200 and r.json() == {"pack_updates": "7d", "git_autocommit": False, "nightly_backup": False}
    data = yaml.safe_load((tmp_path / "wirefly.yaml").read_text())
    assert data["settings"] == {"pack_updates": "7d", "git_autocommit": False, "nightly_backup": False}
    assert client.get(UPDATES).json()["every"] == 7 * 86400
    assert client.put("/api/settings", json={"pack_updates": "off"}).status_code == 200
    assert client.get(UPDATES).json()["every"] is None


def test_settings_refuse_unknown_keys_and_values(client: TestClient) -> None:
    assert client.put("/api/settings", json={"pack_updates": "2d"}).status_code == 422
    assert client.put("/api/settings", json={"colour": "blue"}).status_code == 422
    assert client.get("/api/settings").json() == {"pack_updates": "1d", "git_autocommit": False, "nightly_backup": False}


def test_settings_file_kept_around_them(client: TestClient, tmp_path: Path) -> None:
    f = tmp_path / "wirefly.yaml"
    data = yaml.safe_load(f.read_text()) if f.exists() else {}
    f.write_text(yaml.safe_dump({**(data or {}), "name": "mine", "settings": {"pack_updates": "weekly", "later": 1}}))
    assert client.get("/api/settings").json() == {"pack_updates": "1d", "git_autocommit": False, "nightly_backup": False}  # not understood: the default
    client.put("/api/settings", json={"pack_updates": "1h"})
    data = yaml.safe_load(f.read_text())
    assert data["name"] == "mine" and data["settings"] == {"pack_updates": "1h", "git_autocommit": False, "nightly_backup": False, "later": 1}  # a newer Wirefly's key kept


# ------------------------------------------------------------- the schedule


class Counting(UpdateChecker):
    def __init__(self, every: list[int | None]) -> None:
        super().__init__(None, lambda _e: None, lambda: every[0])  # type: ignore[arg-type]
        self.calls = 0

    async def check(self):  # type: ignore[override]
        self.calls += 1
        self.checked = time.time()
        return {}


def test_due_in() -> None:
    every: list[int | None] = [100]
    c = Counting(every)
    assert c._due_in(1000.0) == updates_mod.FIRST_DELAY  # never checked: soon after start
    c.checked = 950.0
    assert c._due_in(1000.0) == 50.0
    assert c._due_in(2000.0) == 0.0
    every[0] = None
    assert c._due_in(1000.0) is None


async def test_the_loop_checks_then_waits_and_follows_the_setting(monkeypatch) -> None:
    monkeypatch.setattr(updates_mod, "FIRST_DELAY", 0.0)
    every: list[int | None] = [None]
    c = Counting(every)
    c.start()
    await asyncio.sleep(0.05)
    assert c.calls == 0  # off: nothing checked
    every[0] = 3600
    c.reschedule()
    await asyncio.sleep(0.05)
    assert c.calls == 1  # first check, then an hour to wait
    await asyncio.sleep(0.05)
    assert c.calls == 1
    c.checked = 0.0  # long ago
    c.reschedule()
    await asyncio.sleep(0.05)
    assert c.calls == 2
    await c.stop()
