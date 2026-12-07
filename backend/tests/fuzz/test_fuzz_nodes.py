"""Property-based fuzzing of every built-in node.

Example-based tests only cover the cases someone thought of. Here Hypothesis
generates random — and nasty — configs and message sequences, and checks the
invariants every node must respect:

* a node may refuse a message with a *deliberate* error (ValueError, OSError…),
  never with an error that betrays a bug (TypeError, AttributeError, KeyError…);
* everything it sends is a dict, on an existing output, and can be serialized
  for the editor;
* statuses use a known color; widget values can be serialized;
* after stop() no background task is left and nothing more is sent.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from wirefly.events import sanitize
from wirefly.node import Node
from wirefly.registry import default_registry
from wirefly.testing import NodeHarness

REG = default_registry()
# examples per node: 20 for everyday runs; `FUZZ_EXAMPLES=500 pytest tests/fuzz` for a deep campaign
FUZZ_EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "20"))

# Errors that betray a bug in the node (as opposed to a deliberate refusal of bad input).
BUG_ERRORS = (
    TypeError,
    AttributeError,
    KeyError,
    IndexError,
    ZeroDivisionError,
    NameError,
    RecursionError,
    AssertionError,
    NotImplementedError,
)
COLORS = {"green", "blue", "yellow", "red", "grey"}

# Nodes that talk to the network get a fake connection (see prepare()); the Function
# node runs user code, whose own bugs are not the node's (it gets a pass-through code).
NETWORK = {"mqtt-in", "mqtt-out", "http-request", "websocket", "http-in", "ping"}
FUZZED = sorted(t for t in (d["type"] for d in REG.describe()) if REG.source(t) == "builtin")

# ------------------------------------------------------------------ strategies

WEIRD_KEYS = st.sampled_from(["self", "_msgid", "", "msg", "msg.payload", "payload.x", "__class__", "🔥", "a" * 200])
scalars = (
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**70), max_value=2**70)
    | st.floats(allow_nan=True, allow_infinity=True)
    | st.text(max_size=60)
    | st.binary(max_size=40)
    | st.sampled_from(["", " ", "0", "1", "true", "on", "ON", "nan", "inf", "-1e309", "{{ payload }}", "\x00", "é"])
)
values = st.recursive(
    scalars,
    lambda children: st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=8) | WEIRD_KEYS, children, max_size=4),
    max_leaves=12,
)


@st.composite
def messages(draw: st.DrawFn) -> dict[str, Any]:
    msg: dict[str, Any] = {}
    if draw(st.booleans()) or draw(st.booleans()):
        msg["payload"] = draw(values)
    if draw(st.booleans()):
        msg["topic"] = draw(st.text(max_size=20) | values)
    if draw(st.booleans()):
        msg["_msgid"] = draw(st.text(max_size=10))
    for _ in range(draw(st.integers(0, 3))):
        msg[draw(st.text(max_size=8) | WEIRD_KEYS)] = draw(values)
    return msg


STRING_SAMPLES = ["", "msg.payload", "payload.a.b", "{{ payload }}", "/x", "a..b"]
ASCII = st.characters(max_codepoint=127)  # the rules' regexes are ASCII (see wirefly.fields)


def _patterns(p: dict[str, Any]) -> list[str]:
    """The regular expressions a string field must match: its `pattern`, or the `allOf` of several."""
    if "pattern" in p:
        return [p["pattern"]]
    return [q["pattern"] for q in p.get("allOf", []) if "pattern" in q]


def _fits(s: str, p: dict[str, Any], patterns: list[str]) -> bool:
    if len(s) < p.get("minLength", 0) or len(s) > p.get("maxLength", math.inf):
        return False
    return all(re.fullmatch(q, s, re.ASCII | re.DOTALL) for q in patterns)


def string_strategy(p: dict[str, Any]) -> st.SearchStrategy[str]:
    """Strings that respect the field's length bounds and patterns, most of the time.

    Patterns come from the schema: each one in turn generates a value (`from_regex`, ASCII) that
    must fit all of them. Taking turns matters: a broad rule such as `required` (any non-empty
    string) almost never draws a value fitting a narrow one such as `#rrggbb`, while the narrow one
    draws values the broad one accepts. After 50 misses the default strings are used; a config
    they break is refused.
    """
    lo = p.get("minLength", 0)
    default = st.text(min_size=lo, max_size=max(lo, min(p.get("maxLength", 30), 30))) | st.sampled_from(STRING_SAMPLES)
    patterns = _patterns(p)
    if not patterns:
        return default.filter(lambda s: _fits(s, p, patterns))

    generators = [st.from_regex(pattern, fullmatch=True, alphabet=ASCII) for pattern in patterns]

    @st.composite
    def matching(draw: st.DrawFn) -> str:
        for i in range(50):
            s = draw(generators[i % len(generators)])
            if _fits(s, p, patterns):
                return s
        return draw(default)

    return matching()


def prop_strategy(name: str, p: dict[str, Any], tmp: Path) -> st.SearchStrategy[Any]:
    if name == "path":
        return st.just(str(tmp / "fuzz.txt"))
    if "enum" in p:
        return st.sampled_from(p["enum"])
    t = p.get("type")
    if t == "boolean":
        return st.booleans()
    if t in ("integer", "number"):
        lo = p.get("minimum", p.get("exclusiveMinimum", -1e6))
        hi = p.get("maximum", 1e6)
        if t == "integer":
            return st.integers(int(math.ceil(lo)), int(hi))
        # keep timers short: the fuzz must stay fast
        if any(k in name for k in ("seconds", "after", "interval", "every", "timeout", "duration")):
            hi = min(hi, 0.05) if lo <= 0.05 else lo + 0.05
        return st.floats(lo, hi, allow_nan=False, allow_infinity=False, exclude_min="exclusiveMinimum" in p)
    if t == "array":
        return st.lists(st.text(max_size=10), max_size=3)
    return string_strategy(p)


@st.composite
def configs(draw: st.DrawFn, cls: type[Node], tmp: Path) -> dict[str, Any]:
    props = cls.Config.model_json_schema().get("properties", {})
    cfg = {k: draw(prop_strategy(k, p, tmp)) for k, p in props.items() if k != "name" and draw(st.booleans())}
    if cls.type == "function":
        cfg["code"] = "def on_message(msg, send):\n    return msg\n"
    if cls.type == "exec":  # never run random commands: a harmless program, random arguments
        cfg["command"] = "echo fuzz"
    if cls.type == "watch":  # never watch random paths (or the whole disk)
        cfg["path"] = str(tmp)
    if cls.type == "websocket":
        cfg["mode"] = "server"
        cfg["url"] = "/ws/fuzz"
    return cfg


# ----------------------------------------------------------- fake connections


class FakeConn:
    """Stands in for the MQTT broker connection."""

    connected = True
    backlog: list[Any] = []

    async def publish(self, topic: str, payload: Any, qos: int, retain: bool) -> bool:
        assert isinstance(topic, str)
        assert payload is None or isinstance(payload, str | bytes | int | float), type(payload)
        return True

    async def subscribe(self, *a: Any) -> None: ...
    async def unsubscribe(self, *a: Any) -> None: ...


async def prepare(h: NodeHarness) -> None:
    """Start the node, swapping real network access for fakes."""
    node = h.node
    if node.type in ("mqtt-in", "mqtt-out"):
        node._conn = FakeConn()  # type: ignore[attr-defined]
        node.status("green", "connected")
        return
    if node.type == "mqtt-broker":  # never open a connection to a random address
        node.status("yellow", "connecting…")
        return
    await h.start()
    if node.type == "ping":  # never ping random hosts: a fake network that answers at once

        async def fake_ping(host: str, seq: int) -> float:
            return 1.0

        node.ping = fake_ping  # type: ignore[method-assign]
    if node.type == "http-request":
        await node._client.aclose()  # type: ignore[attr-defined]
        node._client = httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'{"ok": true}'))
        )


def check_error(exc: BaseException, where: str, cls: type[Node]) -> None:
    if isinstance(exc, BUG_ERRORS) and not isinstance(exc, UnicodeError):
        raise AssertionError(f"{cls.type}: {where} raised a bug-type error: {type(exc).__name__}: {exc}") from exc


def check_outputs(h: NodeHarness, cls: type[Node]) -> None:
    n_out = max(cls.outputs, int(getattr(h.node.config, "outputs", 0) or 0))
    for output, msg in h.sent:
        assert isinstance(msg, dict), f"{cls.type}: sent a {type(msg).__name__}, not a dict"
        assert 0 <= output < n_out, f"{cls.type}: sent on output {output}, it has {n_out}"
        json.dumps(sanitize(msg), allow_nan=False)  # strict JSON: the browser must be able to parse it
    for status in h.rt.statuses.values():
        assert status is None or status["color"] in COLORS, f"{cls.type}: bad status {status}"
    for value in h.rt.widget_values.values():
        json.dumps(sanitize(value), allow_nan=False)
    for series in h.rt.widget_series.values():
        for points in series.values():
            for p in points:
                for v in p.values():
                    assert isinstance(v, float) and math.isfinite(v), f"{cls.type}: chart point {p!r}"


# ------------------------------------------------------------------- the test


@pytest.mark.parametrize("node_type", FUZZED)
@settings(max_examples=FUZZ_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
def test_node_survives_random_configs_and_messages(node_type: str, data: st.DataObject, tmp_path: Path) -> None:
    cls = REG.get(node_type)
    assert cls is not None
    cfg = data.draw(configs(cls, tmp_path), label="config")
    try:
        h = NodeHarness(cls, cfg, node_id="fuzz")
    except ValidationError:
        assume(False)  # an invalid config is refused at deploy: fine
        return
    msgs = data.draw(st.lists(messages(), min_size=1, max_size=5), label="messages")
    widget_values = data.draw(st.lists(values, max_size=2), label="widget") if cls.widget else []

    async def scenario() -> None:
        try:
            await prepare(h)
        except BaseException as exc:  # noqa: BLE001 - failing to start is fine, crashing is not
            check_error(exc, "on_start", cls)
            return
        for msg in msgs:
            try:
                await h.node.on_message(msg, h.node.send)
            except BaseException as exc:  # noqa: BLE001
                check_error(exc, f"on_message({msg!r:.200})", cls)
            await asyncio.sleep(0)
        for v in widget_values:
            try:
                await h.node.on_widget(v, h.node.send)
            except BaseException as exc:  # noqa: BLE001
                check_error(exc, f"on_widget({v!r:.200})", cls)
        await asyncio.sleep(0.01)
        for _, exc, msg in h.rt.errors:  # errors raised in background tasks
            check_error(exc, "a background task", cls)
        check_outputs(h, cls)
        if node_type not in ("mqtt-in", "mqtt-out"):
            await h.stop()
        sent_after_stop = len(h.sent)
        await asyncio.sleep(0.02)
        assert len(h.sent) == sent_after_stop, f"{cls.type}: sent messages after stop()"
        assert not h.node._tasks, f"{cls.type}: tasks left after stop()"

    asyncio.run(scenario())
