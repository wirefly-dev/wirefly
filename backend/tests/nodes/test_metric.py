"""Metric node and /api/metrics (nodes/metric.py)."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from wirefly.nodes.metric import Metric, exposition
from wirefly.server import create_app
from wirefly.testing import NodeHarness


def test_metadata() -> None:
    assert (Metric.type, Metric.category, Metric.inputs, Metric.outputs) == ("metric", "storage", 1, 1)
    Metric.Config()


@pytest.mark.parametrize("bad", ["", "9lives", "a-b", "__x", "é"])
def test_bad_names(bad: str) -> None:
    with pytest.raises(ValidationError):
        Metric.Config(metric=bad)
    with pytest.raises(ValidationError):
        Metric.Config(label_name=bad)


async def test_keeps_the_last_value_per_topic_and_passes_on() -> None:
    h = NodeHarness(Metric, {"metric": "power_watts"})
    await h.start()
    await h.input({"payload": 1200})
    await h.input({"payload": 18.5, "topic": "kitchen"})
    await h.input({"payload": 19, "topic": "kitchen"})
    await h.input({"payload": True, "topic": "door"})
    assert h.node.samples == {"": 1200, "kitchen": 19, "door": 1}
    assert len(h.sent) == 4 and h.status["text"] == "1 · 3 series"


@pytest.mark.parametrize("payload", ["12", None, float("nan"), float("inf"), [1], {"a": 1}])
async def test_refuses_what_is_not_a_number(payload) -> None:
    h = NodeHarness(Metric)
    await h.start()
    with pytest.raises(ValueError, match="a number"):
        await h.input({"payload": payload})


async def test_series_are_bounded(monkeypatch) -> None:
    monkeypatch.setattr("wirefly.nodes.metric.MAX_SERIES", 2)
    h = NodeHarness(Metric)
    await h.start()
    await h.input({"payload": 1, "topic": "a"})
    await h.input({"payload": 1, "topic": "b"})
    await h.input({"payload": 2, "topic": "a"})  # a known topic is fine
    with pytest.raises(ValueError, match="at most 2"):
        await h.input({"payload": 1, "topic": "c"})


def test_the_api_exposes_wirefly_and_the_flows(tmp_path: Path) -> None:
    tabs = [
        {
            "id": "f",
            "label": "F",
            "nodes": [
                {"id": "inj", "type": "inject", "config": {"payload": "21.5", "topic": 'living "room"'}},
                {"id": "m", "type": "metric", "name": "temp", "config": {"metric": "temperature_celsius", "help": "Room temperature."}},
            ],
            "edges": [{"source": "inj", "target": "m"}],
        }
    ]
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json={"tabs": tabs}).status_code == 200
        assert c.post("/api/nodes/inj/inject").status_code == 200
        for _ in range(50):  # the inject's message reaches the Metric node in the server's loop
            r = c.get("/api/metrics")
            if "wirefly_flow_temperature_celsius{" in r.text:
                break
            time.sleep(0.02)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    text = r.text
    assert 'wirefly_info{version="' in text and "wirefly_nodes 2" in text
    assert re.search(r'wirefly_messages_sent_total\{node="inj",type="inject",name="[^"]*"\} 1\n', text), text
    assert "# TYPE wirefly_flow_temperature_celsius gauge" in text
    assert "# HELP wirefly_flow_temperature_celsius Room temperature." in text
    assert 'wirefly_flow_temperature_celsius{room="living \\"room\\""} 21.5' in text


def test_metrics_need_an_account_and_a_view_role_may_read(tmp_path: Path) -> None:
    from wirefly.auth.roles import allowed

    assert allowed("view", "GET", "/api/metrics") and allowed("dashboard", "GET", "/api/widgets/x/image")
    assert not allowed("view", "POST", "/api/metrics")
