"""The deploy history: each deploy kept, compared, deployed again."""

from __future__ import annotations

import stat
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.history import DeployHistory, changes
from wirefly.server import create_app


def flows(*nodes: dict, edges: list | None = None) -> dict:
    return {"tabs": [{"id": "f1", "label": "F", "nodes": list(nodes), "edges": edges or []}], "subflows": []}


def node(id: str, type: str = "debug", **config) -> dict:
    return {"id": id, "type": type, "x": 0, "y": 0, "config": config}


# ------------------------------------------------------------------ the store


def test_a_deploy_is_kept_once_newest_first_privately(tmp_path: Path) -> None:
    h = DeployHistory(tmp_path)
    assert h.entries() == [] and not (tmp_path / "history").exists()  # reading makes nothing
    first = h.record(flows(node("a")), "alice", 1)
    assert h.record(flows(node("a")), "alice", 2) is None  # nothing changed: nothing kept
    second = h.record(flows(node("a"), node("b")), "", 3, "note")
    assert [e["id"] for e in h.entries()] == [second["id"], first["id"]]
    assert first["changes"] is None and second["changes"] == {"added": 1, "removed": 0, "changed": 0}
    assert (second["by"], second["rev"], second["note"], second["tabs"], second["nodes"]) == ("", 3, "note", 1, 2)
    assert h.get(first["id"])["flows"] == flows(node("a"))
    path = tmp_path / "history" / f"{first['id']}.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "history/" in (tmp_path / ".gitignore").read_text()


def test_only_the_newest_are_kept(tmp_path: Path) -> None:
    h = DeployHistory(tmp_path, keep=3)
    for i in range(5):
        h.record(flows(node(f"n{i}")), "", i)
    assert [e["rev"] for e in h.entries()] == [4, 3, 2]
    assert len(list((tmp_path / "history").glob("*.json"))) == 3


def test_changes_count_settings_state_and_wires_not_moves() -> None:
    before = flows(node("a", payload="1"), node("b"), node("c"))
    moved = flows({**node("a", payload="1"), "x": 500}, node("b"), node("c"))
    assert changes(before, moved) == {"added": 0, "removed": 0, "changed": 0}
    after = flows(node("a", payload="2"), {**node("b"), "disabled": True}, node("d"), edges=[{"source": "d", "target": "a"}])
    assert changes(before, after) == {"added": 1, "removed": 1, "changed": 2}
    rewired = flows(node("a", payload="1"), node("b"), node("c"), edges=[{"source": "a", "target": "b", "disabled": True}])
    assert changes(before, rewired) == {"added": 0, "removed": 0, "changed": 1}


def test_unknown_or_bad_ids_and_broken_files(tmp_path: Path) -> None:
    h = DeployHistory(tmp_path)
    assert h.get("../secrets") is None and h.get("1234567890123") is None
    (tmp_path / "history").mkdir()
    (tmp_path / "history" / "1700000000000.json").write_text("{nope")
    (tmp_path / "history" / "notes.json").write_text("{}")
    assert h.entries() == []
    assert h.record(flows(node("a")), "", 1) is not None


# ------------------------------------------------------------------ API


def tab(*nodes: dict) -> dict:
    return {"tabs": [{"id": "f1", "label": "F", "nodes": list(nodes), "edges": []}]}


def test_deploys_are_listed_read_and_restored(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as c:
        assert c.get("/api/history").json() == {"entries": []}  # an empty project: nothing to keep at start
        assert c.put("/api/flows", json=tab(node("a"))).status_code == 200
        assert c.put("/api/flows", json=tab(node("a"), node("b"))).status_code == 200
        entries = c.get("/api/history").json()["entries"]
        assert [e["nodes"] for e in entries] == [2, 1]
        old = c.get(f"/api/history/{entries[1]['id']}").json()
        assert [n["id"] for n in old["flows"]["tabs"][0]["nodes"]] == ["a"]
        r = c.post(f"/api/history/{entries[1]['id']}/restore")
        assert r.status_code == 200, r.text
        assert set(app.state.runtime.nodes) == {"a"}
        newest = c.get("/api/history").json()["entries"][0]
        assert newest["note"].startswith("restored the deploy of ") and newest["changes"]["removed"] == 1
        assert c.get("/api/history/123").status_code == 404
        assert c.post("/api/history/1234567890123/restore").status_code == 404


def test_the_state_at_start_is_kept_when_the_files_changed(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        c.put("/api/flows", json=tab(node("a")))
    flow = tmp_path / "flows" / "f1.yaml"
    flow.write_text(flow.read_text().replace("type: debug", "type: debug\n  disabled: true"))
    with TestClient(create_app(tmp_path)) as c:
        entries = c.get("/api/history").json()["entries"]
    assert entries[0]["note"] == "as Wirefly started" and entries[0]["changes"]["changed"] == 1
    with TestClient(create_app(tmp_path)) as c:  # started again, nothing changed: nothing more kept
        assert len(c.get("/api/history").json()["entries"]) == len(entries)
