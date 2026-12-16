"""Flow templates: the listing, one template, and every shipped template deploys cleanly."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from wirefly import flowtemplates
from wirefly.registry import default_registry
from wirefly.server import create_app

REG = default_registry()
SHIPPED = sorted(p.stem for p in flowtemplates.FOLDER.glob("*.yaml"))


def test_templates_ship() -> None:
    assert len(SHIPPED) >= 5
    assert set(flowtemplates._all()) == set(SHIPPED)  # every file parses


@pytest.mark.parametrize("tid", SHIPPED)
def test_template_is_well_formed(tid: str) -> None:
    data = flowtemplates._all()[tid]
    assert data["title"] and data["description"]
    ids = [n["id"] for n in data["nodes"]]
    assert len(ids) == len(set(ids))
    for e in data.get("edges") or []:
        assert e["source"] in ids and e["target"] in ids
    for n in data["nodes"]:
        cls = REG.get(n["type"])
        if cls is None:
            continue  # a pack's node type: checked where the pack is installed
        fields = set(cls.describe()["config"]["properties"])
        assert set(n.get("config") or {}) <= fields, f"{n['id']}: unknown fields"


@pytest.mark.parametrize("tid", SHIPPED)
def test_installable_template_deploys_without_errors(tid: str, tmp_path, monkeypatch) -> None:
    tpl = flowtemplates.get(tid, REG)
    assert tpl is not None
    if tpl["missing"]:
        pytest.skip(f"needs {tpl['missing']}")
    # nothing reaches out to the network: the inject never fires on its own
    nodes = [
        {**n, "config": {**(n.get("config") or {}), "once": False, "repeat": "none"}} if n["type"] == "inject" else n
        for n in tpl["tab"]["nodes"]
    ]
    for n in nodes:
        if n["type"] == "mqtt-broker":
            from wirefly.nodes.mqtt import BrokerConnection

            monkeypatch.setattr(BrokerConnection, "start", lambda self: None)
    with TestClient(create_app(tmp_path, registry=REG)) as c:
        tab = {"id": "f1", "label": tpl["title"], "nodes": nodes, "edges": tpl["tab"]["edges"]}
        r = c.put("/api/flows", json={"tabs": [tab]})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["errors"] == {} and not body["field_errors"], body


def test_listing_and_get(tmp_path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as c:
        rows = c.get("/api/flow-templates").json()["templates"]
        assert {r["id"] for r in rows} == set(SHIPPED)
        # installable ones first
        flags = [bool(r["missing"]) for r in rows]
        assert flags == sorted(flags)
        docker = next(r for r in rows if r["id"] == "docker-container-down")
        assert "docker-events" in docker["missing"]
        one = c.get(f"/api/flow-templates/{rows[0]['id']}").json()
        assert one["tab"]["nodes"] and one["tab"]["edges"]
        # the editor needs `output` on every message wire
        assert all("output" in e or "service" in e for e in one["tab"]["edges"])
        assert c.get("/api/flow-templates/nope").status_code == 404
        assert c.get("/api/flow-templates/..%2Fsecrets").status_code == 404


def test_bad_files_are_skipped(tmp_path) -> None:
    (tmp_path / "ok.yaml").write_text("title: Ok\nnodes: [{id: a, type: debug, x: 0, y: 0}]\n")
    (tmp_path / "broken.yaml").write_text("title: [unclosed\n")
    (tmp_path / "empty.yaml").write_text("")
    (tmp_path / "notitle.yaml").write_text("nodes: []\n")
    (tmp_path / "Bad Name.yaml").write_text("title: X\nnodes: []\n")
    rows = flowtemplates.listing(REG, tmp_path)
    assert [r["id"] for r in rows] == ["ok"]
    assert flowtemplates.get("broken", REG, tmp_path) is None
    assert flowtemplates.get("../ok", REG, tmp_path) is None
    assert flowtemplates.get("ok", REG, tmp_path)["missing"] == []


def test_the_test_template_passes(tmp_path) -> None:
    tpl = flowtemplates.get("flow-test", REG)
    with TestClient(create_app(tmp_path, registry=REG)) as c:
        tab = {"id": "f1", "label": "T", **tpl["tab"]}
        assert c.put("/api/flows", json={"tabs": [tab]}).json()["errors"] == {}
        report = c.post("/api/tests/run", json={}).json()
        assert report["results"] and all(r["state"] == "pass" for r in report["results"]), report
