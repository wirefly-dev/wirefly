"""Silence node (nodes/silence.py)."""

from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import ValidationError

from wirefly.nodes.silence import Silence, span
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

FAST = {"after": 0.06, "unit": "seconds"}


def harness(**config) -> NodeHarness:
    return NodeHarness(Silence, {**FAST, **config})


def told(h: NodeHarness) -> list[tuple[int, str, bool]]:
    return [(out, m["topic"], m["silent"]) for out, m in h.sent]


def test_metadata_and_config() -> None:
    d = Silence.describe()
    assert (d["type"], d["category"], d["inputs"], d["outputs"]) == ("silence", "logic", 1, 2)
    assert d["outputLabels"] == ["Silent", "Back"]
    for p in d["config"]["properties"].values():
        assert p["title"] and "default" in p
    c = Silence.Config()
    assert (c.after, c.unit, c.watch, c.expected) == (2, "hours", "each topic", "")
    assert Silence.Config(after=10000).after == 10000
    for bad in ({"after": 0}, {"after": -1}, {"after": 10001}, {"after": "soon"}, {"unit": "weeks"}, {"watch": "some"}):
        with pytest.raises(ValidationError):
            Silence.Config.model_validate(bad)


def test_span() -> None:
    assert [span(s) for s in (0.2, 30, 60, 2700, 7200, 100800, 90061)] == ["0 s", "30 s", "1 min", "45 min", "2 h", "1 d 4 h", "1 d 1 h"]


async def test_each_topic_is_told_once_then_back() -> None:
    h = harness()
    await h.start()
    assert h.status == {"color": "grey", "text": "waiting for messages"}
    await h.input({"payload": 1, "topic": "a"})
    await h.input({"payload": 1, "topic": "b"})
    assert h.status == {"color": "green", "text": "2 heard"}
    for _ in range(4):  # b goes on, a stops
        await h.wait(0.03)
        await h.input({"payload": 1, "topic": "b"})
    assert told(h) == [(0, "a", True)]
    first = h.sent[0][1]
    assert first["payload"].startswith("a has been silent for ") and abs(first["last"] - time.time()) < 5
    assert h.status == {"color": "red", "text": "silent: a"}
    await h.input({"payload": 2, "topic": "a"})
    assert told(h)[1] == (1, "a", False) and h.sent[1][1]["payload"].startswith("a is back after ")
    assert h.sent[1][1]["last"] == first["last"]
    assert h.status["color"] == "green"
    await h.stop()
    await h.wait(0.09)
    assert len(h.sent) == 2  # nothing after stop


async def test_expected_topics_that_never_send() -> None:
    h = harness(expected=" cellar , ,attic")
    await h.start()
    await h.input({"payload": 1, "topic": "attic"})
    await h.wait(0.03)
    await h.input({"payload": 1, "topic": "attic"})
    await h.wait(0.045)
    assert told(h) == [(0, "cellar", True)]
    assert h.sent[0][1]["payload"] == "cellar has not sent anything yet" and h.sent[0][1]["last"] is None
    await h.input({"payload": 1, "topic": "cellar"})
    assert h.sent[1][1]["payload"] == "cellar is back"
    await h.stop()


async def test_all_messages_together() -> None:
    h = harness(watch="all messages", name="Zigbee", expected="ignored")
    await h.start()
    await h.input({"payload": 1, "topic": "a"})
    assert h.status == {"color": "green", "text": "heard"}
    await h.wait(0.09)
    assert told(h) == [(0, "", True)] and h.sent[0][1]["payload"].startswith("Zigbee has been silent")
    assert h.status == {"color": "red", "text": "silent"}
    await h.stop()
    h = harness(watch="all messages")
    await h.start()
    await h.wait(0.09)
    assert told(h) == [(0, "", True)]  # nothing ever came
    await h.stop()


async def test_a_retained_message_is_not_heard() -> None:
    h = harness()
    await h.start()
    await h.input({"payload": 1, "topic": "a", "retain": True})
    await h.wait(0.04)
    await h.input({"payload": 1, "topic": "a", "retain": True})
    await h.wait(0.04)
    assert told(h) == [(0, "a", True)]
    await h.input({"payload": 1, "topic": "a", "retain": True})
    assert len(h.sent) == 1
    await h.stop()


@pytest.mark.parametrize("topic", [None, "", 0, 12, ["x"], {"a": 1}])
async def test_any_topic(topic) -> None:
    h = harness()
    await h.start()
    await h.input({"payload": None, "topic": topic})
    await h.input({})
    await h.stop()


async def test_a_restart_is_not_a_silence_and_does_not_tell_again() -> None:
    h = harness()
    await h.start()
    await h.input({"payload": 1, "topic": "gone"})
    await h.wait(0.09)
    await h.input({"payload": 1, "topic": "fine"})
    assert told(h) == [(0, "gone", True)]
    await h.stop()
    await h.wait(0.08)  # off for longer than the delay
    await h.start()
    assert h.status == {"color": "red", "text": "silent: gone"}
    await h.wait(0.03)
    assert len(h.sent) == 1
    await h.wait(0.06)
    assert told(h)[1:] == [(0, "fine", True)]
    await h.input({"payload": 1, "topic": "gone"})
    assert told(h)[2] == (1, "gone", False)
    await h.stop()


@pytest.mark.parametrize("kept", [5, {"a": 1}, {"a": {"last": "x", "silent": "yes"}}, {"a": {}}])
async def test_a_context_edited_by_hand(kept) -> None:
    h = harness()
    h.node.context.set("topics", kept)
    await h.start()
    await h.input({"payload": 1, "topic": "a"})
    await h.stop()


async def test_deleting_the_context_forgets_the_topics() -> None:
    h = harness()
    await h.start()
    await h.input({"payload": 1, "topic": "removed"})
    await h.wait(0.09)
    assert h.status["color"] == "red"
    h.node.context.delete("topics")
    await h.input({"payload": 1, "topic": "fine"})
    assert h.status == {"color": "green", "text": "1 heard"}
    assert list(h.node.context.get("topics")) == ["fine"]
    await h.stop()


async def test_topics_are_bounded(monkeypatch) -> None:
    monkeypatch.setattr("wirefly.nodes.silence.MAX_TOPICS", 2)
    h = harness()
    await h.start()
    for t in ("a", "b", "a", "c"):
        await h.input({"payload": 1, "topic": t})
    await h.wait(0.09)
    assert sorted(t for _, t, _ in told(h)) == ["a", "c"]
    await h.stop()


async def test_in_a_real_runtime_with_its_health() -> None:
    rt = Runtime(default_registry())
    n = lambda id, type, wires, **config: NodeDef(id=id, type=type, flow_id="f", config=config, wires=wires)
    nodes = [n("fn", "function", [["s"]], code="def on_message(msg, send):\n    return {**msg, 'n': 1 / msg['payload']}\n"), n("s", "silence", [["d"], ["d"]], **FAST), n("d", "debug", [])]
    await rt.deploy([FlowDef(id="f", label="F", nodes=nodes)])
    rt.nodes["fn"]._deliver({"payload": 1, "topic": "x"})
    rt.nodes["fn"]._deliver({"payload": 0, "topic": "x"})
    async with asyncio.timeout(5):
        while not rt.health.received.get("d"):
            await asyncio.sleep(0.01)
    got = rt.health.report()["nodes"]
    assert got["fn"]["error"]["count"] == 1 and "ZeroDivisionError" in got["fn"]["error"]["text"]
    assert got["fn"]["received"] >= got["s"]["received"] - 5 and got["d"]["sent"] is None
    assert got["s"]["status"]["text"] == "silent: x"
    await rt.restart(["fn"])
    assert rt.health.report()["nodes"]["fn"]["error"] is None  # started again: its old errors are gone
    await rt.stop()
