"""Link in, Link out and Link call: channels across tabs, subflow scopes, the return path and timeouts."""

import asyncio

from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.subflows import IN, SubflowDef, sync_types

LOOP = "def on_message(msg, send):\n    msg['n'] = msg.get('n', 0) + 1\n    send(msg, 0 if msg['n'] < 200 else 1)\n"
SET_TARGET_42 = "def on_message(msg, send):\n    msg['target'] = 42\n    return msg\n"


def nd(id: str, type: str, wires: list[list[str]] | None = None, flow: str = "f1", **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow, config=config, wires=wires or [])


def tabs(*nodes: NodeDef) -> list[FlowDef]:
    ids = sorted({n.flow_id for n in nodes})
    return [FlowDef(id=f, label=f, nodes=[n for n in nodes if n.flow_id == f]) for f in ids]


def debugged(rt: Runtime, node_id: str = "dbg") -> list:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug" and e["nodeId"] == node_id]


def errors(rt: Runtime) -> list[str]:
    return [e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "error"]


async def settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


async def start(flows: list[FlowDef], subflows: list[SubflowDef] | None = None) -> Runtime:
    reg = default_registry()
    sync_types(reg, list(subflows or []))
    rt = Runtime(reg)
    res = await rt.deploy(flows, list(subflows or []))
    assert not res.errors, res.errors
    return rt


async def test_link_out_reaches_link_ins_on_two_tabs() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lo"]], flow="A", payload="1", payloadType="num"),
            nd("lo", "link-out", flow="A", channel="alerts"),
            nd("li", "link-in", [["chg"]], flow="B", channel="alerts"),
            nd("chg", "change", [["dbgb"]], flow="B", action="set", property="msg.payload", to="changed"),
            nd("dbgb", "debug", flow="B"),
            nd("li2", "link-in", [["dbgc"]], flow="C", channel="alerts"),
            nd("dbgc", "debug", flow="C"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [m["payload"] for m in debugged(rt, "dbgb")] == ["changed"]
    # the copy given to tab C is not the one tab B changed
    assert [m["payload"] for m in debugged(rt, "dbgc")] == [1]
    await rt.stop()


async def test_link_out_without_link_in() -> None:
    rt = await start(tabs(nd("inj", "inject", [["lo"]], payload="1", payloadType="num"), nd("lo", "link-out", channel="alerts")))
    rt.inject("inj")
    await settle()
    assert rt.statuses["lo"]["color"] == "red"
    assert rt.statuses["lo"]["text"] == 'no link in "alerts"'
    assert errors(rt) == []
    await rt.stop()


async def test_link_out_after_target_removed() -> None:
    tab_a = [nd("inj", "inject", [["lo"]], flow="A", payload="1", payloadType="num"), nd("lo", "link-out", flow="A", channel="alerts")]
    tab_b = [nd("li", "link-in", [["dbg"]], flow="B", channel="alerts"), nd("dbg", "debug", flow="B")]
    rt = await start(tabs(*tab_a, *tab_b))
    rt.inject("inj")
    await settle()
    assert [m["payload"] for m in debugged(rt)] == [1]

    res = await rt.deploy(tabs(*tab_a))  # the tab of the link in is deleted
    assert not res.errors, res.errors
    rt.inject("inj")
    await settle()
    assert rt.statuses["lo"]["color"] == "red"
    assert rt.statuses["lo"]["text"] == 'no link in "alerts"'
    assert errors(rt) == []
    assert len(debugged(rt)) == 1  # nothing more arrived
    await rt.stop()


async def test_channel_is_trimmed() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lo"]], flow="A", payload="1", payloadType="num"),
            nd("lo", "link-out", flow="A", channel=" alerts "),
            nd("li", "link-in", [["dbg"]], flow="B", channel="alerts"),
            nd("dbg", "debug", flow="B"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [m["payload"] for m in debugged(rt)] == [1]
    await rt.stop()


async def test_link_loop_is_queued_not_recursive() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["li"]], payload="0", payloadType="num"),
            nd("li", "link-in", [["fn"]], channel="loop"),
            nd("fn", "function", [["lo"], ["dbg"]], code=LOOP, outputs=2),
            nd("lo", "link-out", channel="loop"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle(0.3)
    got = debugged(rt)
    assert len(got) == 1 and got[0]["n"] == 200  # the function ran 200 times, once per hop
    assert errors(rt) == []
    await rt.stop()


async def test_link_scope_inside_subflow_instance() -> None:
    sf = SubflowDef(
        "sx",
        "Sx",
        nodes=[
            nd("i", IN, [["lo"]], flow="sx"),
            nd("lo", "link-out", flow="sx", channel="x"),
            nd("li", "link-in", [["dbg"]], flow="sx", channel="x"),
            nd("dbg", "debug", flow="sx"),
        ],
    )
    rt = await start(
        tabs(
            nd("inj", "inject", [["s1"]], payload="1", payloadType="num"),
            nd("s1", "subflow:sx"),
            nd("s2", "subflow:sx"),
            nd("tli", "link-in", [["tdbg"]], channel="x"),
            nd("tdbg", "debug"),
        ),
        [sf],
    )
    rt.inject("inj")
    await settle()
    assert len(debugged(rt, "s1~dbg")) == 1
    assert debugged(rt, "s2~dbg") == []
    assert debugged(rt, "tdbg") == []
    await rt.stop()


async def test_link_call_round_trip() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc"),
            nd("dbga", "debug", flow="A"),
            nd("li", "link-in", [["chg"]], flow="B", channel="svc"),
            nd("chg", "change", [["lr"]], flow="B", action="set", property="msg.answer", to="yes"),
            nd("lr", "link-out", flow="B", mode="return"),
        )
    )
    rt.inject("inj")
    await settle()
    got = debugged(rt, "dbga")
    assert len(got) == 1
    assert got[0]["answer"] == "yes"
    assert "_linkSource" not in got[0]
    await rt.stop()


async def test_link_call_nested() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lca"]], flow="A", payload="1", payloadType="num"),
            nd("lca", "link-call", [["dbga"]], flow="A", channel="a"),
            nd("dbga", "debug", flow="A"),
            nd("lia", "link-in", [["lcb"]], flow="B", channel="a"),
            nd("lcb", "link-call", [["lra"]], flow="B", channel="b"),
            nd("lra", "link-out", flow="B", mode="return"),
            nd("lib", "link-in", [["chg"]], flow="C", channel="b"),
            nd("chg", "change", [["lrb"]], flow="C", action="set", property="msg.answer", to="deep"),
            nd("lrb", "link-out", flow="C", mode="return"),
        )
    )
    rt.inject("inj")
    await settle(0.1)
    got = debugged(rt, "dbga")
    assert len(got) == 1
    assert got[0]["answer"] == "deep"
    assert "_linkSource" not in got[0]
    await rt.stop()


async def test_link_call_timeout() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc", timeout=0.05),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
            nd("li", "link-in", [["dbgb"]], flow="B", channel="svc"),
            nd("dbgb", "debug", flow="B"),
        )
    )
    rt.inject("inj")
    await settle(0.15)
    assert debugged(rt, "dbga") == []  # no answer, so no output
    assert len(debugged(rt, "dbgb")) == 1  # the called side did get the request
    got = errors(rt)
    assert len(got) == 1 and "no answer" in got[0]
    assert len(debugged(rt, "dbgc")) == 1
    await rt.stop()


async def test_link_call_late_and_double_return_dropped() -> None:
    # two answers for one call: the first one goes out, the second is dropped
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc"),
            nd("dbga", "debug", flow="A"),
            nd("li", "link-in", [["r1", "r2"]], flow="B", channel="svc"),
            nd("r1", "link-out", flow="B", mode="return"),
            nd("r2", "link-out", flow="B", mode="return"),
        )
    )
    rt.inject("inj")
    await settle()
    assert len(debugged(rt, "dbga")) == 1
    assert errors(rt) == []
    await rt.stop()

    # an answer that comes after the timeout: the call has failed already, nothing more goes out
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc", timeout=0.05),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
            nd("li", "link-in", [["dl"]], flow="B", channel="svc"),
            nd("dl", "delay", [["lr"]], flow="B", seconds=0.15),
            nd("lr", "link-out", flow="B", mode="return"),
        )
    )
    rt.inject("inj")
    await settle(0.3)
    assert debugged(rt, "dbga") == []
    got = errors(rt)
    assert len(got) == 1 and "no answer" in got[0]
    await rt.stop()


async def test_link_call_needs_exactly_one_link_in() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc"),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
        )
    )
    rt.inject("inj")
    await settle()
    assert errors(rt) == ['ValueError: no link in "svc"']
    assert debugged(rt, "dbga") == []
    await rt.stop()

    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc"),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
            nd("li1", "link-in", [["d1"]], flow="B", channel="svc"),
            nd("d1", "debug", flow="B"),
            nd("li2", "link-in", [["d2"]], flow="C", channel="svc"),
            nd("d2", "debug", flow="C"),
        )
    )
    rt.inject("inj")
    await settle()
    assert errors(rt) == ['ValueError: 2 link in nodes named "svc": a link call needs exactly one']
    assert debugged(rt, "dbga") == []
    assert debugged(rt, "d1") == [] and debugged(rt, "d2") == []
    await rt.stop()


async def test_link_call_dynamic_target() -> None:
    # the channel comes from msg.target when the node has none
    rt = await start(
        tabs(
            nd("inj", "inject", [["chg"]], flow="A", payload="1", payloadType="num"),
            nd("chg", "change", [["lc"]], flow="A", action="set", property="msg.target", to="svc"),
            nd("lc", "link-call", [["dbga"]], flow="A"),
            nd("dbga", "debug", flow="A"),
            nd("li", "link-in", [["chg2"]], flow="B", channel="svc"),
            nd("chg2", "change", [["lr"]], flow="B", action="set", property="msg.answer", to="yes"),
            nd("lr", "link-out", flow="B", mode="return"),
        )
    )
    rt.inject("inj")
    await settle()
    got = debugged(rt, "dbga")
    assert len(got) == 1 and got[0]["answer"] == "yes"
    await rt.stop()

    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A"),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
        )
    )
    rt.inject("inj")  # no msg.target at all
    await settle()
    got = errors(rt)
    assert len(got) == 1 and got[0].startswith("ValueError") and "target" in got[0]
    await rt.stop()

    rt = await start(
        tabs(
            nd("inj", "inject", [["fn"]], flow="A", payload="1", payloadType="num"),
            nd("fn", "function", [["lc"]], flow="A", code=SET_TARGET_42),
            nd("lc", "link-call", [["dbga"]], flow="A"),
            nd("dbga", "debug", flow="A"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
        )
    )
    rt.inject("inj")  # msg.target is not text
    await settle()
    got = errors(rt)
    assert len(got) == 1 and got[0].startswith("ValueError") and "target" in got[0]
    await rt.stop()


async def test_link_out_return_without_call() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lr"]], flow="A", payload="1", payloadType="num"),
            nd("lr", "link-out", flow="A", mode="return"),
            nd("cat", "catch", [["dbgc"]], flow="A"),
            nd("dbgc", "debug", flow="A"),
        )
    )
    rt.inject("inj")
    await settle()
    got = errors(rt)
    assert len(got) == 1 and got[0].startswith("ValueError")
    await rt.stop()


async def test_link_call_completes_on_answer() -> None:
    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc"),
            nd("dbga", "debug", flow="A"),
            nd("comp", "complete", [["dbgc"]], flow="A", nodes=["lc"]),
            nd("dbgc", "debug", flow="A"),
            nd("li", "link-in", [["chg"]], flow="B", channel="svc"),
            nd("chg", "change", [["lr"]], flow="B", action="set", property="msg.answer", to="yes"),
            nd("lr", "link-out", flow="B", mode="return"),
        )
    )
    rt.inject("inj")
    await settle()
    assert len(debugged(rt, "dbgc")) == 1
    await rt.stop()

    rt = await start(
        tabs(
            nd("inj", "inject", [["lc"]], flow="A", payload="1", payloadType="num"),
            nd("lc", "link-call", [["dbga"]], flow="A", channel="svc", timeout=0.05),
            nd("dbga", "debug", flow="A"),
            nd("comp", "complete", [["dbgc"]], flow="A", nodes=["lc"]),
            nd("dbgc", "debug", flow="A"),
            nd("li", "link-in", [["dbgb"]], flow="B", channel="svc"),
            nd("dbgb", "debug", flow="B"),
        )
    )
    rt.inject("inj")
    await settle(0.2)
    assert debugged(rt, "dbgc") == []  # timed out: not finished
    await rt.stop()


async def test_any_node_with_answer_can_call_a_link_in() -> None:
    """A pack node (an AI agent) calls Link in nodes itself: it lists them, and Link out return answers it."""
    from wirefly.node import Msg, Node, SendFn, new_msgid

    class Asker(Node):
        type = "test-asker"
        inputs = 1
        outputs = 1

        async def on_message(self, msg: Msg, send: SendFn) -> None:
            self.channels = sorted(n.config.channel for n in self._rt.link_ins(self))
            [target] = self._rt.link_targets(self, "tool:double")
            self._rt.link_deliver(self, target, {"_msgid": new_msgid(), "payload": 21, "_linkSource": [{"node": self.id, "id": "c1"}]})

        def answer(self, call_id: str, msg: Msg) -> None:
            self.create_task(self.send({**msg, "call": call_id}))

    reg = default_registry()
    reg.register(Asker)
    rt = Runtime(reg)
    res = await rt.deploy(
        tabs(
            nd("inj", "inject", [["ask"]], flow="A"),
            nd("ask", "test-asker", [["dbg"]], flow="A"),
            nd("dbg", "debug", flow="A"),
            nd("li", "link-in", [["fn"]], flow="B", channel="tool:double"),
            nd("fn", "function", [["lr"]], flow="B", code="def on_message(msg, send):\n    msg['payload'] *= 2\n    return msg\n"),
            nd("lr", "link-out", flow="B", mode="return"),
            nd("li2", "link-in", flow="B", channel="other"),
        ),
        [],
    )
    assert not res.errors, res.errors
    rt.inject("inj")
    await settle()
    assert [(m["payload"], m["call"], "_linkSource" in m) for m in debugged(rt)] == [(42, "c1", False)]
    assert rt.nodes["ask"].channels == ["other", "tool:double"]
    await rt.stop()
