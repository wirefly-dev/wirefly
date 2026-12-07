"""Subflows: expansion, parameters, scopes, errors, deploy diffing, persistence and API."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.subflows import (
    IN,
    OUT,
    SubflowDef,
    SubflowParam,
    expand,
    find_cycle,
    instance_class,
    sync_types,
)

FN_DOUBLE = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"


def nd(id, type, graph="f1", wires=None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=graph, config=config, wires=wires or [])


def doubler(id="dbl", **extra) -> SubflowDef:
    """in → function(×2) → out 1"""
    return SubflowDef(
        id=id,
        label="Double",
        nodes=[nd("i", IN, id, [["fn"]]), nd("fn", "function", id, [["o"]], code=FN_DOUBLE), nd("o", OUT, id)],
        **extra,
    )


def tab(*nodes) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow", nodes=list(nodes))]


def registry(*subflows):
    reg = default_registry()
    sync_types(reg, list(subflows))
    return reg


def debugged(rt: Runtime, node: str = "dbg") -> list:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug" and e["nodeId"] == node]


def errors(rt: Runtime) -> list[str]:
    return [e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "error"]


async def run(flows, subflows, inject=("inj",), wait=0.05) -> Runtime:
    rt = Runtime(registry(*subflows))
    res = await rt.deploy(flows, subflows)
    assert not res.errors, res.errors
    for i in inject:
        rt.inject(i)
    await asyncio.sleep(wait)
    return rt


# --------------------------------------------------------------- expansion


def test_instances_are_replaced_by_their_inner_nodes() -> None:
    ex = expand(tab(nd("inj", "inject", wires=[["s1"]]), nd("s1", "subflow:dbl", wires=[["dbg"]]), nd("dbg", "debug")), [doubler()])
    nodes = {n.id: n for n in ex.flows[0].nodes}
    assert set(nodes) == {"inj", "s1~fn", "dbg"}  # ports vanish, the instance too
    assert nodes["inj"].wires == [["s1~fn"]]
    assert nodes["s1~fn"].wires == [["dbg"]]
    assert nodes["s1~fn"].flow_id == "s1"  # its own scope
    assert ex.parents == {"s1": ("f1", "s1")}
    assert ex.tabs == {"f1": "f1", "s1": "f1"}
    assert ex.edges == {("inj", 0, "s1~fn"): "inj:0->s1", ("s1~fn", 0, "dbg"): "s1:0->dbg"}


def test_nested_subflows_expand_recursively() -> None:
    wrap = SubflowDef("wrap", "Wrap", nodes=[nd("i", IN, "wrap", [["d"]]), nd("d", "subflow:dbl", "wrap", [["o"]]), nd("o", OUT, "wrap")])
    ex = expand(tab(nd("inj", "inject", wires=[["w"]]), nd("w", "subflow:wrap", wires=[["dbg"]]), nd("dbg", "debug")), [doubler(), wrap])
    nodes = {n.id: n for n in ex.flows[0].nodes}
    assert nodes["inj"].wires == [["w~d~fn"]]
    assert nodes["w~d~fn"].wires == [["dbg"]]
    assert ex.parents == {"w": ("f1", "w"), "w~d": ("w", "w~d")}
    assert ex.tabs["w~d"] == "f1"


def test_two_instances_do_not_share_nodes() -> None:
    ex = expand(tab(nd("a", "subflow:dbl"), nd("b", "subflow:dbl")), [doubler()])
    assert sorted(n.id for n in ex.flows[0].nodes) == ["a~fn", "b~fn"]


def test_pass_through_subflow_links_outside_nodes_directly() -> None:
    sf = SubflowDef("pt", "Pass", nodes=[nd("i", IN, "pt", [["o"]]), nd("o", OUT, "pt")])
    ex = expand(tab(nd("inj", "inject", wires=[["p"]]), nd("p", "subflow:pt", wires=[["dbg"]]), nd("dbg", "debug")), [sf])
    assert {n.id: n.wires for n in ex.flows[0].nodes}["inj"] == [["dbg"]]


def test_a_loop_of_pass_through_instances_terminates() -> None:
    sf = SubflowDef("pt", "Pass", nodes=[nd("i", IN, "pt", [["o"]]), nd("o", OUT, "pt")])
    ex = expand(tab(nd("a", "subflow:pt", wires=[["b"]]), nd("b", "subflow:pt", wires=[["a"]])), [sf])
    assert ex.flows[0].nodes == []


def test_outputs_map_to_ports_and_several_ports_may_feed_one_output() -> None:
    sf = SubflowDef(
        "split",
        "Split",
        nodes=[
            nd("i", IN, "split", [["sw"]]),
            nd("sw", "switch", "split", [["o1"], ["o2", "o2b"]]),
            nd("o1", OUT, "split", port=1, name="low"),
            nd("o2", OUT, "split", port=2, name="high"),
            nd("o2b", OUT, "split", port=2),
        ],
    )
    assert (sf.inputs, sf.outputs, sf.output_labels) == (1, 2, ["low", "high"])
    ex = expand(tab(nd("s", "subflow:split", wires=[["a"], ["b"]]), nd("a", "debug"), nd("b", "debug")), [sf])
    assert {n.id: n.wires for n in ex.flows[0].nodes}["s~sw"] == [["a"], ["b"]]


def test_a_subflow_without_input_port_has_no_input() -> None:
    sf = SubflowDef("src", "Source", nodes=[nd("t", "inject", "src", [["o"]]), nd("o", OUT, "src")])
    assert (sf.inputs, sf.outputs) == (0, 1)
    ex = expand(tab(nd("x", "inject", wires=[["s"]]), nd("s", "subflow:src", wires=[["dbg"]]), nd("dbg", "debug")), [sf])
    nodes = {n.id: n.wires for n in ex.flows[0].nodes}
    assert nodes["x"] == [[]] and nodes["s~t"] == [["dbg"]]


def test_a_subflow_containing_itself_is_an_error_not_a_recursion() -> None:
    sf = SubflowDef("loop", "Loop", nodes=[nd("inner", "subflow:loop", "loop")])
    ex = expand(tab(nd("s", "subflow:loop")), [sf])
    assert "s~inner" in ex.errors and "contains itself" in ex.errors["s~inner"]
    assert find_cycle([sf]) == ["loop", "loop"]
    a = SubflowDef("a", "A", nodes=[nd("x", "subflow:b", "a")])
    b = SubflowDef("b", "B", nodes=[nd("y", "subflow:a", "b")])
    assert find_cycle([a, b]) in (["a", "b", "a"], ["b", "a", "b"])
    assert find_cycle([doubler()]) is None


def test_an_unknown_subflow_stays_a_node_the_runtime_reports() -> None:
    ex = expand(tab(nd("s", "subflow:gone")), [])
    assert [n.id for n in ex.flows[0].nodes] == ["s"] and ex.errors == {}


def test_node_list_fields_follow_the_instance_prefix() -> None:
    sf = SubflowDef("c", "C", nodes=[nd("fn", "function", "c", code=FN_DOUBLE), nd("cat", "catch", "c", scope="selected nodes", nodes=["fn"])])
    ex = expand(tab(nd("s", "subflow:c")), [sf], default_registry())
    assert {n.id: n.config for n in ex.flows[0].nodes}["s~cat"]["nodes"] == ["s~fn"]


# --------------------------------------------------------------- the node type


def test_instance_type_describes_the_subflow() -> None:
    sf = doubler(
        description="Doubles the payload.\n\nMore text.",
        icon="calculator",
        params=[SubflowParam("factor", "Factor", "num", 3), SubflowParam("on", "", "bool", "true"), SubflowParam("unit", "Unit")],
    )
    d = instance_class(sf).describe()
    assert d["type"] == "subflow:dbl" and d["label"] == "Double" and d["category"] == "subflows"
    assert (d["inputs"], d["outputs"], d["icon"]) == (1, 1, "calculator")
    assert d["description"] == "Doubles the payload." and "More text." in d["help"]
    props = d["config"]["properties"]
    assert props["factor"] == {"default": 3.0, "title": "Factor", "type": "number"}
    assert props["on"]["default"] is True and props["on"]["type"] == "boolean"
    assert props["unit"]["title"] == "unit" or props["unit"]["title"] == "Unit"


def test_sync_types_adds_replaces_and_removes_subflow_types() -> None:
    reg = default_registry()
    assert sync_types(reg, [doubler()]) is True
    assert reg.source("subflow:dbl") == "subflow"
    assert sync_types(reg, [doubler()]) is False  # same description: no catalog reload
    assert sync_types(reg, [doubler(icon="star")]) is True
    assert sync_types(reg, []) is True and "subflow:dbl" not in reg
    assert "function" in reg  # other types untouched


# --------------------------------------------------------------- at runtime


async def test_messages_flow_through_an_instance() -> None:
    rt = await run(
        tab(nd("inj", "inject", wires=[["s"]], payload="21", payloadType="num"), nd("s", "subflow:dbl", wires=[["dbg"]]), nd("dbg", "debug")),
        [doubler()],
    )
    assert debugged(rt) == [42]
    await rt.stop()


async def test_wire_events_use_the_editor_edges() -> None:
    sfs = [doubler()]
    rt = Runtime(registry(*sfs))
    q = rt.bus.subscribe()
    await rt.deploy(tab(nd("inj", "inject", wires=[["s"]], payload="1", payloadType="num"), nd("s", "subflow:dbl", wires=[["dbg"]]), nd("dbg", "debug")), sfs)
    rt.inject("inj")
    await asyncio.sleep(0.05)
    edges = []
    while not q.empty():
        e = q.get_nowait()
        if e["t"] == "wire":
            edges.append(e["edge"])
    assert edges == ["inj:0->s", "s:0->dbg"]
    await rt.stop()


async def test_parameters_reach_inner_configs_and_function_env() -> None:
    sf = SubflowDef(
        "greet",
        "Greet",
        params=[SubflowParam("who", "Who", "str", "world"), SubflowParam("times", "Times", "num", 1), SubflowParam("loud", "Loud", "bool", False)],
        nodes=[
            nd("i", IN, "greet", [["tpl"]]),
            nd("tpl", "change", "greet", [["fn"]], action="set", to="hello ${who}"),
            nd("fn", "function", "greet", [["o"]], code="def on_message(msg, send):\n    msg['env'] = dict(env)\n    return msg\n"),
            nd("o", OUT, "greet"),
        ],
    )
    flows = tab(
        nd("inj", "inject", wires=[["a", "b"]]),
        nd("a", "subflow:greet", wires=[["dbg"]], who="Ada", times=3, loud=True),
        nd("b", "subflow:greet", wires=[["dbg2"]]),
        nd("dbg", "debug", output="msg"),
        nd("dbg2", "debug", output="msg"),
    )
    rt = await run(flows, [sf])
    a = [e["value"] for e in rt.debug_log if e["nodeId"] == "dbg"][0]
    b = [e["value"] for e in rt.debug_log if e["nodeId"] == "dbg2"][0]
    assert a["payload"] == "hello Ada" and a["env"] == {"who": "Ada", "times": "3", "loud": "true"}
    assert b["payload"] == "hello world" and b["env"] == {"who": "world", "times": "1", "loud": "false"}
    await rt.stop()


async def test_parameters_win_over_environment_and_may_reference_it(monkeypatch) -> None:
    monkeypatch.setenv("who", "from-env")
    monkeypatch.setenv("HOST", "box")
    sf = SubflowDef(
        "e",
        "E",
        params=[SubflowParam("who"), SubflowParam("where")],
        nodes=[
            nd("i", IN, "e", [["fn"]]),
            nd("fn", "function", "e", [["o"]], code="def on_message(msg, send):\n    msg['payload'] = dict(env)\n    return msg\n"),
            nd("o", OUT, "e"),
        ],
    )
    rt = await run(tab(nd("inj", "inject", wires=[["s"]]), nd("s", "subflow:e", wires=[["dbg"]], who="param", where="${HOST}-1"), nd("dbg", "debug")), [sf])
    assert debugged(rt) == [{"who": "param", "where": "box-1"}]
    await rt.stop()


async def test_each_instance_has_its_own_flow_context() -> None:
    counter = "def on_message(msg, send):\n    n = flow.get('n', 0) + 1\n    flow.set('n', n)\n    msg['payload'] = n\n    return msg\n"
    sf = SubflowDef("cnt", "Count", nodes=[nd("i", IN, "cnt", [["fn"]]), nd("fn", "function", "cnt", [["o"]], code=counter), nd("o", OUT, "cnt")])
    flows = tab(
        nd("inj", "inject", wires=[["a"]]),
        nd("inj2", "inject", wires=[["b"]]),
        nd("a", "subflow:cnt", wires=[["dbg"]]),
        nd("b", "subflow:cnt", wires=[["dbg"]]),
        nd("dbg", "debug"),
    )
    rt = await run(flows, [sf], inject=("inj", "inj", "inj2"))
    assert sorted(debugged(rt)) == [1, 1, 2]
    assert rt.flow_context("f1").keys() == []
    await rt.stop()


BOOM = "def on_message(msg, send):\n    raise ValueError('boom')\n"


def boom_subflow(with_catch: bool) -> SubflowDef:
    nodes = [nd("i", IN, "bm", [["fn"]]), nd("fn", "function", "bm", code=BOOM)]
    if with_catch:
        nodes += [nd("cat", "catch", "bm", [["o"]]), nd("o", OUT, "bm")]
    return SubflowDef("bm", "Boom", nodes=nodes)


async def test_a_catch_inside_the_subflow_handles_its_errors() -> None:
    flows = tab(nd("inj", "inject", wires=[["s"]]), nd("s", "subflow:bm", wires=[["dbg"]]), nd("outer", "catch", wires=[["dbg2"]]), nd("dbg", "debug", output="msg"), nd("dbg2", "debug"))
    rt = await run(flows, [boom_subflow(True)])
    assert [e["value"]["error"]["message"] for e in rt.debug_log if e["nodeId"] == "dbg"] == ["ValueError: boom"]
    assert debugged(rt, "dbg2") == []  # handled inside: the parent's catch does not see it
    await rt.stop()


async def test_uncaught_errors_bubble_to_the_parent_flow() -> None:
    flows = tab(nd("inj", "inject", wires=[["s"]]), nd("s", "subflow:bm"), nd("outer", "catch", wires=[["dbg"]]), nd("dbg", "debug", output="msg"))
    rt = await run(flows, [boom_subflow(False)])
    got = [e["value"]["error"] for e in rt.debug_log if e["nodeId"] == "dbg"]
    assert len(got) == 1 and got[0]["message"] == "ValueError: boom"
    assert got[0]["source"]["id"] == "s~fn"
    await rt.stop()


async def test_a_parent_catch_on_selected_nodes_matches_the_instance() -> None:
    flows = tab(
        nd("inj", "inject", wires=[["s"]]),
        nd("s", "subflow:bm"),
        nd("yes", "catch", wires=[["dbg"]], scope="selected nodes", nodes=["s"]),
        nd("no", "catch", wires=[["dbg2"]], scope="selected nodes", nodes=["inj"]),
        nd("dbg", "debug"),
        nd("dbg2", "debug"),
    )
    rt = await run(flows, [boom_subflow(False)])
    assert len(debugged(rt)) == 1 and debugged(rt, "dbg2") == []
    await rt.stop()


async def test_debug_entries_of_inner_nodes_belong_to_the_tab() -> None:
    sf = SubflowDef("d", "D", nodes=[nd("i", IN, "d", [["dbg"]]), nd("dbg", "debug", "d")])
    rt = await run(tab(nd("inj", "inject", wires=[["s"]]), nd("s", "subflow:d")), [sf])
    entry = [e for e in rt.debug_log if e["kind"] == "debug"][0]
    assert entry["nodeId"] == "s~dbg" and entry["tabId"] == "f1"
    await rt.stop()


async def test_status_nodes_inside_an_instance_only_see_that_instance() -> None:
    st = "def on_message(msg, send):\n    node.status('green', 'hi')\n"
    sf = SubflowDef("st", "St", nodes=[nd("i", IN, "st", [["fn"]]), nd("fn", "function", "st", code=st), nd("sn", "status", "st", [["o"]]), nd("o", OUT, "st")])
    flows = tab(nd("inj", "inject", wires=[["a"]]), nd("a", "subflow:st", wires=[["dbg"]]), nd("b", "subflow:st", wires=[["dbg2"]]), nd("dbg", "debug"), nd("dbg2", "debug"))
    rt = await run(flows, [sf])
    assert debugged(rt) == ["hi"] and debugged(rt, "dbg2") == []
    await rt.stop()


async def test_deploy_restarts_only_what_changed() -> None:
    p = [SubflowParam("p")]
    rt = Runtime(registry(doubler(params=p)))
    await rt.deploy(tab(nd("a", "subflow:dbl", p="1"), nd("b", "subflow:dbl")), [doubler(params=p)])
    a, b = rt.nodes["a~fn"], rt.nodes["b~fn"]

    res = await rt.deploy(tab(nd("a", "subflow:dbl", p="1"), nd("b", "subflow:dbl", x=1)), [doubler(params=p)])
    assert (res.started, res.stopped) == (0, 0)

    # a parameter value change restarts that instance only
    res = await rt.deploy(tab(nd("a", "subflow:dbl", p="2"), nd("b", "subflow:dbl")), [doubler(params=p)])
    assert rt.nodes["a~fn"] is not a and rt.nodes["b~fn"] is b

    # a change inside the subflow restarts it in every instance
    changed = doubler(params=p)
    changed.nodes[1].config = {"code": FN_DOUBLE + "# v2\n"}
    res = await rt.deploy(tab(nd("a", "subflow:dbl", p="2"), nd("b", "subflow:dbl")), [changed])
    assert res.stopped == 2 and rt.nodes["b~fn"] is not b
    await rt.stop()


async def test_a_self_containing_subflow_is_reported_on_the_instance() -> None:
    sf = SubflowDef("loop", "Loop", nodes=[nd("inner", "subflow:loop", "loop")])
    rt = Runtime(registry(sf))
    res = await rt.deploy(tab(nd("s", "subflow:loop")), [sf])
    assert "s~inner" in res.errors and rt.statuses["s~inner"]["color"] == "red"
    await rt.stop()


# --------------------------------------------------------------- persistence


def test_project_round_trip(tmp_path) -> None:
    sf = doubler(description="# Double\n\nTwice.", icon="x", params=[SubflowParam("k", "K", "num", 2)])
    reg = registry(sf)
    proj = Project(tmp_path, reg)
    flows = tab(nd("s", "subflow:dbl", k=5))
    proj.save_flows(flows, [sf])
    assert (tmp_path / "subflows" / "dbl.yaml").exists()
    assert (tmp_path / "subflows" / "dbl" / "fn.py").read_text() == FN_DOUBLE
    [back] = proj.load_subflows()
    assert (back.id, back.label, back.description, back.icon) == ("dbl", "Double", "# Double\n\nTwice.", "x")
    assert back.params == sf.params
    assert {n.id: (n.type, n.config, n.wires) for n in back.nodes} == {n.id: (n.type, n.config, n.wires) for n in sf.nodes}
    assert proj.load_flows()[0].nodes[0].config == {"k": 5}

    proj.save_flows(flows, [])  # deleted subflow: its files go too
    assert not any((tmp_path / "subflows").glob("**/*.*"))


# --------------------------------------------------------------- API


def api_payload() -> dict:
    return {
        "tabs": [
            {
                "id": "f1",
                "label": "Flow",
                "nodes": [
                    {"id": "inj", "type": "inject", "config": {"payload": "4", "payloadType": "num"}},
                    {"id": "s", "type": "subflow:dbl", "config": {"k": 7}},
                    {"id": "dbg", "type": "debug", "config": {}},
                ],
                "edges": [{"source": "inj", "target": "s"}, {"source": "s", "target": "dbg"}],
            }
        ],
        "subflows": [
            {
                "id": "dbl",
                "label": "Double",
                "description": "Doubles.",
                "params": [{"name": "k", "label": "K", "type": "num", "default": 1}],
                "nodes": [
                    {"id": "si", "type": IN},
                    {"id": "sfn", "type": "function", "config": {"code": FN_DOUBLE}},
                    {"id": "so", "type": OUT, "config": {"port": 1}},
                ],
                "edges": [{"source": "si", "target": "sfn"}, {"source": "sfn", "target": "so"}],
            }
        ],
    }


def test_api_deploys_saves_and_returns_subflows(tmp_path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as c:
        r = c.put("/api/flows", json=api_payload())
        assert r.status_code == 200 and r.json()["errors"] == {}
        types = {t["type"]: t for t in c.get("/api/node-types").json()}
        assert types["subflow:dbl"]["source"] == "subflow" and types["subflow:dbl"]["outputs"] == 1
        back = c.get("/api/flows").json()
        assert back["subflows"][0]["params"][0]["name"] == "k"
        assert {e["source"] for e in back["subflows"][0]["edges"]} == {"si", "sfn"}
        rt = app.state.runtime
        assert "s~sfn" in rt.nodes
        assert c.post("/api/nodes/inj/inject").status_code == 200
    assert (tmp_path / "subflows" / "dbl.yaml").exists()
    # and it comes back after a restart
    with TestClient(create_app(tmp_path)) as c:
        assert "subflow:dbl" in {t["type"] for t in c.get("/api/node-types").json()}
        assert c.get("/api/flows").json()["subflows"][0]["id"] == "dbl"


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda p: p["subflows"][0]["nodes"].append({"id": "me", "type": "subflow:dbl"}), "cannot contain itself"),
        (lambda p: p["subflows"][0]["nodes"].append({"id": "inj", "type": "debug"}), "used twice"),
        (lambda p: p["subflows"][0].update(id="f1"), "same id"),
        (lambda p: p["subflows"][0]["params"].append({"name": "k"}), "same name"),
        (lambda p: p["subflows"][0]["params"].append({"name": "bad name"}), "invalid parameter"),
        (lambda p: p["subflows"][0]["params"].append({"name": "name"}), "invalid parameter"),
        (lambda p: p["subflows"][0]["params"].append({"name": "x", "type": "dict"}), "type"),
        (lambda p: p["subflows"][0].update(id="../x"), "pattern"),
    ],
)
def test_api_rejects_invalid_subflows(tmp_path, mutate, fragment) -> None:
    payload = api_payload()
    mutate(payload)
    with TestClient(create_app(tmp_path)) as c:
        r = c.put("/api/flows", json=payload)
        assert r.status_code == 422
        assert fragment in str(r.json()["detail"])
