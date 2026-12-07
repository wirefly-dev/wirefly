"""Tests for the Ping node: an ICMP echo to a host, routed to "alive" or "dead".

Organised by the checklist of tests/README.md (1 metadata … 10 integration).

The network is faked by replacing `Ping.ping` (the method that sends the echo request), except in
the last section, which pings 127.0.0.1 for real when the machine allows unprivileged ICMP sockets
(containers and some CI runners do not).
"""

from __future__ import annotations

import asyncio
import socket

import pytest
from pydantic import ValidationError

from wirefly.nodes.ping import NODES, Ping
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness


def can_ping() -> bool:
    try:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP).close()
    except OSError:
        return False
    return True


def harness(answer: float | type[BaseException] | BaseException = 1.5, **config: object) -> tuple[NodeHarness, list[str]]:
    """A Ping node whose network answers `answer` (a time in ms) or raises it; also returns the pinged hosts."""
    h = NodeHarness(Ping, config)
    pinged: list[str] = []

    async def fake(host: str, seq: int) -> float:
        pinged.append(host)
        if isinstance(answer, (int, float)):
            return float(answer)
        raise answer

    h.node.ping = fake  # type: ignore[method-assign]
    return h, pinged


def status(h: NodeHarness) -> dict[str, str] | None:
    return h.rt.statuses.get(h.node.id)


# ------------------------------------------------------------------ 1. metadata & schema


def test_registered_with_two_outputs() -> None:
    assert NODES == [Ping]
    d = default_registry().get("ping").describe()  # type: ignore[union-attr]
    assert (d["type"], d["category"], d["inputs"], d["outputs"]) == ("ping", "network", 1, 2)
    assert d["outputLabels"] == ["alive", "dead"]


def test_schema_fields_have_titles_and_defaults() -> None:
    props = Ping.Config.model_json_schema()["properties"]
    for key in ("host", "timeout"):
        assert props[key]["title"] and "default" in props[key]
    assert Ping.Config().host == "" and Ping.Config().timeout == 1.0


# ------------------------------------------------------------------ 2. config validation


@pytest.mark.parametrize("timeout", [0, -1, 30.5, "abc"])
def test_bad_timeouts_are_refused(timeout: object) -> None:
    with pytest.raises(ValidationError):
        Ping.Config(timeout=timeout)


@pytest.mark.parametrize("timeout", [0.01, 30])
def test_timeouts_at_the_bounds_are_accepted(timeout: float) -> None:
    assert Ping.Config(timeout=timeout).timeout == timeout


# ------------------------------------------------------------------ 3. happy path


async def test_alive_goes_to_output_1_with_the_round_trip_time() -> None:
    h, pinged = harness(2.5, host="router")
    await h.start()
    await h.input({"payload": "ignored", "topic": "t"})
    assert pinged == ["router"]
    assert h.sent == [(0, {"payload": 2.5, "topic": "t", "host": "router", "ok": True})]
    await h.stop()


async def test_dead_goes_to_output_2_with_the_host() -> None:
    h, _ = harness(TimeoutError, host="router")
    await h.start()
    await h.input({"payload": 1})
    assert h.sent == [(1, {"payload": "router", "host": "router", "ok": False})]
    await h.stop()


async def test_empty_host_pings_the_payload() -> None:
    h, pinged = harness(1.0)
    await h.start()
    await h.input({"payload": "  nas.local  "})
    assert pinged == ["nas.local"] and h.sent[0][1]["host"] == "nas.local"
    await h.stop()


# ------------------------------------------------------------------ 4. input edge cases


@pytest.mark.parametrize("payload", [None, "", "   "])
async def test_no_host_at_all_is_an_error(payload: object) -> None:
    h, pinged = harness(1.0)
    await h.start()
    with pytest.raises(ValueError, match="no host"):
        await h.input({"payload": payload})
    assert pinged == [] and h.sent == []
    await h.stop()


async def test_missing_payload_with_a_host_is_fine() -> None:
    h, _ = harness(1.0, host="box")
    await h.start()
    await h.input({})
    assert h.sent[0][0] == 0
    await h.stop()


# ------------------------------------------------------------------ 5. message preservation


async def test_msgid_and_extra_keys_survive() -> None:
    h, _ = harness(TimeoutError, host="box")
    await h.start()
    await h.input({"_msgid": "m1", "payload": 0, "room": "attic"})
    out, msg = h.sent[0]
    assert out == 1 and msg["_msgid"] == "m1" and msg["room"] == "attic"
    await h.stop()


async def test_sequence_numbers_differ_between_pings() -> None:
    h = NodeHarness(Ping, {"host": "box"})
    seqs: list[int] = []

    async def fake(host: str, seq: int) -> float:
        seqs.append(seq)
        return 1.0

    h.node.ping = fake  # type: ignore[method-assign]
    await h.start()
    for _ in range(3):
        await h.input({})
    assert len(set(seqs)) == 3
    await h.stop()


# ------------------------------------------------------------------ 6. errors


async def test_unknown_host_raises_and_sends_nothing() -> None:
    h, _ = harness(socket.gaierror(-2, "Name or service not known"), host="nowhere.invalid")
    await h.start()
    with pytest.raises(OSError):
        await h.input({})
    assert h.sent == []
    assert status(h) == {"color": "red", "text": "nowhere.invalid: Name or service not known"}
    await h.stop()


# ------------------------------------------------------------------ 7. status


async def test_status_green_with_the_time_then_red_on_timeout() -> None:
    h, _ = harness(3.25, host="box")
    await h.start()
    await h.input({})
    assert status(h) == {"color": "green", "text": "box: 3.25 ms"}
    h.node.ping = harness(TimeoutError)[0].node.ping  # type: ignore[method-assign]
    await h.input({})
    assert status(h) == {"color": "red", "text": "box: no answer"}
    await h.stop()


# ------------------------------------------------------------------ 8. lifecycle / 9. timing
# The node keeps no timer or task between messages: one ping per message, awaited in on_message.


async def test_restart_works() -> None:
    h, _ = harness(1.0, host="box")
    await h.start()
    await h.stop()
    await h.start()
    await h.input({})
    assert len(h.sent) == 1
    await h.stop()


# ------------------------------------------------------------------ 10. integration (real ICMP)

needs_icmp = pytest.mark.skipif(not can_ping(), reason="unprivileged ICMP sockets are not allowed here")


@needs_icmp
async def test_localhost_answers_for_real() -> None:
    h = NodeHarness(Ping, {"host": "127.0.0.1", "timeout": 2})
    await h.start()
    await h.input({})
    out, msg = h.sent[0]
    assert out == 0 and msg["ok"] is True and isinstance(msg["payload"], float)
    await h.stop()


@needs_icmp
async def test_a_documentation_address_times_out_for_real() -> None:
    h = NodeHarness(Ping, {"host": "192.0.2.1", "timeout": 0.2})  # TEST-NET-1: never answers
    await h.start()
    await h.input({})
    assert h.sent[0][0] == 1
    await h.stop()


@needs_icmp
async def test_in_a_runtime_both_outputs_reach_their_debug_node() -> None:
    rt = Runtime(default_registry())
    nodes = [
        NodeDef("alive", "inject", "f", {"payload": '"127.0.0.1"', "once": True}, wires=[["p"]]),
        NodeDef("dead", "inject", "f", {"payload": '"192.0.2.1"', "once": True}, wires=[["p"]]),
        NodeDef("p", "ping", "f", {"timeout": 0.3}, wires=[["d0"], ["d1"]]),
        NodeDef("d0", "debug", "f", {}),
        NodeDef("d1", "debug", "f", {}),
    ]
    await rt.deploy([FlowDef("f", "F", nodes)])
    got: dict[str, object] = {}
    for _ in range(40):
        await asyncio.sleep(0.05)
        got = {e["nodeId"]: e["value"]["payload"] for e in rt.debug_log if e["nodeId"] in ("d0", "d1")}
        if len(got) == 2:
            break
    assert isinstance(got["d0"], float) and got["d1"] == "192.0.2.1"
    await rt.stop()
