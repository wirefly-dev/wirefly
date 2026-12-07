"""wirefly.set(topic, value): a widget changes the value its node shows, on every screen, with no message out."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.node import Node
from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.testing import NodeHarness


class Plain(Node):
    """A node with a widget, nothing more."""

    type = "plain-widget"
    widget = "html:x"


async def test_default_set_updates_the_shown_value() -> None:
    h = NodeHarness(Plain)
    await h.start()
    await h.node.on_widget_set("mode", "digital")
    assert h.rt.widget_values["n1"] == {"mode": "digital"}
    await h.node.on_widget_set("hour", 12)
    assert h.rt.widget_values["n1"] == {"mode": "digital", "hour": 12}
    await h.node.on_widget_set(None, 42)  # no topic: the whole value
    assert h.rt.widget_values["n1"] == 42
    await h.node.on_widget_set("mode", "analog")  # a value that was not an object starts over
    assert h.rt.widget_values["n1"] == {"mode": "analog"}
    assert h.sent == []


def test_set_route(tmp_path: Path) -> None:
    flow = (
        "id: main\nlabel: Main\nnodes:\n"
        "- id: clock\n  type: ui-html\n  config: {widget: horloge}\n  wires: [[]]\n"
    )
    (tmp_path / "flows").mkdir()
    (tmp_path / "flows" / "main.yaml").write_text(flow)
    app = create_app(tmp_path, registry=default_registry())
    with TestClient(app) as client:
        assert client.post("/api/widgets/clock/state", json={"topic": "mode", "value": "digital"}).status_code == 200
        assert app.state.runtime.widget_values["clock"] == {"mode": "digital"}
        assert client.post("/api/widgets/nope/state", json={"topic": "a", "value": 1}).status_code == 404
        assert client.post("/api/widgets/clock/state", json={"topic": 3, "value": 1}).status_code == 422
