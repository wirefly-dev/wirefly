"""Record and replay: what is kept, and that a held replay acts on nothing."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from wirefly import recorder as rec
from wirefly.auth.roles import allowed, visible
from wirefly.node import Msg, Node, SendFn
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.subflows import SubflowDef, sync_types

SAME = "def on_message(msg, send):\n    return msg\n"
DOUBLE = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"


class Lamp(Node):
    """A pack's node: it acts."""

    type = "lamp"
    outputs = 1
    lit: ClassVar[list[Any]] = []
    started: ClassVar[int] = 0

    async def on_start(self) -> None:
        type(self).started += 1

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        self.lit.append(msg["payload"])
        await send(msg)


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="F", nodes=list(nodes))]


@pytest.fixture
async def rt(tmp_path: Path):
    Lamp.lit, Lamp.started = [], 0
    reg = default_registry()
    reg.register(Lamp, source="pack", pack="lamps")
    runtime = Runtime(reg)
    runtime.project_root = tmp_path
    runtime.recorder = rec.Recorder(runtime)
    yield runtime
    await runtime.recorder.close()
    await runtime.stop()


async def until(check, seconds: float = 3) -> None:
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "too long"
        await asyncio.sleep(0.01)


async def record(rt: Runtime, node: str, *payloads: Any) -> str:
    rt.recorder.start([node])
    for p in payloads:
        rt.nodes[node]._deliver({"_msgid": "real", "payload": p})
    await asyncio.sleep(0.05)
    return await rt.recorder.stop()


async def replay(rt: Runtime, rid: str, **options: Any) -> dict[str, Any]:
    r = rt.recorder.start_replay(rid, **options)
    await until(lambda: not r.running)
    return r.report()


def held(report: dict[str, Any]) -> list[Any]:
    return [(s["node"], s["msg"]["payload"]) for s in report["steps"] if s["kind"] == "held"]


async def test_record_change_the_flow_replay(rt) -> None:
    await rt.deploy(flow(nd("a", "function", [["l"]], code=DOUBLE), nd("l", "lamp")))
    rid = await record(rt, "a", 1, 2)
    assert Lamp.lit == [2, 4] and Lamp.started == 1
    [about] = rt.recorder.list()
    assert about["id"] == rid and about["count"] == 2 and about["nodes"] == {"a": {"name": "Function", "type": "function"}}

    await rt.deploy(flow(nd("a", "function", [["l"]], code=DOUBLE.replace("* 2", "* 10")), nd("l", "lamp")))
    report = await replay(rt, rid)
    assert held(report) == [("l", 10), ("l", 20)]  # the flow as it is now
    assert Lamp.lit == [2, 4] and Lamp.started == 1  # the real lamp: neither used nor started again
    assert (report["sent"], report["total"], report["ending"]) == (2, 2, "")
    assert [s["msg"]["payload"] for s in report["steps"] if s["kind"] == "sent"] == [10, 20]
    assert held(await replay(rt, rid, index=1)) == [("l", 20)]

    report = await replay(rt, rid, hold=False)
    await until(lambda: Lamp.lit == [2, 4, 10, 20])
    assert report["steps"] == []


async def test_only_the_nodes_that_work_on_messages_run() -> None:
    """A new built-in node is held until someone reads it and adds it to RUNS."""
    reg = default_registry()
    box = rec.held_registry(reg, {"gone"})
    acts = {"mqtt-out", "mqtt-in", "http-request", "http-response", "http-in", "exec", "file-out", "file-in", "watch", "notify",
            "ping", "websocket", "mqtt-broker", "inject", "debug", "ui-button", "ui-notification", "assert", "gone"}  # fmt: skip
    assert all(issubclass(box.get(t), rec.Witness) for t in acts)
    assert set(reg._types) >= rec.RUNS
    assert all(box.get(t) is reg.get(t) for t in rec.RUNS)
    assert reg.get("gone") is None and not issubclass(reg.get("debug"), rec.Witness)  # the real one is untouched


async def test_a_pack_that_replaces_a_builtin_node_is_held() -> None:
    reg = default_registry()
    reg.register(type("Mine", (Lamp,), {"type": "change"}), source="project")
    assert issubclass(rec.held_registry(reg, set()).get("change"), rec.Witness)


async def test_a_node_that_sends_from_a_timer_does_not_act(rt) -> None:
    await rt.deploy(
        flow(
            nd("b", "batch", [["l"]], mode="interval", interval=0.2),
            nd("d", "delay", [["l"]], mode="delay", seconds=0.2),
            nd("l", "lamp"),
        )
    )
    rt.recorder.start(["b", "d"])
    for n in ("b", "d"):
        rt.nodes[n]._deliver({"payload": n})
    await until(lambda: len(Lamp.lit) >= 2)
    rid = await rt.recorder.stop()
    before = list(Lamp.lit)
    report = await replay(rt, rid)
    assert ("l", "d") in held(report)
    await asyncio.sleep(0.4)
    assert Lamp.lit == before


async def test_the_real_context_is_read_never_changed(rt) -> None:
    code = "def on_message(msg, send):\n    n = flow.get('n', 0) + 1\n    flow.set('n', n)\n    msg['payload'] = n\n    return msg\n"
    await rt.deploy(flow(nd("a", "function", [["l"]], code=code), nd("l", "lamp")))
    rid = await record(rt, "a", 0)
    assert rt.contexts.flow("f1").get("n") == 1
    assert held(await replay(rt, rid)) == [("l", 2)]
    assert rt.contexts.flow("f1").get("n") == 1
    assert held(await replay(rt, rid)) == [("l", 2)]


async def test_through_a_subflow(rt) -> None:
    sub = SubflowDef(
        id="s1",
        label="Twice",
        nodes=[
            NodeDef(id="i", type="subflow-in", flow_id="s1", wires=[["f"]]),
            NodeDef(id="f", type="function", flow_id="s1", config={"code": DOUBLE}, wires=[["o", "x"]]),
            NodeDef(id="o", type="subflow-out", flow_id="s1"),
            NodeDef(id="x", type="lamp", flow_id="s1"),
        ],
    )
    sync_types(rt.registry, [sub])
    await rt.deploy(flow(nd("c", "function", [["u"]], code=SAME), nd("u", "subflow:s1", [["l"]]), nd("l", "lamp")), [sub])
    rid = await record(rt, "c", 3)
    assert sorted(Lamp.lit) == [6, 6]
    assert sorted(p for _, p in held(await replay(rt, rid))) == [6, 6]
    assert sorted(Lamp.lit) == [6, 6]


async def test_errors_a_removed_node_and_a_node_that_acts(rt) -> None:
    await rt.deploy(flow(nd("a", "function", [["l"]], code=DOUBLE), nd("l", "lamp")))
    rid = await record(rt, "a", 1)
    direct = await record(rt, "l", 5)
    assert held(await replay(rt, direct)) == [("l", 5)]
    await rt.deploy(flow(nd("a", "function", code="def on_message(msg, send):\n    raise ValueError('no')\n")))
    [step] = (await replay(rt, rid))["steps"]
    assert step["kind"] == "error" and "ValueError: no" in step["text"]
    [step] = (await replay(rt, direct))["steps"]
    assert step["kind"] == "missing"
    assert (await replay(rt, direct, hold=False))["steps"][0]["kind"] == "missing"


async def test_a_loop_and_a_long_wait_end(rt, monkeypatch) -> None:
    monkeypatch.setattr(rec, "MAX_STEPS", 50)
    monkeypatch.setattr(rec, "SETTLE", 0.2)
    await rt.deploy(flow(nd("a", "change", [["b"]]), nd("b", "change", [[]]), nd("d", "delay", [["b"]], mode="delay", seconds=600)))
    loop, wait = await record(rt, "a", 1), await record(rt, "d", 1)
    await rt.deploy(flow(nd("a", "change", [["b"]]), nd("b", "change", [["a"]]), nd("d", "delay", [["b"]], mode="delay", seconds=600)))
    report = await replay(rt, loop)
    assert "loop" in report["ending"] and len(report["steps"]) == 50
    assert "Delay" in (await replay(rt, wait))["ending"]


async def test_the_recorded_pace_and_stop(rt) -> None:
    await rt.deploy(flow(nd("l", "lamp")))
    rt.recorder.start(["l"])
    rt.nodes["l"]._deliver({"payload": 1})
    await asyncio.sleep(0.3)
    rt.nodes["l"]._deliver({"payload": 2})
    rid = await rt.recorder.stop()
    began = time.monotonic()
    await replay(rt, rid)
    assert time.monotonic() - began < 0.25
    began = time.monotonic()
    await replay(rt, rid, pace="recorded")
    assert time.monotonic() - began >= 0.28
    r = rt.recorder.start_replay(rid, pace="recorded")
    with pytest.raises(rec.RecordError, match="already running"):
        rt.recorder.start_replay(rid)
    await asyncio.sleep(0.05)
    await r.stop()
    assert not r.running and r.ending == "stopped" and r.sent == 1


async def test_more_messages_than_a_queue_holds(rt) -> None:
    await rt.deploy(flow(nd("c", "function", [["l"]], code=SAME), nd("l", "lamp")))
    rid = await record(rt, "c", *range(400))
    assert [p for _, p in held(await replay(rt, rid))] == list(range(400))


async def test_a_message_held_by_a_breakpoint_is_recorded_once_let_in(rt) -> None:
    await rt.deploy(flow(nd("l", "lamp")))
    rt.debugger.set_breakpoint("l", True)
    rt.recorder.start(["l"])
    rt.nodes["l"]._deliver({"payload": 1})
    assert rt.recorder.about["count"] == 0
    rt.debugger.release_all()
    assert rt.recorder.about["count"] == 1


# ---------------------------------------------------------------- what is kept


async def test_limits(rt, monkeypatch) -> None:
    monkeypatch.setattr(rec, "MAX_MESSAGES", 3)
    await rt.deploy(flow(nd("l", "lamp")))
    rt.recorder.start(["l"])
    for i in range(5):
        rt.nodes["l"]._deliver({"payload": i})
    assert rt.recorder.nodes == set()
    await until(lambda: rt.recorder._ending is None)
    [about] = rt.recorder.list()
    assert about["count"] == 3 and about["full"] is True

    monkeypatch.setattr(rec, "MAX_SIZE", 1000)
    rt.recorder.start(["l"])
    for p in ("x" * 2000, "y" * 500, "z" * 600):  # alone too big: skipped; the third does not fit: the end
        rt.nodes["l"]._deliver({"payload": p})
    await until(lambda: rt.recorder._ending is None)
    about = rt.recorder.list()[0]
    assert (about["count"], about["skipped"], about["full"]) == (1, 1, True)
    await until(lambda: len(Lamp.lit) == 8)  # every message still reached the node


async def test_values_json_does_not_have(rt) -> None:
    await rt.deploy(flow(nd("l", "lamp")))
    value = {"b": b"\x00\xff" * 3000, "nan": float("inf"), "at": datetime(2026, 1, 2, tzinfo=UTC), rec.TAG: 1, "s": "\ud800é"}
    rid = await record(rt, "l", value)
    [m] = rt.recorder.load(rid)[1]
    assert rec.decode(m["msg"])["payload"] == value and "lost" not in m
    rid = await record(rt, "l", {"lock": asyncio.Lock(), "ok": 1, "big": 10**6000})
    [m] = rt.recorder.load(rid)[1] or [None]
    assert m["lost"] and m["msg"]["payload"]["ok"] == 1


async def test_refusals(rt) -> None:
    await rt.deploy(flow(nd("i", "inject", [["l"]]), nd("l", "lamp")))
    for nodes, text in (([], "select"), (["nope"], "not running"), (["i"], "receives no messages")):
        with pytest.raises(rec.RecordError, match=text):
            rt.recorder.start(nodes)
    with pytest.raises(rec.RecordError, match="nothing"):
        await rt.recorder.stop()
    rt.recorder.start(["l"])
    with pytest.raises(rec.RecordError, match="already"):
        rt.recorder.start(["l"])
    assert await rt.recorder.stop() is None and rt.recorder.list() == []  # no message: nothing kept
    for rid in ("../secrets", "2026-01-01-000000", ""):
        with pytest.raises(KeyError):
            rt.recorder.load(rid)


async def test_private_files(rt, tmp_path) -> None:
    await rt.deploy(flow(nd("l", "lamp")))
    rid = await record(rt, "l", 1)
    path = tmp_path / "recordings" / f"{rid}.jsonl"
    assert path.stat().st_mode & 0o077 == 0
    assert "/recordings/" in (tmp_path / ".gitignore").read_text().splitlines()
    (tmp_path / "recordings" / "2020-01-01-000000.jsonl").write_text("not json")
    assert [r["id"] for r in rt.recorder.list()] == [rid]
    rt.recorder.start(["l"])
    rt.nodes["l"]._deliver({"payload": 2})
    await rt.recorder.close()  # Wirefly stops: kept
    assert len(rt.recorder.list()) == 2


# ----------------------------------------------------------------------- API


def test_the_api(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    (tmp_path / "flows" / "f1.yaml").write_text(
        json.dumps(
            {
                "id": "f1",
                "label": "F",
                "nodes": [
                    {"id": "go", "type": "inject", "x": 0, "y": 0, "config": {"payload": "21"}, "wires": [["a"]]},
                    {"id": "a", "type": "function", "x": 0, "y": 0, "config": {"code": DOUBLE}, "wires": [["d"]]},
                    {"id": "d", "type": "debug", "x": 0, "y": 0, "config": {}, "wires": []},
                ],
            }
        )
    )
    with TestClient(create_app(tmp_path)) as c:
        assert c.get("/api/recordings").json() == {"recording": None, "recordings": []}
        assert c.get("/api/replay").json() is None
        assert c.post("/api/recordings", json={"nodes": ["go"]}).status_code == 409
        assert c.post("/api/recordings", json={"nodes": ["a"]}).json()["recording"]["count"] == 0
        c.post("/api/nodes/go/inject")
        time.sleep(0.2)
        rid = c.post("/api/recordings/stop").json()["id"]
        got = c.get(f"/api/recordings/{rid}").json()
        assert got["count"] == 1 and got["messages"][0]["msg"]["payload"] == 21
        assert c.post(f"/api/recordings/{rid}/replay", json={"index": 7}).status_code == 404
        assert c.post(f"/api/recordings/{rid}/replay", json={}).json()["hold"] is True  # the default
        time.sleep(0.3)
        report = c.get("/api/replay").json()
        assert [(s["kind"], s["node"]) for s in report["steps"]] == [("sent", "a"), ("held", "d")]
        assert c.post("/api/replay/stop").status_code == 200
        assert c.get("/api/recordings/..%2Fx").status_code in (404, 405)
        assert c.delete(f"/api/recordings/{rid}").status_code == 200
        assert c.delete(f"/api/recordings/{rid}").status_code == 404


def test_admins_only() -> None:
    for role in ("dashboard", "view"):
        assert not allowed(role, "GET", "/api/recordings") and not allowed(role, "POST", "/api/recordings/x/replay")
        assert not allowed(role, "GET", "/api/replay")
    assert visible({"t": "recording"}, set()) is None and visible({"t": "replay"}, set()) is None


def test_a_backup_seals_the_recordings(tmp_path: Path) -> None:
    from pathlib import PurePosixPath

    from wirefly import backup

    assert backup._private(PurePosixPath("recordings/2026-01-01-000000.jsonl"), [])
