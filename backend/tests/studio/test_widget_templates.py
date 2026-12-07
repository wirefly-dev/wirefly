"""Widget templates of the Node Studio, and creating a widget from one."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.studio.templates import WIDGET_TEMPLATES, render_widget


def test_widget_templates_listed_and_rendered() -> None:
    assert [t["id"] for t in WIDGET_TEMPLATES] == ["clickable-plan", "blank"]
    html = render_widget("clickable-plan")
    assert "wirefly.onValue" in html and "wirefly.send" in html and "<svg" in html
    assert "wirefly.onValue" in render_widget("blank")


def test_create_widget_from_template(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=default_registry())) as client:
        assert [t["id"] for t in client.get("/api/studio/widget-templates").json()] == ["clickable-plan", "blank"]
        r = client.post("/api/studio/widgets", json={"name": "house-plan", "template": "clickable-plan"})
        assert r.status_code == 200
        assert "<svg" in (tmp_path / "widgets" / "house-plan.html").read_text()
        assert client.post("/api/studio/widgets", json={"name": "house-plan", "template": "blank"}).status_code == 409
        assert client.post("/api/studio/widgets", json={"name": "x", "template": "nope"}).status_code == 400
