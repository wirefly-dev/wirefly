"""Tests for the Assert node, organised by the checklist of tests/README.md (1 metadata … 11 help).

The runs (Tests tab, `wirefly test`) are tested in tests/test_flowtests.py.
"""

from __future__ import annotations

import asyncio
import math

import pytest
from pydantic import ValidationError

from wirefly.nodes.assertion import NODES, SETTLE, Assert, parse_expected, same, type_of
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()


def harness(**config) -> NodeHarness:
    return NodeHarness(Assert, {"timeout": 0, **config})


def verdicts(h: NodeHarness) -> list[tuple[bool, str]]:
    return [(m["ok"], m["text"]) for _, m in h.sent]


async def feed(h: NodeHarness, *payloads, **extra) -> None:
    for p in payloads:
        await h.input({"payload": p, **extra})


# ------------------------------------------------------------- 1. metadata & schema


def test_metadata_and_schema() -> None:
    assert NODES == [Assert]
    d = Assert.describe()
    assert (d["type"], d["category"], d["inputs"], d["outputs"]) == ("assert", "common", 1, 1)
    assert Assert.output_labels == ["result"]
    props = d["config"]["properties"]
    for name in ("name", "property", "check", "expected", "tolerance", "count", "exact", "timeout"):
        assert "title" in props[name] and "default" in props[name], name
    assert props["expected"]["format"] == "value"
    assert "is true" not in props["expected"]["x-show-if"]["check"]
    assert props["tolerance"]["x-show-if"] == {"check": ["equals", "not equals"]}
    cfg = Assert.Config()
    assert (cfg.property, cfg.check, cfg.expected, cfg.count, cfg.exact, cfg.timeout) == ("msg.payload", "equals", "", 1, True, 2)
    assert REG.get("assert") is Assert


# ------------------------------------------------------------- 2. config validation


@pytest.mark.parametrize(
    "config",
    [
        {"check": "nope"},
        {"count": 0},
        {"count": 10_001},
        {"timeout": -1},
        {"timeout": 3601},
        {"tolerance": -0.1},
        {"check": "matches", "expected": "("},
        {"check": "type is", "expected": "integer"},
        {"check": "type is", "expected": ""},
        {"check": ">", "expected": "abc"},
        {"check": "<=", "expected": "true"},
        {"check": ">=", "expected": ""},
        {"count": "many"},
    ],
)
def test_invalid_config_is_refused(config: dict) -> None:
    with pytest.raises(ValidationError):
        Assert.Config.model_validate(config)


@pytest.mark.parametrize(
    "config",
    [
        {"count": 1},
        {"count": 10_000},
        {"timeout": 0},
        {"timeout": 3600},
        {"tolerance": 0},
        {"check": "matches", "expected": r"^\d+$"},
        {"check": "matches", "expected": ""},
        {"check": "type is", "expected": "number"},
        {"check": "type is", "expected": '"array"'},
        {"check": ">", "expected": "-1.5"},
        {"check": "is true", "expected": "anything: not read"},
    ],
)
def test_edge_config_is_accepted(config: dict) -> None:
    Assert.Config.model_validate(config)


# ------------------------------------------------------------- helpers


def test_parse_expected() -> None:
    assert parse_expected("42") == 42 and parse_expected('"42"') == "42" and parse_expected("[1, {}]") == [1, {}]
    assert parse_expected("hello") == "hello" and parse_expected("") == "" and parse_expected("NaN") == "NaN"
    assert parse_expected("null") is None and parse_expected("true") is True


@pytest.mark.parametrize(
    ("a", "b", "tol", "equal"),
    [
        (42, 42, 0, True),
        (42, 42.0, 0, True),
        (42, "42", 0, False),
        (1, True, 0, False),
        (0, False, 0, False),
        (None, None, 0, True),
        (None, 0, 0, False),
        (True, True, 0, True),
        (0.1 + 0.2, 0.3, 0, False),
        (0.1 + 0.2, 0.3, 1e-9, True),
        (10, 11, 1, True),
        (10, 11.5, 1, False),
        ([1, 2.0001], [1, 2], 0.001, True),
        ([1, 2], [1, 2, 3], 0, False),
        ((1, 2), [1, 2], 0, True),
        ({"a": 1, "b": [True]}, {"b": [True], "a": 1}, 0, True),
        ({"a": 1}, {"a": 1, "b": 2}, 0, False),
        ({"a": 1}, {"a": True}, 0, False),
        (b"hi", "hi", 0, True),
        ("é", "é", 0, True),
        (float("nan"), float("nan"), 0, True),
        (float("inf"), float("inf"), 0, True),
        ({1, 2}, [1, 2], 0, False),
    ],
)
def test_same_is_strict(a, b, tol, equal) -> None:
    assert same(a, b, tol) is equal


def test_type_of() -> None:
    assert [type_of(v) for v in (1, 1.5, "a", True, None, [1], (1,), {"a": 1}, b"x")] == [
        "number", "number", "string", "boolean", "null", "array", "array", "object", "bytes",
    ]


# ------------------------------------------------------------- 3. happy path, every check


@pytest.mark.parametrize(
    ("check", "expected", "good", "bad"),
    [
        ("equals", "42", 42, "42"),
        ("equals", '{"a": [1, null]}', {"a": [1, None]}, {"a": [1]}),
        ("equals", "hello world", "hello world", "hello"),
        ("not equals", "42", 41, 42),
        ("contains", "ell", "hello", "help"),
        ("contains", "2", [1, 2, 3], [1, 3]),
        ("contains", '"b"', ["a", "b"], ["a"]),
        ("contains", "temp", {"temp": 1}, {"hum": 1}),
        ("contains", "x", "xyz", 123),
        ("matches", r"^\d{3}$", "123", "1234"),
        ("type is", "array", [1], {"a": 1}),
        ("type is", "null", None, 0),
        ("type is", "boolean", False, 0),
        (">", "10", 10.5, 10),
        (">=", "10", 10, 9.99),
        ("<", "0", -1, 0),
        ("<=", "0", 0, True),
        ("is true", "", True, 1),
        ("is false", "", False, None),
    ],
)
async def test_every_check(check: str, expected: str, good, bad) -> None:
    h = harness(check=check, expected=expected, exact=False)
    await feed(h, good)
    assert verdicts(h) == [(True, "")]
    h = harness(check=check, expected=expected, exact=False)
    await feed(h, bad)
    assert len(h.sent) == 1 and h.sent[0][1]["ok"] is False and h.sent[0][1]["text"]


async def test_exists_and_is_missing_look_at_the_property_itself() -> None:
    h = harness(check="exists", property="msg.data.temp", exact=False)
    await h.input({"data": {"temp": None}})
    assert verdicts(h) == [(True, "")]
    h = harness(check="exists", property="data.temp", exact=False)
    await h.input({"data": {}})
    assert verdicts(h) == [(False, "msg.data.temp is missing")]
    h = harness(check="is missing", property="topic", exact=False)
    await h.input({"payload": 1})
    assert verdicts(h) == [(True, "")]
    h = harness(check="is missing", property="topic", exact=False)
    await h.input({"topic": "x"})
    assert verdicts(h) == [(False, 'msg.topic exists: "x"')]


async def test_tolerance_and_not_equals() -> None:
    h = harness(expected="21.5", tolerance=0.1, exact=False)
    await feed(h, 21.55)
    assert verdicts(h)[0][0] is True
    h = harness(check="not equals", expected="21.5", tolerance=0.1, exact=False)
    await feed(h, 21.55)
    assert verdicts(h)[0][0] is False


async def test_several_messages() -> None:
    h = harness(check=">", expected="0", count=3, exact=False)
    await feed(h, 1, 2)
    assert h.sent == [] and h.status == {"color": "blue", "text": "2/3 received"}
    await feed(h, 3)
    assert verdicts(h) == [(True, "")]
    assert h.sent[0][1]["payload"] == [1, 2, 3]


async def test_exact_waits_for_one_too_many() -> None:
    h = harness(expected="1", count=1)
    await feed(h, 1)
    assert h.sent == []  # one more may still come
    await h.wait(SETTLE + 0.05)
    assert verdicts(h) == [(True, "")]
    await feed(h, 1)  # after the pass: one too many
    assert verdicts(h)[-1] == (False, "one message too many: 1")
    assert h.status["color"] == "red"


async def test_exact_fails_within_the_settle_time() -> None:
    h = harness(expected="1", count=1)
    await feed(h, 1, 1)
    assert verdicts(h) == [(False, "2 messages, expected 1")]
    await h.wait(SETTLE + 0.05)
    assert len(h.sent) == 1  # the pass that was coming is cancelled


async def test_without_exact_the_extra_messages_are_ignored() -> None:
    h = harness(expected="1", exact=False)
    await feed(h, 1, 2, 3)
    assert verdicts(h) == [(True, "")]


async def test_the_first_bad_message_fails_at_once() -> None:
    h = harness(expected="1", count=3)
    await feed(h, 1, 2, 1)
    assert verdicts(h) == [(False, "got 2, expected equals 1")]
    assert h.sent[0][1]["payload"] == [1, 2]


# ------------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize("msg", [{}, {"payload": None}, {"payload": ""}, {"payload": b"\xff"}, {"payload": {"a": [{"b": None}]}}, {"payload": "ü😀"}])
@pytest.mark.parametrize("check", ["equals", "not equals", "contains", "matches", "type is", ">", "is true", "exists", "is missing"])
async def test_odd_inputs_never_crash(msg: dict, check: str) -> None:
    expected = {"type is": "string", ">": "1", "matches": "a"}.get(check, "x")
    h = harness(check=check, expected=expected, exact=False)
    await h.input(msg)
    assert len(h.sent) == 1 and isinstance(h.sent[0][1]["ok"], bool)


async def test_nan_is_never_greater_nor_smaller() -> None:
    for check in (">", "<", ">=", "<="):
        h = harness(check=check, expected="0", exact=False)
        await feed(h, math.nan)
        assert verdicts(h)[0][0] is False


async def test_unicode_and_long_values_in_the_reason() -> None:
    h = harness(expected='"é"', exact=False)
    await feed(h, "x" * 500)
    text = verdicts(h)[0][1]
    assert text.startswith('got "xxx') and "…" in text and text.endswith('expected equals "é"')


# ------------------------------------------------------------- 5. message preservation


async def test_result_message() -> None:
    h = harness(name="double", expected='{"v": 42}', exact=False, property="msg.data")
    await h.input({"data": {"v": 42}, "_msgid": "m1", "topic": "t", "extra": 1})
    out, msg = h.sent[0]
    assert out == 0
    assert msg == {"payload": {"v": 42}, "ok": True, "expected": {"v": 42}, "text": "", "topic": "double"}


async def test_unnamed_assert_topic_is_its_label() -> None:
    h = harness(exact=False, expected='""')
    await feed(h, "")
    assert h.sent[0][1]["topic"] == "Assert"


# ------------------------------------------------------------- 6. errors


async def test_a_catastrophic_regex_does_not_freeze() -> None:
    import time

    h = harness(check="matches", expected=r"^(a+)+$", exact=False)
    start = time.monotonic()
    await feed(h, "a" * 40 + "!")  # `re` would need hours on this
    assert time.monotonic() - start < 2 and verdicts(h)[0][0] is False


async def test_a_regex_that_runs_too_long_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from wirefly.nodes import assertion

    def slow(pattern, text, timeout=None):
        raise TimeoutError

    monkeypatch.setattr(assertion.regex, "search", slow)
    h = harness(check="matches", expected="x", exact=False)
    with pytest.raises(TimeoutError, match="regular expression took more than"):
        await feed(h, "x")


# ------------------------------------------------------------- 7. status


async def test_status_through_a_run() -> None:
    h = harness(expected="1", count=2, timeout=0.1)
    await h.start()
    assert h.status == {"color": "grey", "text": "waiting"}
    h.node.reset()
    assert h.status == {"color": "blue", "text": "0/2 received"}
    await feed(h, 1)
    assert h.status == {"color": "blue", "text": "1/2 received"}
    await h.wait(0.15)
    assert h.status == {"color": "red", "text": "1 of 2 messages in 0.1 s"}
    h.node.reset(run=False)
    assert h.status == {"color": "grey", "text": "waiting"}
    await feed(h, 1, 1)
    await h.wait(SETTLE + 0.05)
    assert h.status == {"color": "green", "text": "passed"}


async def test_a_long_reason_is_cut_in_the_status() -> None:
    h = harness(expected="1", exact=False)
    await feed(h, "y" * 300)
    assert len(h.status["text"]) <= 120


# ------------------------------------------------------------- 8. lifecycle


async def test_timeout_only_during_a_run() -> None:
    h = harness(timeout=0.05, expected="1")
    await h.start()
    await h.wait(0.1)
    assert h.sent == []  # no run: no timeout
    h.node.reset()
    await h.wait(0.1)
    assert verdicts(h) == [(False, "0 of 1 message in 0.05 s")]


async def test_reset_starts_from_zero_and_cancels_the_timers() -> None:
    h = harness(timeout=1, expected="1")
    h.node.reset()
    await feed(h, 1)
    h.node.reset()  # the pass that was coming and the timeout are dropped
    assert h.node.got == [] and h.node.state == "running"
    await feed(h, 1)
    await h.wait(SETTLE + 0.05)
    assert verdicts(h) == [(True, "")]
    assert h.node.result() == {"node": "n1", "name": "Assert", "state": "pass", "text": "", "received": 1}


async def test_nothing_is_sent_after_stop() -> None:
    h = harness(timeout=0.05, expected="1")
    h.node.reset()
    await feed(h, 1)
    await h.stop()
    await h.wait(SETTLE + 0.1)
    assert h.sent == []


async def test_a_verdict_is_kept_until_the_next_run() -> None:
    h = harness(expected="1", exact=False)
    await feed(h, 2)
    await feed(h, 1)
    assert verdicts(h) == [(False, "got 2, expected equals 1")]


# ------------------------------------------------------------- 9. timing


async def test_verdict_comes_as_soon_as_known() -> None:
    h = harness(expected="1", exact=False, timeout=5)
    h.node.reset()
    loop = asyncio.get_running_loop()
    start = loop.time()
    await feed(h, 1)
    assert verdicts(h) == [(True, "")] and loop.time() - start < 0.05


# ------------------------------------------------------------- 10. integration


async def test_in_a_runtime_with_events() -> None:
    rt = Runtime(REG)
    q = rt.bus.subscribe()
    code = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="F",
                nodes=[
                    NodeDef(id="in", type="inject", flow_id="f1", config={"payload": "21", "test": True}, wires=[["fn"]]),
                    NodeDef(id="fn", type="function", flow_id="f1", config={"code": code}, wires=[["a"]]),
                    NodeDef(id="a", type="assert", flow_id="f1", config={"expected": "42"}, wires=[["dbg"]]),
                    NodeDef(id="dbg", type="debug", flow_id="f1"),
                ],
            )
        ]
    )
    report = await rt.services["tests"].run()
    assert report["summary"] == {"pass": 1, "fail": 0, "running": 0, "waiting": 0}
    debug = [e["value"] for e in rt.debug_log if e["kind"] == "debug"]
    assert debug[-1]["ok"] is True and debug[-1]["payload"] == 42
    events = []
    while not q.empty():
        ev = q.get_nowait()
        events.extend(ev["events"] if ev.get("t") == "batch" else [ev])
    states = [e["state"] for e in events if e.get("t") == "test"]
    assert states[-1] == "pass" and "running" in states
    assert {"t": "tests", "running": True, "tab": None} in events
    await rt.stop()


async def test_a_timeout_with_nothing_received_sends_null() -> None:
    h = harness(timeout=0.05)
    h.node.reset()
    await h.wait(0.1)
    assert h.sent[0][1]["payload"] is None
    h = harness(timeout=0.05, count=2)
    h.node.reset()
    await h.wait(0.1)
    assert h.sent[0][1]["payload"] == []
