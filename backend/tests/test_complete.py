"""The Complete node, and the completion hook every node goes through when it has finished with a message."""

import asyncio

from wirefly.nodes.logic import Delay
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()

BOOM = 'def on_message(msg, send):\n    raise ValueError("boom")\n'


def nd(id: str, type: str, wires: list[list[str]] | None = None, flow: str = "f1", **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow, config=config, wires=wires or [])


def tabs(*nodes: NodeDef) -> list[FlowDef]:
    ids = sorted({n.flow_id for n in nodes})
    return [FlowDef(id=f, label=f, nodes=[n for n in nodes if n.flow_id == f]) for f in ids]


def debugged(rt: Runtime, node_id: str = "dbg") -> list:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug" and e["nodeId"] == node_id]


async def settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


async def test_complete_after_on_message_returns() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["chg"]]),
            nd("chg", "change", [[]], action="set", property="msg.payload", to="2"),
            nd("done", "complete", [["dbg"]], nodes=["chg"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [m["payload"] for m in debugged(rt)] == [2]
    await rt.stop()


async def test_complete_not_on_error() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=BOOM),
            nd("done", "complete", [["dbg"]], nodes=["fn"]),
            nd("dbg", "debug"),
            nd("catch", "catch", [["caught"]]),
            nd("caught", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert debugged(rt) == []
    assert len(debugged(rt, "caught")) == 1
    await rt.stop()


async def test_complete_waits_for_delay() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["wait"]]),
            nd("wait", "delay", [[]], seconds=0.1),
            nd("done", "complete", [["dbg"]], nodes=["wait"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle(0.03)
    assert debugged(rt) == []
    await settle(0.15)
    assert len(debugged(rt)) == 1
    await rt.stop()


async def test_complete_waits_for_delay_in_rate_limit_mode() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["wait"]]),
            nd("wait", "delay", [[]], mode="rate limit", seconds=0.05),
            nd("done", "complete", [["dbg"]], nodes=["wait"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    rt.inject("inj")
    await settle(0.02)
    assert len(debugged(rt)) == 1  # the first one goes out at once
    await settle(0.1)
    assert len(debugged(rt)) == 2
    await rt.stop()


async def test_complete_only_watched_nodes() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["a", "b"]]),
            nd("a", "change", [[]], to="1"),
            nd("b", "change", [[]], to="2"),
            nd("done", "complete", [["dbg"]], nodes=["b"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [m["payload"] for m in debugged(rt)] == [2]
    await rt.stop()


async def test_complete_ignores_itself_and_other_flows() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        tabs(
            nd("inj", "inject", [["chg"]], flow="B"),
            nd("chg", "change", [["done"]], flow="B", to="1"),
            nd("done", "complete", [["dbg"]], flow="A", nodes=["chg", "done"]),
            nd("dbg", "debug", flow="A"),
        )
    )
    rt.inject("inj")
    await settle()
    assert debugged(rt) == []
    await rt.stop()


async def test_complete_has_no_input_port() -> None:
    assert REG.get("complete").describe()["inputs"] == 0


async def test_harness_records_completions() -> None:
    h = NodeHarness(Delay, {"seconds": 0})
    await h.start()
    await h.input({"payload": 1})
    await h.wait(0.02)
    assert h.rt.completions == [("n1", {"payload": 1})]
    await h.stop()
