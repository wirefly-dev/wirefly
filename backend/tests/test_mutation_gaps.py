"""Tests written to kill mutations that the existing suite let survive.

Each test names the code it protects in its docstring. Every one of them passes on the
current code and fails when the behaviour it pins is broken.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from wirefly import server as server_module
from wirefly.events import MAX_DEPTH, MAX_ITEMS, MAX_STR, sanitize
from wirefly.node import Node
from wirefly.nodes.mqtt import BrokerConnection
from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime, expand_env
from wirefly.server import ApiEdge, ApiFlows, ApiNode, ApiTab, api_to_flows, create_app
from wirefly.subflows import SubflowDef, SubflowParam, expand, out_port

REG = default_registry()


class StopProbe(Node):
    """Records, when it is stopped, whether its worker and its background task are already finished."""

    type = "t-stop-probe"

    async def on_start(self) -> None:
        self.long_task = self.create_task(asyncio.sleep(30))
        self.seen: tuple[bool, bool] | None = None

    async def on_stop(self) -> None:
        self.seen = (self._worker is not None and self._worker.done(), self.long_task.done())


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, uses: dict[str, str] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [], uses=dict(uses or {}))


def drain(queue: asyncio.Queue[Any]) -> list[Any]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MQTT broker node would connect at start: its connection is never started here."""
    monkeypatch.setattr(BrokerConnection, "start", lambda self: None)


# ================================================================ server: service wires


def test_service_edges_are_not_message_wires(tmp_path) -> None:
    """server._graph_defs: an edge that carries a service slot is not a message wire."""
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        tab = {
            "id": "f1",
            "label": "F",
            "nodes": [
                {"id": "srv", "type": "mqtt-broker", "config": {"address": "mqtt.local:1883"}},
                {"id": "out", "type": "mqtt-out", "config": {"topic": "a/b"}},
            ],
            "edges": [{"source": "srv", "target": "out", "service": "broker"}],
        }
        r = client.put("/api/flows", json={"tabs": [tab]})
        assert r.status_code == 200 and r.json()["errors"] == {}
        defs = app.state.runtime.defs
        assert sum(defs["srv"].wires, []) == []  # the server gets no message wire to the consumer
        assert defs["out"].uses == {"broker": "srv"}


def test_service_wires_inside_an_instance_point_to_its_own_copy_of_the_server() -> None:
    """subflows._Level.concrete: `uses` is rewritten to the instance-prefixed server id."""
    sf = SubflowDef(
        "pair",
        "Pair",
        nodes=[
            NodeDef("srv", "mqtt-broker", "pair", {"address": "mqtt.local:1883"}),
            NodeDef("out", "mqtt-out", "pair", {"topic": "a/b"}, uses={"broker": "srv"}),
        ],
    )
    ex = expand(flow(nd("s1", "subflow:pair"), nd("s2", "subflow:pair")), [sf], REG)
    nodes = {n.id: n for n in ex.flows[0].nodes}
    assert set(nodes) == {"s1~srv", "s1~out", "s2~srv", "s2~out"}
    assert nodes["s1~out"].uses == {"broker": "s1~srv"}
    assert nodes["s2~out"].uses == {"broker": "s2~srv"}


async def test_a_removed_widget_forgets_its_value() -> None:
    """runtime._stop_node: the value of a widget is dropped with its node."""
    rt = Runtime(REG)
    await rt.deploy(flow(nd("g", "ui-gauge")))
    rt.set_widget_value("g", 5)
    assert rt.widget_values["g"] == 5
    await rt.deploy([])  # the gauge is removed from the flows
    assert "g" not in rt.widget_values
    assert "g" not in rt.snapshot()["values"]
    await rt.stop()


async def test_a_full_queue_is_reported_as_a_red_status_not_raised() -> None:
    """node.Node._deliver: a full input queue (asyncio.QueueFull) drops the message and reports it."""
    rt = Runtime(REG)
    await rt.deploy(flow(nd("dbg", "debug")))
    node = rt.nodes["dbg"]
    for i in range(1000):  # no await in between: nothing consumes the queue
        node._deliver({"payload": i})
    assert node._queue.qsize() == 1000
    node._deliver({"payload": "overflow"})  # must not raise
    assert node._queue.qsize() == 1000
    assert rt.statuses["dbg"] == {"color": "red", "text": "queue full — dropping messages"}
    await rt.stop()


async def test_on_stop_runs_after_the_worker_and_the_tasks_are_finished() -> None:
    """node.Node._stop: on_stop is called once the worker and the background tasks are done."""
    reg = default_registry()
    reg.register_all([StopProbe])
    rt = Runtime(reg)
    await rt.deploy(flow(nd("p", "t-stop-probe")))
    probe = rt.nodes["p"]
    assert isinstance(probe, StopProbe)
    await rt.stop()
    assert probe.seen == (True, True)


def test_a_nested_instance_parameter_overrides_the_enclosing_one() -> None:
    """subflows._Level.child: an instance's own parameter wins over the one of its enclosing instance."""
    inner = SubflowDef(
        "inner",
        "Inner",
        params=[SubflowParam("x", "X", "str", "9")],
        nodes=[NodeDef("t", "debug", "inner", {"name": "${x}"})],
    )
    outer = SubflowDef(
        "outer",
        "Outer",
        params=[SubflowParam("x", "X", "str", "1")],
        nodes=[NodeDef("ii", "subflow:inner", "outer", {"x": "2"})],
    )
    ex = expand(flow(nd("o", "subflow:outer")), [inner, outer], REG)
    nodes = {n.id: n for n in ex.flows[0].nodes}
    assert set(nodes) == {"o~ii~t"}
    assert nodes["o~ii~t"].env is not None and nodes["o~ii~t"].env["x"] == "2"
    assert expand_env(nodes["o~ii~t"].config, nodes["o~ii~t"].env) == {"name": "2"}


# ================================================================ server: JSON input checks


def test_a_widget_value_of_infinity_or_nan_is_refused(tmp_path) -> None:
    """server.finite_json: Infinity and -Infinity are refused, not only NaN (they are not JSON either)."""
    headers = {"content-type": "application/json"}
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        post = lambda body: client.post("/api/widgets/nope", content=body, headers=headers)  # noqa: E731
        assert post(b'{"value": Infinity}').status_code == 422
        assert post(b'{"value": -Infinity}').status_code == 422
        assert post(b'{"value": NaN}').status_code == 422
        assert post(b'{"value": 1.5}').status_code == 404  # valid JSON gets past the check (no such node)


def _nested(depth: int, leaf: str) -> str:
    return "[" * depth + leaf + "]" * depth


def test_finite_json_depth_limit_is_exactly_100_levels() -> None:
    """server.finite_json depth limit: 100 nested levels are checked, the 101st is refused."""
    value: Any = 1
    for _ in range(100):
        value = [value]
    assert server_module.finite_json(value) is value  # 100 levels: accepted
    with pytest.raises(ValueError, match="nested more than 100 levels"):
        server_module.finite_json([value])  # 101 levels: refused
    with pytest.raises(ValueError, match="nested more than 100 levels"):
        server_module.finite_json(_nested_list(150, float("nan")))  # deep and not finite: refused


def _nested_list(depth: int, leaf: Any) -> Any:
    value: Any = leaf
    for _ in range(depth):
        value = [value]
    return value


def test_widget_values_nested_up_to_the_limit_pass_the_check(tmp_path) -> None:
    """server.widget: shallow and limit-deep numbers get past the JSON check (no such node → 404)."""
    headers = {"content-type": "application/json"}
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        post = lambda text: client.post("/api/widgets/nope", content=('{"value": %s}' % text).encode(), headers=headers)  # noqa: E731
        assert post(_nested(50, "1")).status_code == 404
        assert post(_nested(100, "1")).status_code == 404


def test_widget_value_nested_too_deep_gets_a_422(tmp_path) -> None:
    headers = {"content-type": "application/json"}
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        post = lambda text: client.post("/api/widgets/nope", content=('{"value": %s}' % text).encode(), headers=headers)  # noqa: E731
        assert post(_nested(101, "1")).status_code == 422
        assert post(_nested(150, "NaN")).status_code == 422


def test_an_import_whose_flows_would_not_deploy_is_refused(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """server.import_node_red: the converted result is validated like a deploy (duplicate node ids → 422)."""

    def duplicate_ids(flows: Any, taken: Any) -> dict[str, Any]:
        node = {"id": "a", "type": "inject", "config": {}}
        return {"tabs": [{"id": "t", "label": "T", "nodes": [node, {**node, "type": "debug"}], "edges": []}], "subflows": []}

    monkeypatch.setattr(server_module, "convert_node_red", duplicate_ids)
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        assert client.post("/api/import/node-red", json={"flows": []}).status_code == 422
    monkeypatch.setattr(server_module, "convert_node_red", lambda flows, taken: {"tabs": [], "subflows": []})
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        assert client.post("/api/import/node-red", json={"flows": []}).status_code == 200


def test_a_wire_to_a_node_outside_the_tab_is_not_kept() -> None:
    """server._graph_defs: a message edge whose target is not in the tab is dropped."""
    data = ApiFlows(
        tabs=[ApiTab(id="f1", label="F", nodes=[ApiNode(id="inj", type="inject")], edges=[ApiEdge(source="inj", target="ghost")])]
    )
    (tab,) = api_to_flows(data, REG)
    assert sum(tab.nodes[0].wires, []) == []


# ================================================================ runtime routing and status


async def test_routing_to_an_output_that_does_not_exist_is_a_no_op() -> None:
    """runtime.route: an output index equal to the number of wires is out of range, not an error."""
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]]), nd("dbg", "debug")))
    node = rt.nodes["inj"]
    events = rt.bus.subscribe()
    await rt.route(node, {"payload": 1}, output=1)  # inject has one output: index 1 does not exist
    await rt.route(node, {"payload": 1}, output=7)
    assert [e for e in drain(events) if e["t"] == "wire"] == []
    assert rt.debug_log[-1]["kind"] == "output"  # the attempt itself is still logged
    await rt.stop()


async def test_an_unchanged_status_is_sent_to_status_nodes_once() -> None:
    """runtime.set_status: setting the status a node already has is a no-op (no event, no message)."""
    rt = Runtime(REG)
    await rt.deploy(flow(nd("src", "debug"), nd("st", "status", [["dbg"]]), nd("dbg", "debug")))
    events = rt.bus.subscribe()
    green = {"color": "green", "text": "ok"}
    rt.set_status("src", green)
    rt.set_status("src", dict(green))
    await settle()
    status_events = [e for e in drain(events) if e["t"] == "status" and e["node"] == "src"]
    assert len(status_events) == 1
    payloads = [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug" and e["nodeId"] == "dbg"]
    assert payloads == ["ok"]
    await rt.stop()


# ================================================================ events: sanitize


def test_non_finite_numbers_are_spelled_as_javascript_spells_them() -> None:
    """events.sanitize: NaN and ±Infinity become the JavaScript spellings, not Python's."""
    assert sanitize(float("nan")) == "NaN"
    assert sanitize(float("inf")) == "Infinity"
    assert sanitize(float("-inf")) == "-Infinity"
    assert sanitize({"v": [float("inf")]}) == {"v": ["Infinity"]}


def test_a_list_of_exactly_max_items_has_no_more_items_marker() -> None:
    """events.sanitize lists: the marker appears only beyond MAX_ITEMS."""
    exact = sanitize(list(range(MAX_ITEMS)))
    assert len(exact) == MAX_ITEMS and exact[-1] == MAX_ITEMS - 1
    over = sanitize(list(range(MAX_ITEMS + 1)))
    assert len(over) == MAX_ITEMS + 1 and over[-1] == "… 1 more items"


def test_a_dict_of_exactly_max_items_has_no_marker_and_one_more_key_gets_one() -> None:
    """events.sanitize dicts: the marker key appears only beyond MAX_ITEMS."""
    exact = sanitize({i: i for i in range(MAX_ITEMS)})
    assert len(exact) == MAX_ITEMS and "…" not in exact
    over = sanitize({i: i for i in range(MAX_ITEMS + 1)})
    assert len(over) == MAX_ITEMS + 1 and over["…"] == "1 more keys"


def test_strings_are_cut_only_beyond_max_str() -> None:
    """events.sanitize strings: MAX_STR characters are kept whole; one more is cut with an ellipsis."""
    assert sanitize("a" * MAX_STR) == "a" * MAX_STR
    assert sanitize("a" * (MAX_STR + 1)) == "a" * MAX_STR + "…"


def test_nesting_is_replaced_exactly_at_max_depth() -> None:
    """events.sanitize depth: a container at depth MAX_DEPTH becomes "…"; the one above it is kept."""
    value: Any = {}
    for _ in range(MAX_DEPTH):
        value = {"k": value}  # the innermost {} sits at depth MAX_DEPTH
    out = sanitize(value)
    for _ in range(MAX_DEPTH - 1):  # walk down to the container at depth MAX_DEPTH - 1
        out = out["k"]
    assert out["k"] == "…"


# ================================================================ project files


def test_settings_equal_to_their_defaults_are_not_written(tmp_path) -> None:
    """project._dump_nodes: a config value equal to the node's default is implied, so it is not written."""
    proj = Project(tmp_path, REG)
    proj.save_flows(
        [
            FlowDef(
                "f1",
                "F",
                [NodeDef("dbg", "debug", "f1", {"name": "", "active": True}), NodeDef("dbg2", "debug", "f1", {"name": "Printer"})],
            )
        ]
    )
    nodes = {n["id"]: n for n in yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())["nodes"]}
    assert nodes["dbg"]["config"] == {}
    assert nodes["dbg2"]["config"] == {"name": "Printer"}


def test_code_equal_to_its_default_still_gets_its_py_file(tmp_path) -> None:
    """project._dump_nodes: code is always stored as a .py file, even when it equals the default."""
    proj = Project(tmp_path, REG)
    default_code = REG.get("function").Config.model_fields["code"].default  # type: ignore[union-attr]
    proj.save_flows([FlowDef("f1", "F", [NodeDef("fn", "function", "f1", {"code": default_code})])])
    assert (tmp_path / "flows" / "f1" / "fn.py").read_text() == default_code
    assert proj.load_flows()[0].nodes[0].config["code"] == default_code


# ================================================================ subflows: ports


def test_out_port_is_clamped_to_63() -> None:
    """subflows.out_port: the port is kept within 1..63."""

    def port(value: Any) -> int:
        return out_port(NodeDef("o", "subflow-out", "sf", {"port": value}))

    assert port(10**6) == 63
    assert port(64) == 63
    assert port(63) == 63
    assert port(0) == 1
    assert port(-5) == 1
    assert port("3") == 3
    assert port("x") == 1
