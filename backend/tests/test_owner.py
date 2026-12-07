"""A tab's owner ("" for the user's tabs, "ai" for the tabs an AI client made) survives every round trip."""

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef
from wirefly.server import api_to_flows, create_app, flows_to_api

REG = default_registry()


def flows() -> list[FlowDef]:
    return [
        FlowDef(id="mine", label="Mine", nodes=[NodeDef(id="d1", type="debug", flow_id="mine", config={})]),
        FlowDef(id="ai-1", label="Made by AI", owner="ai", nodes=[NodeDef(id="d2", type="debug", flow_id="ai-1", config={})]),
    ]


def test_owner_round_trips_project_file(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    proj.save_flows(flows())
    loaded = {f.id: f.owner for f in proj.load_flows()}
    assert loaded == {"mine": "", "ai-1": "ai"}
    assert "owner" not in yaml.safe_load((tmp_path / "flows" / "mine.yaml").read_text())
    assert yaml.safe_load((tmp_path / "flows" / "ai-1.yaml").read_text())["owner"] == "ai"


def test_owner_round_trips_api() -> None:
    api = flows_to_api(flows())
    assert [t.owner for t in api.tabs] == ["", "ai"]
    assert [f.owner for f in api_to_flows(api, REG)] == ["", "ai"]


def test_put_flows_keeps_owner(tmp_path: Path) -> None:
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        body = {"tabs": [{"id": "ai-1", "label": "AI", "owner": "ai", "nodes": [], "edges": []}]}
        assert client.put("/api/flows", json=body).status_code == 200
        assert client.get("/api/flows").json()["tabs"][0]["owner"] == "ai"
        bad = {"tabs": [{"id": "x", "label": "X", "owner": "robot", "nodes": [], "edges": []}]}
        assert client.put("/api/flows", json=bad).status_code == 422
