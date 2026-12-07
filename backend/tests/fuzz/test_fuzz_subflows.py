"""Property-based tests of subflow expansion: random nested graphs, cycles, port loops."""

import os

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from wirefly.runtime import FlowDef, NodeDef
from wirefly.subflows import IN, OUT, PREFIX, SubflowDef, expand, find_cycle

EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "20")) * 5
SUBFLOW_IDS = ["a", "b", "c"]


@st.composite
def graph(draw, graph_id: str, ports: bool) -> list[NodeDef]:
    kinds = ["debug", "function"] + [PREFIX + s for s in SUBFLOW_IDS] + ([IN, OUT] if ports else [])
    n = draw(st.integers(0, 6))
    types = [draw(st.sampled_from(kinds)) for _ in range(n)]
    ids = [f"{graph_id}{i}" for i in range(n)]
    nodes = []
    for nid, t in zip(ids, types):
        outputs = 0 if t in (OUT, "debug") else draw(st.integers(1, 3))
        wires = [draw(st.lists(st.sampled_from(ids), max_size=3, unique=True)) if ids else [] for _ in range(outputs)]
        config = {"port": draw(st.integers(1, 3))} if t == OUT else {}
        nodes.append(NodeDef(id=nid, type=t, flow_id=graph_id, config=config, wires=wires))
    return nodes


@st.composite
def world(draw):
    present = draw(st.lists(st.sampled_from(SUBFLOW_IDS), unique=True))
    subflows = [SubflowDef(id=s, label=s, nodes=draw(graph(s, ports=True))) for s in present]
    flows = [FlowDef(id="f", label="F", nodes=draw(graph("f", ports=False)))]
    return flows, subflows


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(world())
def test_expansion_always_yields_a_consistent_graph(w) -> None:
    flows, subflows = w
    ex = expand(flows, subflows)
    nodes = [n for f in ex.flows for n in f.nodes]
    ids = [n.id for n in nodes]
    known = {s.id for s in subflows}

    assert len(ids) == len(set(ids)), "concrete ids must be unique"
    for n in nodes:
        assert n.type not in (IN, OUT), "ports never reach the runtime"
        if n.type.startswith(PREFIX):
            assert n.type[len(PREFIX) :] not in known, "known subflows are always expanded"
        for out in n.wires:
            assert len(out) == len(set(out))
            assert all(t in ids for t in out), f"{n.id} wired to a node that does not exist"
        if n.flow_id != "f":
            assert n.flow_id in ex.parents, "every inner scope has a parent"
        assert ex.tabs[n.flow_id] == "f"
    for (src, _out, tgt), edge in ex.edges.items():
        assert src in ids and tgt in ids
        assert "~" not in edge.split("->")[0].split(":")[0], "editor edges start at a top-level node"
    if ex.errors:
        assert find_cycle(subflows) is not None, "errors only come from a subflow containing itself"
