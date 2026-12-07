"""A broken node must never take Wirefly down: each scenario here is a real failure mode."""

import asyncio

import aiomqtt
import pytest

from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.watchdog import LoopWatchdog

REG = default_registry()


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires=None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def fn(code: str, wires=None) -> NodeDef:
    return nd("fn", "function", wires or [["dbg"]], code=code)


def errors(rt: Runtime) -> list[str]:
    return [e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "error"]


def debugged(rt: Runtime) -> list:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug"]


async def settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


@pytest.mark.parametrize(
    "raise_stmt, expected",
    [
        ("import sys; sys.exit(3)", "SystemExit"),
        ("raise KeyboardInterrupt", "KeyboardInterrupt"),
        ("raise SystemExit('bye')", "SystemExit"),
    ],
)
async def test_exit_in_a_function_node_is_an_error_and_the_node_keeps_working(raise_stmt, expected) -> None:
    code = f'def on_message(msg, send):\n    if msg["payload"] == 1:\n        {raise_stmt}\n    return msg\n'
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["fn"]], payload="1"), nd("inj2", "inject", [["fn"]], payload="2"), fn(code), nd("dbg", "debug")))
    rt.inject("inj")
    await settle()
    rt.inject("inj2")  # the node's worker must still be alive
    await settle()
    assert any(expected in e for e in errors(rt))
    assert debugged(rt) == [2]
    await rt.stop()


async def test_exit_at_import_time_fails_the_start_cleanly() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(flow(fn("import sys\nsys.exit(1)\ndef on_message(msg, send): pass\n"), nd("dbg", "debug")))
    assert "fn" in res.errors and "SystemExit" in res.errors["fn"]
    assert rt.statuses["fn"]["color"] == "red"
    assert "fn" not in rt.nodes  # not left half-started
    await rt.stop()


async def test_exit_in_a_background_task_is_reported() -> None:
    code = (
        "import asyncio, sys\n"
        "async def on_start():\n"
        "    async def later():\n"
        "        await asyncio.sleep(0.01)\n"
        "        sys.exit(0)\n"
        "    node.create_task(later())\n"
        "def on_message(msg, send): return msg\n"
    )
    rt = Runtime(REG)
    await rt.deploy(flow(fn(code), nd("dbg", "debug")))
    await settle()
    assert any("SystemExit" in e for e in errors(rt))
    await rt.stop()


@pytest.mark.parametrize(
    "call, fragment",
    [
        ('send("text")', "must be a dict"),
        ("send(42)", "must be a dict"),
        ("send([msg, 'x'])", "must be a dict"),
        ("send(msg, -1)", "output must be an index"),
        ("send(msg, '1')", "output must be an index"),
        ("send(msg, True)", "output must be an index"),
    ],
)
async def test_bad_send_calls_are_clear_errors(call, fragment) -> None:
    code = f"async def on_message(msg, send):\n    await {call}\n"
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["fn"]]), fn(code, [["dbg"], ["dbg"]]), nd("dbg", "debug")))
    rt.inject("inj")
    await settle()
    assert any(fragment in e for e in errors(rt)), errors(rt)
    assert debugged(rt) == []  # in particular, -1 must not mean "the last output"
    await rt.stop()


async def test_watchdog_names_the_node_that_freezes_the_loop() -> None:
    code = "import time\ndef on_message(msg, send):\n    time.sleep(0.8)\n    return msg\n"
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["fn"]]), fn(code), nd("dbg", "debug")))
    events = rt.bus.subscribe()
    dog = LoopWatchdog(rt, threshold=0.3, tick=0.05)
    await dog.start()
    rt.inject("inj")
    await settle(1.2)
    await dog.stop()
    assert [nid for nid, _ in dog.incidents] == ["fn"]
    assert 0.5 < dog.incidents[0][1] < 1.5
    assert rt.statuses["fn"]["color"] == "yellow" and "blocked" in rt.statuses["fn"]["text"]
    toasts = [e for e in iter_events(events) if e["t"] == "toast"]
    assert toasts and "asyncio.sleep" in toasts[0]["text"]
    assert debugged(rt) != []  # the flow went on once unblocked
    await rt.stop()


async def test_watchdog_stays_quiet_when_nodes_await() -> None:
    code = "import asyncio\nasync def on_message(msg, send):\n    await asyncio.sleep(0.6)\n    return msg\n"
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["fn"]]), fn(code), nd("dbg", "debug")))
    dog = LoopWatchdog(rt, threshold=0.3, tick=0.05)
    await dog.start()
    rt.inject("inj")
    await settle(0.9)
    await dog.stop()
    assert dog.incidents == []
    await rt.stop()


def iter_events(q):
    while not q.empty():
        yield q.get_nowait()


async def test_a_failing_mqtt_listener_does_not_drop_the_connection(monkeypatch) -> None:
    from wirefly.nodes import mqtt as mqtt_mod

    class FakeClient:
        def __init__(self, *a, **k) -> None:
            self.queue: asyncio.Queue = asyncio.Queue()
            FakeClient.instance = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def subscribe(self, *a, **k): ...

        @property
        def messages(self):
            async def gen():
                while True:
                    yield await self.queue.get()

            return gen()

    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", FakeClient)
    conn = mqtt_mod.BrokerConnection("localhost:1883")
    got = []

    def bad(message):
        raise RuntimeError("listener bug")

    await conn.subscribe("a/#", 0, bad)
    await conn.subscribe("a/#", 0, got.append)
    conn.start()
    await asyncio.sleep(0.05)

    class Msg:
        def __init__(self, t):
            self.topic = aiomqtt.Topic(t)

    FakeClient.instance.queue.put_nowait(Msg("a/1"))
    FakeClient.instance.queue.put_nowait(Msg("a/2"))
    await asyncio.sleep(0.05)
    assert [str(m.topic) for m in got] == ["a/1", "a/2"]
    assert conn.connected
    await conn.close()
