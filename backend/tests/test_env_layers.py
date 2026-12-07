"""Env nodes at deploy: which variables each concrete node sees, at which scope, and conflicts."""

from __future__ import annotations

import pytest

from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.subflows import IN, OUT, SubflowDef, SubflowParam, expand, sync_types


def nd(id, type="debug", graph="f1", wires=None, env_from=None, uses=None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=graph, config=config, wires=wires or [], env_from=env_from or [],
                   uses=uses or {})


def env(id, scope="page", graph="f1", pages=None, **values) -> NodeDef:
    rows = [{"name": k, "value": v} for k, v in values.items()]
    return nd(id, "env", graph, vars=rows, scope=scope, pages=pages or [])


def flow(id, *nodes, owner="") -> FlowDef:
    return FlowDef(id=id, label=id, nodes=list(nodes), owner=owner)


def reg(*subflows):
    r = default_registry()
    sync_types(r, list(subflows))
    return r


def expanded(flows, subflows=()):
    ex = expand(list(flows), list(subflows), reg(*subflows))
    return {n.id: n for f in ex.flows for n in f.nodes}, ex.errors


def env_of(flows, node, subflows=()):
    nodes, errors = expanded(flows, subflows)
    assert node not in errors, errors[node]
    return nodes[node].env or {}


def test_page_scope() -> None:
    flows = [flow("f1", env("e", X="1"), nd("a")), flow("f2", nd("b", graph="f2"))]
    assert env_of(flows, "a") == {"X": "1"}
    assert env_of(flows, "b") == {}


def test_pages_all_tabs() -> None:
    flows = [flow("f1", env("e", scope="pages", X="1")), flow("f2", nd("b", graph="f2"))]
    assert env_of(flows, "b") == {"X": "1"}


def test_pages_listed_beats_all_tabs() -> None:
    flows = [
        flow("f1", env("all", scope="pages", X="all"), env("some", scope="pages", pages=["f2"], X="listed")),
        flow("f2", nd("b", graph="f2")),
        flow("f3", nd("c", graph="f3")),
    ]
    assert env_of(flows, "b") == {"X": "listed"}
    assert env_of(flows, "c") == {"X": "all"}


def test_page_beats_pages() -> None:
    flows = [flow("f1", env("p", scope="pages", X="pages", Y="y"), env("e", X="page"), nd("a"))]
    assert env_of(flows, "a") == {"X": "page", "Y": "y"}


def test_flow_scope_reaches_the_group_only() -> None:
    flows = [flow(
        "f1",
        env("e", scope="flow", X="1"),
        nd("a", wires=[["b"]], env_from=["e"]), nd("b", wires=[["c"]]), nd("c"),
        nd("lonely"),
    )]
    assert [env_of(flows, n) for n in ("a", "b", "c")] == [{"X": "1"}] * 3
    assert env_of(flows, "lonely") == {}


def test_flow_group_is_followed_backwards() -> None:
    flows = [flow("f1", env("e", scope="flow", X="1"), nd("a", wires=[["b"]]), nd("b", env_from=["e"]))]
    assert env_of(flows, "a") == {"X": "1"}


def test_flow_group_stops_at_link_nodes() -> None:
    flows = [flow(
        "f1",
        env("e", scope="flow", X="1"),
        nd("a", wires=[["lo"]], env_from=["e"]), nd("lo", "link-out"),
        nd("li", "link-in", wires=[["z"]]), nd("z"),
    )]
    assert env_of(flows, "a") == {"X": "1"}
    assert env_of(flows, "z") == {}


def test_wired_scope() -> None:
    flows = [flow("f1", env("e", scope="wired", X="1"), nd("a", wires=[["b"]], env_from=["e"]), nd("b"))]
    assert env_of(flows, "a") == {"X": "1"}
    assert env_of(flows, "b") == {}


def test_wired_beats_flow() -> None:
    flows = [flow(
        "f1",
        env("g", scope="flow", X="flow"), env("w", scope="wired", X="wired"),
        nd("a", wires=[["b"]], env_from=["g", "w"]), nd("b"),
    )]
    assert env_of(flows, "a") == {"X": "wired"}
    assert env_of(flows, "b") == {"X": "flow"}


def test_conflict_in_one_layer_is_an_error() -> None:
    flows = [flow("f1", env("e1", X="1"), env("e2", X="2"), nd("a"))]
    nodes, errors = expanded(flows)
    assert "a" not in nodes
    assert errors["a"] == "variable X is set by two Env nodes (e1, e2)"


def test_conflict_cleared_by_narrower_layer() -> None:
    flows = [flow("f1", env("e1", X="1"), env("e2", X="2"), env("w", scope="wired", X="w"),
                  nd("a", env_from=["w"]))]
    assert env_of(flows, "a") == {"X": "w"}


def test_value_refers_to_wider_layer_only() -> None:
    flows = [flow("f1", env("p", scope="pages", A="1"), env("e", A="${A}x", B="${B}"), nd("a"))]
    assert env_of(flows, "a") == {"A": "1x", "B": ""}


def double(id="sf", inner=(), params=()) -> SubflowDef:
    return SubflowDef(
        id=id, label=id, params=list(params),
        nodes=[nd("i", IN, id, [["fn"]]), nd("fn", "debug", id, [["o"]]), nd("o", OUT, id), *inner],
    )


def test_parameters_beat_inner_env() -> None:
    sf = double(inner=[env("ie", graph="sf", P="inner", Q="q")], params=[SubflowParam(name="P", default="d")])
    flows = [flow("f1", nd("inst", "subflow:sf", P="param"))]
    assert env_of(flows, "inst~fn", [sf]) == {"P": "param", "Q": "q"}


def test_env_linked_to_instance_reaches_inner_nodes() -> None:
    sf = double(params=[SubflowParam(name="P", default="d")])
    flows = [flow("f1", env("w", scope="wired", X="1", P="env"), nd("inst", "subflow:sf", env_from=["w"]))]
    assert env_of(flows, "inst~fn", [sf]) == {"X": "1", "P": "d"}


def test_page_inside_subflow_means_its_nodes() -> None:
    sf = double(inner=[env("ie", graph="sf", I="1")])
    flows = [flow("f1", nd("inst", "subflow:sf"), nd("a"))]
    assert env_of(flows, "inst~fn", [sf]) == {"I": "1"}
    assert env_of(flows, "a", [sf]) == {}


def test_pages_inside_subflow_is_ignored() -> None:
    sf = double(inner=[env("ie", scope="pages", graph="sf", I="1")])
    flows = [flow("f1", nd("inst", "subflow:sf")), flow("f2", nd("b", graph="f2"))]
    assert env_of(flows, "b", [sf]) == {}
    assert env_of(flows, "inst~fn", [sf]) == {}


def test_server_gets_wired_and_own_tab_layers_not_group() -> None:
    flows = [flow(
        "f1",
        env("p", X="page"), env("g", scope="flow", G="group"), env("w", scope="wired", W="wired"),
        nd("broker", "mqtt-broker", address="${HOST}", env_from=["w"]),
        nd("mi", "mqtt-in", uses={"broker": "broker"}, topic="t", env_from=["g"]),
    )]
    assert env_of(flows, "broker") == {"X": "page", "W": "wired"}
    assert env_of(flows, "mi") == {"X": "page", "G": "group"}


def test_ai_tab_pages_do_not_reach_user_tabs() -> None:
    flows = [flow("ai1", env("e", "pages", "ai1", X="1"), owner="ai"), flow("f2", nd("b", graph="f2")),
             flow("ai2", nd("c", graph="ai2"), owner="ai")]
    assert env_of(flows, "b") == {}
    assert env_of(flows, "c") == {"X": "1"}


def test_ai_tab_pages_list_naming_a_user_tab_is_filtered() -> None:
    flows = [flow("ai1", env("e", "pages", "ai1", pages=["f2"], X="1"), owner="ai"), flow("f2", nd("b", graph="f2"))]
    assert env_of(flows, "b") == {}


def test_user_tab_pages_reach_ai_tabs() -> None:
    flows = [flow("f1", env("e", scope="pages", X="1")), flow("ai1", nd("c", graph="ai1"), owner="ai")]
    assert env_of(flows, "c") == {"X": "1"}


def test_shortcut_to_env_of_another_tab() -> None:
    flows = [
        flow("f1", env("e", scope="flow", X="1")),
        flow("f2", nd("ref", "server-ref", "f2", server="e"), nd("a", graph="f2", wires=[["b"]], env_from=["ref"]),
             nd("b", graph="f2"), nd("c", graph="f2")),
    ]
    assert env_of(flows, "a") == {"X": "1"}
    assert env_of(flows, "b") == {"X": "1"}
    assert env_of(flows, "c") == {}


def test_env_from_unknown_id_is_ignored() -> None:
    flows = [flow("f1", nd("other"), nd("a", env_from=["gone", "other"]))]
    assert env_of(flows, "a") == {}


def test_page_scope_ignores_env_from() -> None:
    flows = [flow("f1", env("e", X="1"), nd("a", env_from=["e"]))]
    assert env_of(flows, "a") == {"X": "1"}  # once, from the page layer: no conflict with itself


def test_concrete_nodes_carry_no_env_from() -> None:
    flows = [flow("f1", env("w", scope="wired", X="1"), nd("a", env_from=["w"]))]
    nodes, _ = expanded(flows)
    assert nodes["a"].env_from == []


@pytest.mark.asyncio
async def test_redeploy_restarts_only_nodes_whose_env_changed() -> None:
    def flows(value):
        return [flow("f1", env("w", scope="wired", X=value), nd("a", env_from=["w"]), nd("b"))]

    rt = Runtime(reg())
    await rt.deploy(flows("1"), [])
    first = {n: rt.nodes[n] for n in ("a", "b")}
    await rt.deploy(flows("2"), [])
    assert rt.nodes["a"] is not first["a"]
    assert rt.nodes["b"] is first["b"]
    await rt.stop()


def test_pages_inside_subflow_is_an_error_on_the_env_node() -> None:
    sf = double(inner=[env("ie", scope="pages", graph="sf", I="1")])
    _, errors = expanded([flow("f1", nd("inst", "subflow:sf"))], [sf])
    assert errors["inst~ie"] == '"Pages" cannot be used inside a subflow: use "This page"'


def test_shortcut_to_an_ai_env_does_not_reach_a_user_tab() -> None:
    flows = [
        flow("ai1", env("aenv", "wired", "ai1", X="from-ai"), owner="ai"),
        flow("f1", nd("ref", "server-ref", server="aenv"), nd("fn", env_from=["ref"])),
    ]
    assert env_of(flows, "fn") == {}


def test_env_from_naming_a_node_of_another_tab_is_ignored() -> None:
    flows = [
        flow("ai1", env("vars", "wired", "ai1", X="from-ai"), owner="ai"),
        flow("f1", nd("fn", env_from=["vars"])),
        flow("f2", env("other", "wired", "f2", Y="1")),
        flow("f3", nd("g", graph="f3", env_from=["other"])),
    ]
    assert env_of(flows, "fn") == {}
    assert env_of(flows, "g") == {}  # another tab's Env is reached through a shortcut only


def test_users_secret_variables_do_not_reach_ai_tabs() -> None:
    user_env = nd("e", "env", vars=[{"name": "KEY", "value": "sk", "secret": True}, {"name": "HOST", "value": "h"}],
                  scope="pages", pages=[])
    flows = [
        flow("f1", user_env, nd("u")),
        flow("ai1", nd("c", graph="ai1"), nd("ref", "server-ref", "ai1", server="w"), owner="ai"),
    ]
    assert env_of(flows, "u") == {"KEY": "sk", "HOST": "h"}
    assert env_of(flows, "c") == {"HOST": "h"}


def test_users_secret_variables_do_not_reach_ai_tabs_through_a_shortcut() -> None:
    w = nd("w", "env", vars=[{"name": "KEY", "value": "sk", "secret": True}, {"name": "HOST", "value": "h"}],
           scope="wired")
    flows = [
        flow("f1", w),
        flow("ai1", nd("ref", "server-ref", "ai1", server="w"), nd("c", graph="ai1", env_from=["ref"]), owner="ai"),
    ]
    assert env_of(flows, "c") == {"HOST": "h"}
