"""Breakpoints: messages held on their way into a node, continued (changed or not), stepped, dropped."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly import debugger as debugger_mod
from wirefly.auth.roles import allowed, visible
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app

REG = default_registry()
DOUBLE = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def chain() -> list[FlowDef]:
    # in → a (double) → b (double) → dbg
    return [
        FlowDef(
            id="f1",
            label="F",
            nodes=[
                nd("in", "inject", [["a"]], payload="1"),
                nd("a", "function", [["b"]], code=DOUBLE),
                nd("b", "function", [["dbg"]], code=DOUBLE),
                nd("dbg", "debug"),
            ],
        )
    ]


def seen(rt: Runtime) -> list:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug"]


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


async def test_a_breakpoint_holds_then_continue() -> None:
    rt = Runtime(REG)
    await rt.deploy(chain())
    dbg = rt.debugger
    assert not dbg.active
    dbg.set_breakpoint("b", True)
    rt.inject("in")
    await settle()
    assert seen(rt) == [] and len(dbg.held) == 1
    h = dbg.held[0]
    assert (h.node, h.source, h.msg["payload"]) == ("b", "a", 2)
    dbg.release(h.id)
    await settle()
    assert seen(rt) == [4] and dbg.held == []
    # the breakpoint stays: the next message is held too
    rt.inject("in")
    await settle()
    assert len(dbg.held) == 1
    dbg.set_breakpoint("b", False)
    assert dbg.held  # removing a breakpoint does not let what it holds go
    dbg.release_all()
    await settle()
    assert seen(rt) == [4, 4]
    await rt.stop()


async def test_continue_with_a_changed_message_and_drop() -> None:
    rt = Runtime(REG)
    await rt.deploy(chain())
    rt.debugger.set_breakpoint("a", True)
    rt.inject("in")
    rt.inject("in")
    await settle()
    first, second = rt.debugger.held
    msgid = first.msg["_msgid"]
    rt.debugger.release(first.id, {"payload": 10})
    rt.debugger.drop(second.id)
    await settle()
    assert seen(rt) == [40]
    assert [e["value"]["_msgid"] for e in rt.debug_log if e["kind"] == "debug"] == [msgid]  # kept when not given
    await rt.stop()


async def test_step_goes_node_by_node() -> None:
    rt = Runtime(REG)
    await rt.deploy(chain())
    dbg = rt.debugger
    dbg.set_breakpoint("a", True)
    rt.inject("in")
    await settle()
    dbg.set_breakpoint("a", False)
    dbg.release(dbg.held[0].id, step=True)  # into a; what a sends is held at b
    await settle()
    assert [(h.node, h.source, h.msg["payload"]) for h in dbg.held] == [("b", "a", 2)]
    assert dbg.stepping == set()  # a sent once: its step is over
    dbg.release(dbg.held[0].id, step=True)  # into b; held at dbg
    await settle()
    assert [(h.node, h.msg["payload"]) for h in dbg.held] == [("dbg", 4)]
    dbg.release(dbg.held[0].id)  # continue: nothing held any more
    await settle()
    assert seen(rt) == [4] and not dbg.active
    await rt.stop()


async def test_a_step_into_a_node_that_sends_nothing_ends_at_the_next_continue() -> None:
    rt = Runtime(REG)
    await rt.deploy(chain())
    dbg = rt.debugger
    dbg.set_breakpoint("dbg", True)
    rt.inject("in")
    await settle()
    dbg.release(dbg.held[0].id, step=True)  # Debug sends nothing
    await settle()
    assert dbg.stepping == {"dbg"}
    dbg.release_all()
    assert dbg.stepping == set()
    await rt.stop()


async def test_a_message_to_a_node_gone_is_dropped_and_a_deploy_forgets_it() -> None:
    rt = Runtime(REG)
    await rt.deploy(chain())
    dbg = rt.debugger
    dbg.set_breakpoint("b", True)
    rt.inject("in")
    await settle()
    flows = chain()
    flows[0].nodes = [n for n in flows[0].nodes if n.id != "b"]
    await rt.deploy(flows)
    assert dbg.breakpoints == set() and dbg.held == []
    # a restarted node keeps its breakpoint and what waits for it
    await rt.deploy(chain())
    dbg.set_breakpoint("b", True)
    rt.inject("in")
    await settle()
    flows = chain()
    flows[0].nodes[2] = nd("b", "function", [["dbg"]], code=DOUBLE, name="renamed")
    await rt.deploy(flows)
    assert dbg.breakpoints == {"b"} and len(dbg.held) == 1
    assert dbg.release(dbg.held[0].id) is True
    await settle()
    assert seen(rt) == [4]
    await rt.stop()


async def test_at_most_max_held(monkeypatch) -> None:
    monkeypatch.setattr(debugger_mod, "MAX_HELD", 2)
    rt = Runtime(REG)
    q = rt.bus.subscribe()
    await rt.deploy(chain())
    rt.debugger.set_breakpoint("a", True)
    for _ in range(4):
        rt.inject("in")
    await settle()
    assert len(rt.debugger.held) == 2 and seen(rt) == [4, 4]  # the others went through
    events = []
    while not q.empty():
        ev = q.get_nowait()
        events.extend(ev["events"] if ev.get("t") == "batch" else [ev])
    assert sum(e.get("t") == "toast" for e in events) == 1
    held = [e for e in events if e.get("t") == "debugger"][-1]
    assert held["breakpoints"] == ["a"] and len(held["held"]) == 2 and held["held"][0]["msg"]["payload"] == 1
    await rt.stop()


async def test_links_and_inject_buttons_are_held_too() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="F",
                nodes=[
                    nd("in", "inject", [["out"]], payload="5"),
                    nd("out", "link-out", channel="c"),
                    nd("lin", "link-in", [["dbg"]], channel="c"),
                    nd("dbg", "debug"),
                ],
            )
        ]
    )
    rt.debugger.set_breakpoint("lin", True)
    rt.inject("in")
    await settle()
    assert [(h.node, h.source) for h in rt.debugger.held] == [("lin", "out")]
    rt.debugger.release_all()
    await settle()
    assert seen(rt) == [5]
    await rt.stop()


# ------------------------------------------------------------------ API


def api_flows() -> dict:
    def n(id: str, type: str, **cfg) -> dict:
        return {"id": id, "type": type, "x": 0, "y": 0, "config": cfg}

    return {
        "tabs": [
            {
                "id": "f1",
                "label": "F",
                "nodes": [n("in", "inject", payload="1"), n("a", "function", code=DOUBLE), n("dbg", "debug")],
                "edges": [{"source": "in", "target": "a"}, {"source": "a", "target": "dbg"}],
            }
        ]
    }


def wait_for(predicate) -> None:
    import time

    end = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_api(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as c:
        assert c.put("/api/flows", json=api_flows()).status_code == 200
        assert c.get("/api/debugger").json() == {"rev": 0, "breakpoints": [], "stepping": [], "held": []}
        assert c.put("/api/debugger/breakpoints/nope", json={"on": True}).status_code == 404
        assert c.put("/api/debugger/breakpoints/nope", json={"on": False}).status_code == 200
        assert c.put("/api/debugger/breakpoints/a", json={}).status_code == 422
        assert c.put("/api/debugger/breakpoints/a", json={"on": True}).json()["breakpoints"] == ["a"]
        c.post("/api/nodes/inj/inject")
        c.post("/api/nodes/in/inject")
        wait_for(lambda: c.get("/api/debugger").json()["held"])
        held = c.get("/api/debugger").json()["held"][0]
        assert (held["node"], held["source"], held["msg"]["payload"]) == ("a", "in", 1)
        assert c.post("/api/debugger/held/999/continue").status_code == 404
        assert c.post("/api/debugger/held/999/drop").status_code == 404
        assert c.post(f"/api/debugger/held/{held['id']}/continue", json={"msg": "x"}).status_code == 422
        r = c.post(f"/api/debugger/held/{held['id']}/continue", json={"msg": {"payload": 21}, "step": True}).json()
        assert r["held"] == []
        wait_for(lambda: c.get("/api/debugger").json()["held"])
        held = c.get("/api/debugger").json()["held"][0]
        assert (held["node"], held["msg"]["payload"]) == ("dbg", 42)
        assert c.post(f"/api/debugger/held/{held['id']}/drop").json()["held"] == []

        c.post("/api/nodes/in/inject")
        wait_for(lambda: c.get("/api/debugger").json()["held"])
        assert c.post("/api/debugger/continue").json()["held"] == []
        c.post("/api/nodes/in/inject")
        wait_for(lambda: c.get("/api/debugger").json()["held"])
        r = c.delete("/api/debugger/breakpoints").json()
        assert (r["breakpoints"], r["stepping"], r["held"]) == ([], [], []) and r["rev"] > 0
        assert app.state.runtime.debugger.active is False
        assert c.post(f"/api/debugger/held/{held['id']}/continue").status_code == 404  # no body: as it was


def test_only_admins_debug() -> None:
    for role in ("dashboard", "view"):
        assert not allowed(role, "GET", "/api/debugger")
        assert not allowed(role, "PUT", "/api/debugger/breakpoints/a")
    assert visible({"t": "debugger", "held": []}, set()) is None
