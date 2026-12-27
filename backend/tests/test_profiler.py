"""Profiling: the times and rates of each node, without changing what the nodes do."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.auth.roles import allowed, visible
from wirefly.node import Msg, Node, SendFn
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app


class Job(Node):
    """Does what its message says."""

    type = "job"
    outputs = 1

    async def on_start(self) -> None:
        self.cancelled = False

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("block"):
            time.sleep(msg["block"])  # noqa: ASYNC251 - on purpose
        try:
            await asyncio.sleep(msg.get("wait", 0))
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        if msg.get("late"):
            try:
                await asyncio.wait_for(asyncio.Event().wait(), 0.01)
            except TimeoutError:
                msg["payload"] = "timed out"
        if msg.get("fail"):
            raise ValueError("no")
        await send(msg)


def nd(id: str, wires: list[list[str]] | None = None, type: str = "job") -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config={}, wires=wires or [])


@pytest.fixture
async def rt():
    reg = default_registry()
    reg.register(Job)
    runtime = Runtime(reg)
    await runtime.deploy([FlowDef(id="f1", label="F", nodes=[nd("a", [["b"]]), nd("b")])])
    yield runtime
    await runtime.stop()


async def until(check) -> None:
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.005)


async def test_waiting_is_not_holding_wirefly(rt: Runtime) -> None:
    rt.profiler.start()
    rt.nodes["a"]._deliver({"payload": 1, "wait": 0.05})
    rt.nodes["b"]._deliver({"payload": 1, "block": 0.05})
    await until(lambda: rt.profiler.report()["nodes"].get("b", {}).get("count") == 2)
    got = rt.profiler.report()["nodes"]
    a, b = got["a"], got["b"]
    assert (a["count"], a["sent"], a["errors"]) == (1, 1, 0)
    assert a["total"] >= 49 and a["busy"] < 25
    assert b["busy"] >= 49 and b["block"] >= 49 and b["longest"] >= b["block"]


async def test_the_nodes_work_as_without_it(rt: Runtime) -> None:
    rt.profiler.start()
    a = rt.nodes["a"]
    a._deliver({"payload": 1, "late": True})  # a timeout goes through the timed steps
    a._deliver({"payload": 2, "fail": True})
    a._deliver({"payload": 3})
    await until(lambda: rt.profiler.report()["nodes"].get("b", {}).get("count") == 2)
    s = rt.profiler.report()["nodes"]["a"]
    assert (s["count"], s["sent"], s["errors"]) == (3, 2, 1)
    assert s["queue"] == 2 and s["waiting"] == 0
    a._deliver({"payload": 4, "wait": 60})
    await until(lambda: a._busy)
    await asyncio.sleep(0.01)
    await rt.stop()
    assert a.cancelled  # type: ignore[attr-defined]


async def test_start_is_from_zero_and_stop_keeps_the_numbers(rt: Runtime) -> None:
    assert rt.profiler.report() == {"running": False, "seconds": 0, "nodes": {}}
    a = rt.nodes["a"]
    a._deliver({"payload": 0})  # before: not counted
    await until(lambda: rt.sent_count.get("b") == 1)
    rt.profiler.start()
    assert rt.profiler.report()["nodes"] == {}
    a._deliver({"payload": 1})
    await until(lambda: rt.sent_count.get("b") == 2)
    rt.profiler.stop()
    kept = rt.profiler.report()
    assert kept["running"] is False and kept["nodes"]["a"]["count"] == 1
    a._deliver({"payload": 2})
    await until(lambda: rt.sent_count.get("b") == 3)
    assert rt.profiler.report() == kept
    rt.profiler.start()
    assert rt.profiler.report()["nodes"] == {}


def test_api_is_for_admins(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        assert c.get("/api/profile").json()["running"] is False
        assert c.post("/api/profile/start").json()["running"] is True
        assert c.post("/api/profile/stop").json()["running"] is False
        assert c.post("/api/profile/other").status_code == 422
    assert not allowed("dashboard", "GET", "/api/profile") and not allowed("dashboard", "POST", "/api/profile/start")
    assert visible({"t": "profile", "running": True}, set()) is None
