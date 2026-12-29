"""The health of the flows, over the API."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.auth.roles import allowed
from wirefly.server import create_app


def test_api(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as c:
        bad = {"id": "b", "type": "function", "x": 0, "y": 0, "config": {"name": "Broken", "code": "def on_message(:"}}
        off = {"id": "o", "type": "debug", "x": 0, "y": 0, "config": {}, "disabled": True}
        c.put("/api/flows", json={"tabs": [{"id": "t", "label": "T", "nodes": [bad, off, {**off, "id": "k", "disabled": False}], "edges": []}]})
        r = c.get("/api/node-health").json()
        assert r["nodes"]["b"]["name"] == "Broken" and r["nodes"]["b"]["running"] is False
        assert r["nodes"]["b"]["error"]["count"] == 1 and "SyntaxError" in r["nodes"]["b"]["error"]["text"]
        assert r["nodes"]["k"] == {"name": r["nodes"]["k"]["name"], "type": "debug", "running": True, "received": None, "sent": None, "error": None, "status": None}
        assert r["now"] >= r["since"]
        count = app.state.runtime.error_count["b"]
        assert c.post("/api/node-health/clear").json()["nodes"]["b"]["error"] is None
        assert app.state.runtime.error_count["b"] == count  # /api/metrics keeps counting
    assert not allowed("dashboard", "GET", "/api/node-health")
