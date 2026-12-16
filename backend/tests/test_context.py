"""Context stores: kept across redeploys and restarts, shown and edited through the API."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly import context as context_mod
from wirefly.auth.roles import allowed, visible
from wirefly.context import Context, ContextStores, context_rows
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app

REG = default_registry()

COUNT = """
def on_message(msg, send):
    n = context.get("n", 0) + 1
    context.set("n", n)
    flow.set("last", n)
    global_.set("total", global_.get("total", 0) + 1)
    msg["payload"] = n
    return msg
"""


def ctx_file(root: Path) -> dict:
    return json.loads((root / "context" / "context.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ the stores


def test_context_basics_and_change_events() -> None:
    events: list[dict] = []
    stores = ContextStores(events.append)
    g = stores.global_
    g.set("a", 1)
    g.set("b", [1, 2])
    assert (g.get("a"), g.get("zz", "d"), sorted(g.keys()), g.items()) == (1, "d", ["a", "b"], {"a": 1, "b": [1, 2]})
    stores.flow("f1").set("x", True)
    stores.node("n1").set("y", None)
    stores.flush()
    assert events == [
        {"t": "context", "scope": "flow", "id": "f1"},
        {"t": "context", "scope": "global", "id": ""},
        {"t": "context", "scope": "node", "id": "n1"},
    ]
    events.clear()
    g.delete("missing")  # nothing removed: nothing announced
    stores.node("n1").clear()
    stores.node("n1").clear()
    stores.flush()
    stores.flush()
    assert events == [{"t": "context", "scope": "node", "id": "n1"}]
    assert stores.get("flow", "f1") is stores.flow("f1") and stores.get("global") is g


def test_memory_only_without_a_project(tmp_path: Path) -> None:
    stores = ContextStores()
    stores.global_.set("a", 1)
    stores.flush()
    assert stores.path is None and list(tmp_path.iterdir()) == []


def test_written_and_read_back(tmp_path: Path) -> None:
    stores = ContextStores()
    stores.open(tmp_path)
    assert not (tmp_path / "context").exists()  # nothing kept yet: no folder, no .gitignore line
    stores.global_.set("é", {"deep": [1, "ü", None]})
    stores.flow("f1").set("s", "\ud800 lone surrogate")
    stores.node("n1").set("k", 3.5)
    stores.node("empty")  # an empty context is not written
    stores.flush()
    assert ctx_file(tmp_path) == {
        "global": {"é": {"deep": [1, "ü", None]}},
        "flows": {"f1": {"s": "\ud800 lone surrogate"}},
        "nodes": {"n1": {"k": 3.5}},
    }
    assert "/context/" in (tmp_path / ".gitignore").read_text()

    again = ContextStores()
    again.open(tmp_path)
    assert again.global_.items() == {"é": {"deep": [1, "ü", None]}}
    assert again.flow("f1").get("s") == "\ud800 lone surrogate"
    assert again.node("n1").get("k") == 3.5


def test_values_that_are_not_json_stay_in_memory(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    stores = ContextStores()
    stores.open(tmp_path)
    g = stores.global_
    g.set("ok", 1)
    g.set("obj", object())
    g.set("nan", float("nan"))
    g.set("set", {1, 2})
    g._data[("tuple", "key")] = 1  # set by code that ignored the str annotation
    g.set("ok", 2)
    with caplog.at_level(logging.WARNING, "wirefly.context"):
        stores.flush()
        g.set("ok", 3)
        stores.flush()  # each is reported once, not at every write
    assert ctx_file(tmp_path)["global"] == {"ok": 3}
    assert g.get("nan") != g.get("nan") and isinstance(g.get("obj"), object)  # still there in memory
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 4
    assert any("'obj' holds a object, not JSON" in w for w in warnings)
    assert any("is not a text key" in w for w in warnings)


@pytest.mark.parametrize("text", ["{broken", "[1, 2]", '"text"'])
def test_an_unreadable_file_starts_empty(tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "context").mkdir()
    (tmp_path / "context" / "context.json").write_text(text)
    stores = ContextStores()
    with caplog.at_level(logging.WARNING, "wirefly.context"):
        stores.open(tmp_path)
    assert stores.global_.items() == {} and stores.flows == {} and stores.nodes == {}
    assert "starting empty" in caplog.text
    stores.global_.set("a", 1)
    stores.flush()
    assert ctx_file(tmp_path)["global"] == {"a": 1}  # and the next write repairs it


def test_odd_shapes_in_the_file_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "context").mkdir()
    (tmp_path / "context" / "context.json").write_text(
        json.dumps({"global": [1], "flows": {"f1": "nope", "f2": {"a": 1}}, "nodes": None, "other": 1})
    )
    stores = ContextStores()
    stores.open(tmp_path)
    assert stores.global_.items() == {} and stores.flow("f1").items() == {} and stores.flow("f2").get("a") == 1


def test_prune_drops_gone_flows_and_nodes(tmp_path: Path) -> None:
    events: list[dict] = []
    stores = ContextStores(events.append)
    stores.open(tmp_path)
    stores.flow("f1").set("a", 1)
    stores.flow("f2").set("a", 2)
    stores.node("n1").set("a", 1)
    stores.node("n2")  # empty: dropped silently
    stores.flush()
    events.clear()
    stores.prune(["f1"], ["n9"])
    stores.flush()
    assert set(stores.flows) == {"f1"} and stores.nodes == {}
    assert events == [{"t": "context", "scope": "flow", "id": "f2"}, {"t": "context", "scope": "node", "id": "n1"}]
    assert ctx_file(tmp_path) == {"global": {}, "flows": {"f1": {"a": 1}}, "nodes": {}}


async def test_writes_are_grouped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(context_mod, "SAVE_DELAY", 0.05)
    events: list[dict] = []
    stores = ContextStores(events.append)
    stores.open(tmp_path)
    for i in range(100):
        stores.global_.set("i", i)
    assert not (tmp_path / "context").exists() and events == []
    await asyncio.sleep(0.15)
    assert ctx_file(tmp_path)["global"] == {"i": 99}
    assert events == [{"t": "context", "scope": "global", "id": ""}]


def test_rows_for_the_editor() -> None:
    ctx = Context()
    ctx.set("b", {"x": [1, 2]})
    ctx.set("a", "text")
    ctx.set("big", 2**60)  # the browser would round it: shown, not editable
    ctx.set("tuple", (1, 2))
    ctx.set("long", "x" * 300_000)
    ctx.set("obj", object())
    rows = {r["key"]: r for r in context_rows(ctx)}
    assert [r["key"] for r in context_rows(ctx)] == ["a", "b", "big", "long", "obj", "tuple"]
    assert rows["a"] == {"key": "a", "value": "text", "stored": True, "editable": True}
    assert rows["b"]["value"] == {"x": [1, 2]} and rows["b"]["editable"]
    assert rows["big"]["stored"] and not rows["big"]["editable"] and isinstance(rows["big"]["value"], str)
    assert rows["tuple"] == {"key": "tuple", "value": [1, 2], "stored": True, "editable": False}
    assert rows["long"]["stored"] and not rows["long"]["editable"] and len(rows["long"]["value"]) < 300_000
    assert not rows["obj"]["stored"] and not rows["obj"]["editable"]
    json.dumps([r["value"] for r in rows.values()], allow_nan=False)  # every row is JSON for the browser


# ------------------------------------------------------------------ runtime


def nd(id: str, type: str, wires: list[list[str]] | None = None, flow_id: str = "f1", **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow_id, config=config, wires=wires or [])


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


async def test_node_context_survives_a_redeploy_and_goes_with_the_node() -> None:
    rt = Runtime(REG)
    await rt.deploy([FlowDef(id="f1", label="F", nodes=[nd("inj", "inject", [["fn"]]), nd("fn", "function", code=COUNT)])])
    rt.inject("inj")
    rt.inject("inj")
    await settle()
    assert rt.node_context("fn").get("n") == 2
    # the node changed (its name): restarted, its context kept
    await rt.deploy([FlowDef(id="f1", label="F", nodes=[nd("inj", "inject", [["fn"]]), nd("fn", "function", code=COUNT, name="x")])])
    rt.inject("inj")
    await settle()
    assert rt.node_context("fn").get("n") == 3
    assert rt.flow_context("f1").get("last") == 3 and rt.global_context.get("total") == 3
    # removed: its context with it; the flow tab removed: its context with it; the global one stays
    await rt.deploy([FlowDef(id="f2", label="G", nodes=[nd("other", "debug", flow_id="f2")])])
    assert "fn" not in rt.contexts.nodes and "f1" not in rt.contexts.flows
    assert rt.global_context.get("total") == 3
    await rt.stop()


def flows_body(*nodes: dict) -> dict:
    return {"tabs": [{"id": "f1", "label": "F", "nodes": list(nodes), "edges": [{"source": "inj", "target": "fn"}]}]}


def node(id: str, type: str, **config) -> dict:
    return {"id": id, "type": type, "x": 0, "y": 0, "config": config}


COUNTING = flows_body(node("inj", "inject"), node("fn", "function", code=COUNT))


def wait_for(predicate, timeout: float = 2.0) -> None:
    import time

    end = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_context_survives_a_restart_of_wirefly(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json=COUNTING).status_code == 200
        for _ in range(2):
            assert c.post("/api/nodes/inj/inject").status_code == 200
        wait_for(lambda: c.get("/api/context/node", params={"id": "fn"}).json()["values"] != [])
    # stopping wrote everything, without waiting for the grouped write
    assert ctx_file(tmp_path)["nodes"]["fn"] == {"n": 2}
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/nodes/inj/inject").status_code == 200
        wait_for(lambda: c.get("/api/context/node", params={"id": "fn"}).json()["values"][0]["value"] == 3)
        assert c.get("/api/context/flow", params={"id": "f1"}).json()["values"][0] == {
            "key": "last", "value": 3, "stored": True, "editable": True,
        }
        assert c.get("/api/context/global").json()["values"][0]["value"] == 3


# ------------------------------------------------------------------ API


def test_api_reads_sets_and_deletes(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json=COUNTING).status_code == 200
        assert c.get("/api/context/global").json() == {"scope": "global", "id": "", "values": []}
        stores = c.app.state.runtime.contexts
        made = stores.flows.pop("f1")  # (the Function node made it when it started)
        assert c.get("/api/context/flow", params={"id": "f1"}).json()["values"] == []
        assert "f1" not in stores.flows  # reading created nothing
        stores.flows["f1"] = made
        r = c.put("/api/context/global", params={"key": "mode"}, json={"value": {"on": True, "list": [1, "a"]}})
        assert r.status_code == 200
        assert r.json()["values"] == [{"key": "mode", "value": {"on": True, "list": [1, "a"]}, "stored": True, "editable": True}]
        assert c.put("/api/context/flow", params={"id": "f1", "key": "x"}, json={"value": None}).status_code == 200
        assert c.put("/api/context/node", params={"id": "fn", "key": "n", "value": 1}, json={"value": 41}).status_code == 200
        assert c.post("/api/nodes/inj/inject").status_code == 200
        wait_for(lambda: c.get("/api/context/node", params={"id": "fn"}).json()["values"][0]["value"] == 42)
        # one key, then every key
        assert c.delete("/api/context/flow", params={"id": "f1", "key": "x"}).json()["values"] == [
            {"key": "last", "value": 42, "stored": True, "editable": True}
        ]
        assert c.delete("/api/context/flow", params={"id": "f1", "key": "missing"}).status_code == 200
        assert c.delete("/api/context/flow", params={"id": "f1"}).json()["values"] == []
    assert ctx_file(tmp_path)["global"] == {"mode": {"on": True, "list": [1, "a"]}, "total": 1}


def test_api_refuses_what_it_cannot_do(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json=COUNTING).status_code == 200
        assert c.get("/api/context/other").status_code == 404
        assert c.get("/api/context/flow", params={"id": "nope"}).status_code == 404
        assert c.get("/api/context/flow").status_code == 404
        assert c.get("/api/context/node", params={"id": "nope"}).status_code == 404
        assert c.put("/api/context/node", params={"id": "nope", "key": "k"}, json={"value": 1}).status_code == 404
        assert c.delete("/api/context/node", params={"id": "nope"}).status_code == 404
        assert c.put("/api/context/global", params={"key": ""}, json={"value": 1}).status_code == 422
        assert c.put("/api/context/global", params={"key": "k" * 201}, json={"value": 1}).status_code == 422
        assert c.put("/api/context/global", params={"key": "k" * 200}, json={"value": 1}).status_code == 200
        assert c.put("/api/context/global", params={"key": "k"}, json={"other": 1}).status_code == 422
        assert c.put("/api/context/global", params={"key": "k"}, json=[1]).status_code == 422
        r = c.put("/api/context/global", params={"key": "k"}, content=b'{"value": NaN}', headers={"content-type": "application/json"})
        assert r.status_code == 422 and "JSON" in r.json()["detail"]
        assert c.put("/api/context/global", params={"key": "k"}, json={"value": 1}).status_code == 200
        assert [v["key"] for v in c.get("/api/context/global").json()["values"]] == ["k", "k" * 200]


async def test_changes_are_announced_on_the_bus() -> None:
    rt = Runtime(REG)
    q = rt.bus.subscribe()
    rt.global_context.set("k", 1)
    rt.contexts.flush()
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    flat = [e for ev in events for e in (ev.get("events", [ev]) if ev.get("t") == "batch" else [ev])]
    assert {"t": "context", "scope": "global", "id": ""} in flat
    rt.bus.unsubscribe(q)


def test_only_admins_see_or_change_the_context() -> None:
    for role in ("dashboard", "view"):
        for method in ("GET", "PUT", "DELETE"):
            assert not allowed(role, method, "/api/context/global")
    assert allowed("admin", "PUT", "/api/context/global")
    assert visible({"t": "context", "scope": "global", "id": ""}, set()) is None
