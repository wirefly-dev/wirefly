"""Disabled nodes and flows: kept in the project, never started; a message sent to one stops there."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.subflows import IN, OUT, SubflowDef, expand, sync_types

REG = default_registry()
DOUBLE = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"


def nd(id: str, type: str, wires: list[list[str]] | None = None, graph: str = "f1", disabled: bool = False, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=graph, config=config, wires=wires or [], disabled=disabled)


def chain(fn_disabled: bool = False) -> list[NodeDef]:
    """inject → function (×2) → debug"""
    return [
        nd("inj", "inject", [["fn"]], payload="21"),
        nd("fn", "function", [["dbg"]], disabled=fn_disabled, code=DOUBLE),
        nd("dbg", "debug"),
    ]


def debugged(rt: Runtime) -> list:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug"]


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


# ------------------------------------------------------------------ runtime


async def test_a_disabled_node_is_not_started_and_stops_the_messages() -> None:
    rt = Runtime(REG)
    res = await rt.deploy([FlowDef(id="f1", label="F", nodes=chain(fn_disabled=True))])
    assert "fn" not in rt.nodes and {"inj", "dbg"} <= set(rt.nodes)
    assert res.errors == {} and res.started == 2
    rt.inject("inj")
    await settle()
    assert debugged(rt) == []
    await rt.stop()


async def test_enabling_a_node_again_starts_it() -> None:
    rt = Runtime(REG)
    await rt.deploy([FlowDef(id="f1", label="F", nodes=chain(fn_disabled=True))])
    res = await rt.deploy([FlowDef(id="f1", label="F", nodes=chain())])
    assert res.started == 1 and "fn" in rt.nodes
    rt.inject("inj")
    await settle()
    assert debugged(rt) == [42]
    await rt.stop()


async def test_disabling_a_running_node_stops_it() -> None:
    rt = Runtime(REG)
    await rt.deploy([FlowDef(id="f1", label="F", nodes=chain())])
    res = await rt.deploy([FlowDef(id="f1", label="F", nodes=chain(fn_disabled=True))])
    assert res.stopped == 1 and "fn" not in rt.nodes
    await rt.stop()


async def test_a_disabled_flow_starts_none_of_its_nodes() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        [
            FlowDef(id="f1", label="On", nodes=[nd("a", "debug")]),
            FlowDef(id="f2", label="Off", nodes=[nd("b", "debug", graph="f2"), nd("c", "inject", graph="f2")], disabled=True),
        ]
    )
    assert set(rt.nodes) == {"a"}
    await rt.stop()


@pytest.mark.parametrize("off, expected", [(True, []), (False, [1])])
async def test_a_link_to_a_disabled_flow_reaches_nothing(off: bool, expected: list) -> None:
    rt = Runtime(REG)
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="On",
                nodes=[nd("inj", "inject", [["lo"]], payload="1"), nd("lo", "link-out", channel="ch", scope="all")],
            ),
            FlowDef(
                id="f2",
                label="Off",
                nodes=[nd("li", "link-in", [["dbg"]], graph="f2", channel="ch", scope="all"), nd("dbg", "debug", graph="f2")],
                disabled=off,
            ),
        ]
    )
    rt.inject("inj")
    await settle()
    assert debugged(rt) == expected
    await rt.stop()


# ------------------------------------------------------------------ subflows


def doubler() -> SubflowDef:
    return SubflowDef(
        id="dbl",
        label="Double",
        nodes=[nd("i", IN, [["fn"]], graph="dbl"), nd("fn", "function", [["o"]], graph="dbl", code=DOUBLE), nd("o", OUT, graph="dbl")],
    )


def test_a_disabled_instance_has_no_inner_nodes() -> None:
    nodes = [nd("inj", "inject", [["s1"]]), nd("s1", "subflow:dbl", [["dbg"]], disabled=True), nd("dbg", "debug")]
    ex = expand([FlowDef(id="f1", label="F", nodes=nodes)], [doubler()])
    got = {n.id: n for n in ex.flows[0].nodes}
    assert set(got) == {"inj", "dbg"}
    assert got["inj"].wires == [[]]


def test_a_disabled_node_inside_a_subflow_is_left_out_of_every_instance() -> None:
    sf = doubler()
    sf = replace(sf, nodes=[replace(n, disabled=n.id == "fn") for n in sf.nodes])
    nodes = [nd("inj", "inject", [["s1"]]), nd("s1", "subflow:dbl", [["dbg"]]), nd("dbg", "debug")]
    ex = expand([FlowDef(id="f1", label="F", nodes=nodes)], [sf])
    assert {n.id for n in ex.flows[0].nodes} == {"inj", "dbg"}


async def test_a_disabled_instance_passes_nothing_on() -> None:
    reg = default_registry()
    sync_types(reg, [doubler()])
    rt = Runtime(reg)
    nodes = [nd("inj", "inject", [["s1"]], payload="21"), nd("s1", "subflow:dbl", [["dbg"]], disabled=True), nd("dbg", "debug")]
    await rt.deploy([FlowDef(id="f1", label="F", nodes=nodes)], [doubler()])
    rt.inject("inj")
    await settle()
    assert debugged(rt) == []
    await rt.stop()


# ------------------------------------------------------------------ project files and API


def test_the_project_keeps_disabled_nodes_and_flows(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    proj.save_flows(
        [
            FlowDef(id="f1", label="On", nodes=chain(fn_disabled=True)),
            FlowDef(id="f2", label="Off", nodes=[nd("x", "debug", graph="f2")], disabled=True),
        ]
    )
    text = (tmp_path / "flows" / "f1.yaml").read_text()
    assert text.count("disabled: true") == 1  # only the disabled node says so
    on, off = Project(tmp_path, REG).load_flows()
    assert not on.disabled and off.disabled
    assert {n.id: n.disabled for n in on.nodes} == {"inj": False, "fn": True, "dbg": False}


def test_the_api_carries_the_flags_and_the_deploy_honours_them(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    tabs = [
        {
            "id": "f1",
            "label": "On",
            "nodes": [
                {"id": "inj", "type": "inject", "config": {"payload": "1"}},
                {"id": "dbg", "type": "debug", "disabled": True},
            ],
            "edges": [{"source": "inj", "target": "dbg"}],
        },
        {"id": "f2", "label": "Off", "disabled": True, "nodes": [{"id": "x", "type": "debug"}], "edges": []},
    ]
    with TestClient(app) as c:
        r = c.put("/api/flows", json={"tabs": tabs})
        assert r.status_code == 200, r.text
        assert set(app.state.runtime.nodes) == {"inj"}
        got = c.get("/api/flows").json()
    on, off = got["tabs"]
    assert {n["id"]: n["disabled"] for n in on["nodes"]} == {"inj": False, "dbg": True}
    assert [(e["source"], e["target"]) for e in on["edges"]] == [("inj", "dbg")]  # the wire is kept
    assert off["disabled"] is True and not on["disabled"]
