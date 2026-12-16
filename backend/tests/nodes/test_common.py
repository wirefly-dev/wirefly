"""Tests for the common nodes: Inject, Debug, Comment, Catch, Status.

Unit tests use NodeHarness where it works. Debug, Catch and Status need the
runtime (debug logging, error routing and status routing live there), so they
are tested through a real Runtime.

Checklist items that do not apply are commented where they are skipped:
- Inject and Comment have no inputs, so item 4/5 (input edges, message preservation) only
  apply to Inject's configured payload/topic and to Comment's text validation.
- Status has no inputs of its own (it receives runtime-fed status messages), so item 4 covers
  the status texts it receives (empty, unicode) and item 6 has no error path of its own.
- Comment, Catch and Status have no timers, so item 9 does not apply to them.
"""

from __future__ import annotations

import asyncio
import base64
import gc
import logging
import re
import time
import warnings
from datetime import datetime, timedelta

import pytest
from pydantic import BaseModel, Field, ValidationError

from wirefly.node import node_list_field, show_if
from wirefly.nodes import common as common_mod
from wirefly.nodes.common import Catch, Comment, Debug, Inject, Status, parse_value, when
from wirefly.nodes.logic import Change
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()


def flow(*nodes: NodeDef, fid: str = "f1") -> list[FlowDef]:
    return [FlowDef(id=fid, label=fid, nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, flow_id: str = "f1", **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow_id, config=config, wires=wires or [])


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def debug_values(rt: Runtime) -> list[dict]:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug"]


def payloads(h: NodeHarness) -> list:
    return [msg["payload"] for _, msg in h.sent]


def error_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "error"]


def output_entries(rt: Runtime, node_id: str) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "output" and e["nodeId"] == node_id]


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


# ============================================================ 1. metadata & schema


@pytest.mark.parametrize(
    ("cls", "type_", "category", "label"),
    [
        (Inject, "inject", "common", "Inject"),
        (Debug, "debug", "common", "Debug"),
        (Comment, "comment", "common", "Comment"),
        (Catch, "catch", "common", "Catch"),
        (Status, "status", "common", "Status"),
    ],
)
def test_describe_reports_type_category_and_label(cls, type_, category, label):
    d = cls.describe()
    assert (d["type"], d["category"], d["label"]) == (type_, category, label)


@pytest.mark.parametrize(
    ("cls", "ports"),
    [(Inject, (0, 1)), (Debug, (1, 0)), (Comment, (0, 0)), (Catch, (0, 1)), (Status, (0, 1))],
)
def test_describe_reports_ports(cls, ports):
    # Catch and Status are fed by the runtime, not by wires, so they report 0 inputs.
    d = cls.describe()
    assert (d["inputs"], d["outputs"]) == ports


@pytest.mark.parametrize("cls", [Inject, Debug, Comment, Catch, Status])
def test_config_schema_has_title_and_default_for_every_field(cls):
    props = cls.describe()["config"]["properties"]
    assert "name" in props
    for field, prop in props.items():
        assert prop.get("title"), f"{cls.__name__}.{field} has no title"
        assert "default" in prop, f"{cls.__name__}.{field} has no default"


@pytest.mark.parametrize("cls", [Inject, Debug, Comment, Catch, Status])
def test_default_config_is_valid(cls):
    assert cls.Config() is not None


def test_inject_describe_matches_its_schema_fields():
    props = Inject.describe()["config"]["properties"]
    assert set(props) == {"name", "payload", "topic", "repeat", "interval", "cron", "once", "test"}
    assert props["repeat"]["enum"] == ["none", "interval", "cron"]
    assert props["interval"]["minimum"] == 0.1


def test_catch_describe_overrides_inputs_to_zero_and_keeps_one_output():
    assert Catch.describe()["inputs"] == 0
    assert Catch.describe()["outputs"] == 1


def test_describe_uses_first_docstring_line_when_no_description():
    assert Inject.describe()["description"] == "Injects a message manually or on a schedule."


# ============================================================ 2. config validation


@pytest.mark.parametrize("interval", [0, -5, 0.05, 0.09])
def test_inject_rejects_interval_below_minimum(interval):
    with pytest.raises(ValidationError, match="interval"):
        Inject.Config.model_validate({"interval": interval})


def test_inject_accepts_interval_at_minimum_bound():
    assert Inject.Config.model_validate({"interval": 0.1}).interval == 0.1


@pytest.mark.parametrize("repeat", ["none", "interval", "cron"])
def test_inject_accepts_every_repeat_mode(repeat):
    assert Inject.Config.model_validate({"repeat": repeat}).repeat == repeat


@pytest.mark.parametrize("repeat", ["weekly", "INTERVAL", ""])
def test_inject_rejects_unknown_repeat_mode(repeat):
    with pytest.raises(ValidationError, match="repeat"):
        Inject.Config.model_validate({"repeat": repeat})


@pytest.mark.parametrize(
    ("cfg", "field"),
    [
        ({"payload": 5}, "payload"),
        ({"topic": 3}, "topic"),
        ({"once": "maybe"}, "once"),
        ({"interval": "fast"}, "interval"),
    ],
)
def test_inject_rejects_wrong_types(cfg, field):
    with pytest.raises(ValidationError, match=field):
        Inject.Config.model_validate(cfg)


def test_debug_rejects_non_boolean_active_and_non_string_output():
    with pytest.raises(ValidationError, match="active"):
        Debug.Config.model_validate({"active": "maybe"})
    with pytest.raises(ValidationError, match="output"):
        Debug.Config.model_validate({"output": 5})


def test_comment_text_must_be_a_string():
    with pytest.raises(ValidationError, match="text"):
        Comment.Config.model_validate({"text": 5})


@pytest.mark.parametrize("scope", ["all nodes", "selected nodes"])
def test_catch_accepts_both_scopes(scope):
    assert Catch.Config.model_validate({"scope": scope}).scope == scope


def test_catch_rejects_unknown_scope():
    with pytest.raises(ValidationError, match="scope"):
        Catch.Config.model_validate({"scope": "some nodes"})


def test_status_ignores_unknown_config_keys():
    # Status.Config uses extra="ignore", so stale keys from older flows do not break deploys.
    assert Status.Config.model_validate({"bogus": 1}).name == ""


# ============================================================ 3. Inject: happy path, every mode


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("42", 42),
        ("4.5", 4.5),
        ("true", True),
        ("false", False),
        ("null", None),
        ("[1, 2]", [1, 2]),
        ('{"a": {"b": 1}}', {"a": {"b": 1}}),
        ('"quoted"', "quoted"),
        ("hello", "hello"),
        ("", ""),
        (" 42 ", 42),
        ("héllo ✓", "héllo ✓"),
        ('{"a":', '{"a":'),
        ("Timestamp", "Timestamp"),
        ("timestamp ", "timestamp "),
    ],
)
async def test_inject_payload_parsing_returns_typed_value(raw, expected):
    h = NodeHarness(Inject, {"payload": raw})
    await h.node.trigger()
    payload = h.sent[0][1]["payload"]
    assert payload == expected
    assert type(payload) is type(expected)  # True must not pass for 1, etc.


def test_parse_value_timestamp_is_epoch_milliseconds():
    before = int(time.time() * 1000)
    ts = parse_value("timestamp")
    after = int(time.time() * 1000)
    assert isinstance(ts, int) and before <= ts <= after


async def test_inject_default_payload_is_a_timestamp():
    assert Inject.Config().payload == "timestamp"
    h = NodeHarness(Inject)
    before = int(time.time() * 1000)
    await h.node.trigger()
    after = int(time.time() * 1000)
    assert before <= h.sent[0][1]["payload"] <= after


async def test_manual_trigger_sends_topic_and_fresh_msgid():
    h = NodeHarness(Inject, {"payload": "1", "topic": "sensors/temp"})
    await h.node.trigger()
    await h.node.trigger()
    (out0, m0), (out1, m1) = h.sent
    assert out0 == out1 == 0
    assert m0["topic"] == m1["topic"] == "sensors/temp"
    assert re.fullmatch(r"[0-9a-f]{8}", m0["_msgid"])
    assert m0["_msgid"] != m1["_msgid"]


async def test_repeat_none_does_nothing_by_itself():
    h = NodeHarness(Inject, {"payload": "x"})
    await h.start()
    await h.wait(0.15)
    assert h.sent == []
    assert h.status is None
    await h.stop()


async def test_once_sends_exactly_one_message_shortly_after_start():
    h = NodeHarness(Inject, {"payload": "boot", "once": True})
    await h.start()
    assert h.sent == []
    await h.wait(0.2)
    assert payloads(h) == ["boot"]
    await h.wait(0.1)
    assert len(h.sent) == 1
    await h.stop()


async def test_interval_mode_fires_several_times_then_stops():
    # Config minimum is 0.1 s (see test_inject_rejects_interval_below_minimum), so 0.1 is used here.
    h = NodeHarness(Inject, {"payload": "tick", "repeat": "interval", "interval": 0.1})
    await h.start()
    await h.wait(0.35)
    await h.stop()
    fired = len(h.sent)
    assert 2 <= fired <= 5
    assert set(payloads(h)) == {"tick"}
    await h.wait(0.15)
    assert len(h.sent) == fired


async def test_interval_mode_shows_grey_status_with_period():
    h = NodeHarness(Inject, {"repeat": "interval", "interval": 0.1})
    await h.start()
    assert h.status == {"color": "grey", "text": "every 0.1s"}
    await h.wait(0.01)
    await h.stop()


class FakeClock:
    """Local time that starts at `start` and runs at real speed; CRON_TICK is shortened to match."""

    def __init__(self, monkeypatch, start: datetime) -> None:
        self.base = start
        self.t0 = time.monotonic()
        monkeypatch.setattr(common_mod, "local_now", self.now)
        monkeypatch.setattr(common_mod, "CRON_TICK", 0.02)

    def now(self) -> datetime:
        return self.base + timedelta(seconds=time.monotonic() - self.t0)

    def jump(self, seconds: float) -> None:
        self.base += timedelta(seconds=seconds)


async def test_cron_fires_at_the_next_matching_minute(monkeypatch):
    FakeClock(monkeypatch, datetime(2026, 12, 15, 7, 59, 59, 900_000))
    h = NodeHarness(Inject, {"repeat": "cron", "cron": "0 8 * * *", "payload": "tick", "topic": "t"})
    await h.start()
    assert h.status == {"color": "grey", "text": "next 08:00"}
    assert h.sent == []
    await h.wait(0.25)
    assert [(out, m["payload"], m["topic"]) for out, m in h.sent] == [(0, "tick", "t")]
    assert h.status == {"color": "grey", "text": "next Wed 08:00"}  # the next one: tomorrow
    await h.stop()


async def test_cron_fires_every_minute_and_each_message_is_new(monkeypatch):
    clock = FakeClock(monkeypatch, datetime(2026, 12, 15, 10, 0, 59, 950_000))
    h = NodeHarness(Inject, {"repeat": "cron", "cron": "* * * * *", "payload": '{"a": 1}'})
    await h.start()
    await h.wait(0.15)
    assert len(h.sent) == 1
    clock.jump(60)  # a minute later (as after a suspend): it catches up at the next tick
    await h.wait(0.15)
    assert len(h.sent) == 2
    first, second = (m for _, m in h.sent)
    assert first["_msgid"] != second["_msgid"] and first["payload"] == second["payload"] == {"a": 1}
    assert first["payload"] is not second["payload"]
    await h.stop()


async def test_cron_clock_going_back_does_not_fire_twice(monkeypatch):
    clock = FakeClock(monkeypatch, datetime(2026, 10, 25, 2, 29, 59, 950_000))
    h = NodeHarness(Inject, {"repeat": "cron", "cron": "30 2 * * *"})
    await h.start()
    await h.wait(0.15)
    assert len(h.sent) == 1
    clock.jump(-60)  # 02:30 comes again (daylight saving time ends)
    await h.wait(0.15)
    assert len(h.sent) == 1
    assert h.status["text"] == "next Mon 02:30"
    await h.stop()


async def test_cron_nothing_after_stop_and_restart_works(monkeypatch):
    FakeClock(monkeypatch, datetime(2026, 12, 15, 10, 0, 59, 900_000))
    h = NodeHarness(Inject, {"repeat": "cron", "cron": "* * * * *"})
    await h.start()
    await h.stop()
    await h.wait(0.2)
    assert h.sent == []
    FakeClock(monkeypatch, datetime(2026, 12, 15, 10, 1, 59, 950_000))
    await h.start()
    await h.wait(0.15)
    assert len(h.sent) == 1
    await h.stop()


async def test_cron_with_once_sends_at_start_too(monkeypatch):
    FakeClock(monkeypatch, datetime(2026, 12, 15, 10, 0, 0))
    h = NodeHarness(Inject, {"repeat": "cron", "cron": "@daily", "once": True})
    await h.start()
    assert h.status == {"color": "grey", "text": "next Wed 00:00"}
    await h.wait(0.2)
    assert len(h.sent) == 1
    await h.stop()


@pytest.mark.parametrize(
    ("at", "text"),
    [
        (datetime(2026, 12, 15, 23, 59), "23:59"),
        (datetime(2026, 12, 16, 8, 0), "Wed 08:00"),
        (datetime(2026, 12, 21, 8, 0), "Mon 08:00"),
        (datetime(2026, 12, 22, 8, 0), "22 Dec 08:00"),
        (datetime(2027, 1, 1, 0, 0), "1 Jan 2027 00:00"),
    ],
)
def test_cron_status_says_when(at, text):
    assert when(at, datetime(2026, 12, 15, 10, 0)) == text


@pytest.mark.parametrize("bad", ["", "nope", "60 * * * *", "0 0 30 2 *", "* * * *", "x" * 201])
def test_inject_refuses_a_bad_cron_when_it_is_used(bad):
    with pytest.raises(ValidationError, match="cron"):
        Inject.Config.model_validate({"repeat": "cron", "cron": bad})


@pytest.mark.parametrize("repeat", ["none", "interval"])
def test_inject_ignores_a_leftover_bad_cron_when_not_repeating_on_cron(repeat):
    assert Inject.Config.model_validate({"repeat": repeat, "cron": "nope"}).cron == "nope"


def test_inject_cron_default_and_field():
    props = Inject.describe()["config"]["properties"]
    assert props["cron"]["default"] == "0 8 * * *"
    assert props["cron"]["x-show-if"] == {"repeat": "cron"}
    assert Inject.Config.model_validate({"repeat": "cron"}).cron == "0 8 * * *"


async def test_inject_bad_cron_is_reported_at_deploy(rt):
    res = await rt.deploy(flow(nd("inj", "inject", repeat="cron", cron="0 0 31 4 *")))
    assert "never happens" in res.errors["inj"]
    assert rt.statuses["inj"]["color"] == "red"


async def test_inject_cron_in_a_runtime_reaches_debug(rt, monkeypatch):
    FakeClock(monkeypatch, datetime(2026, 12, 15, 10, 0, 59, 950_000))
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]], repeat="cron", cron="*/1 * * * *", payload="7"), nd("dbg", "debug")))
    await asyncio.sleep(0.2)
    assert [v.get("payload") if isinstance(v, dict) else v for v in debug_values(rt)] == [7]


# ============================================================ 4. Inject: input edge cases


async def test_inject_has_no_input_so_only_its_config_is_an_input():
    # Inject has no inputs (inputs=0); the edge cases that matter are the configured payload/topic.
    h = NodeHarness(Inject, {"payload": "", "topic": "héllo ✓"})
    await h.node.trigger()
    assert h.sent[0][1]["payload"] == "" and h.sent[0][1]["topic"] == "héllo ✓"


async def test_inject_nested_json_payload_is_a_fresh_object_each_time():
    h = NodeHarness(Inject, {"payload": '{"list": [1, {"x": 2}]}'})
    await h.node.trigger()
    await h.node.trigger()
    a, b = (m["payload"] for _, m in h.sent)
    assert a == b == {"list": [1, {"x": 2}]}
    assert a is not b  # parsed per message, so downstream mutation cannot leak across messages


# ============================================================ 5. Inject: message preservation


async def test_inject_always_sends_on_output_zero():
    h = NodeHarness(Inject, {"payload": "1"})
    await h.node.trigger()
    assert [out for out, _ in h.sent] == [0]


# ============================================================ 6. Inject: errors


async def test_inject_invalid_config_is_reported_at_deploy(rt):
    res = await rt.deploy(flow(nd("inj", "inject", interval=-5)))
    assert "inj" in res.errors
    assert "interval" in res.errors["inj"]
    assert rt.statuses["inj"]["color"] == "red"


async def test_unparseable_payload_is_sent_as_raw_string():
    # Unparseable payloads are not errors: they are sent as the raw string.
    h = NodeHarness(Inject, {"payload": "{not json"})
    await h.node.trigger()
    assert h.sent[0][1]["payload"] == "{not json"


# ============================================================ 7. Inject: status


async def test_inject_status_is_none_without_repeat():
    h = NodeHarness(Inject, {"payload": "1"})
    await h.start()
    assert h.status is None
    await h.stop()


# ============================================================ 8. Inject: lifecycle


async def test_stop_cancels_pending_once_before_it_fires():
    h = NodeHarness(Inject, {"payload": "boot", "once": True})
    await h.start()
    await h.wait(0.01)  # the timer task is running and sleeping when stop() arrives
    await h.stop()
    await h.wait(0.15)
    assert h.sent == []


async def test_stopping_right_after_start_leaves_no_unawaited_coroutine():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        h = NodeHarness(Inject, {"repeat": "interval", "interval": 0.1})
        await h.start()
        await h.stop()
        del h
        await asyncio.sleep(0.01)  # let the loop drop its handles, where the warning is emitted
        gc.collect()
    assert [w for w in caught if "never awaited" in str(w.message)] == []


async def test_start_stop_start_restarts_the_timer():
    h = NodeHarness(Inject, {"payload": "boot", "once": True})
    await h.start()
    await h.wait(0.15)
    await h.stop()
    await h.start()
    await h.wait(0.15)
    await h.stop()
    assert payloads(h) == ["boot", "boot"]


async def test_manual_trigger_still_works_after_restart():
    h = NodeHarness(Inject, {"payload": "m"})
    await h.start()
    await h.stop()
    await h.start()
    await h.node.trigger()
    assert payloads(h) == ["m"]
    await h.stop()


# ============================================================ 9. Inject: timing


async def test_interval_fires_are_spaced_and_ordered():
    h = NodeHarness(Inject, {"payload": "tick", "repeat": "interval", "interval": 0.1})
    stamps: list[float] = []
    original_route = h.rt.route

    async def stamped_route(node, msg, output):  # timestamp every emission as the runtime sees it
        stamps.append(time.monotonic())
        await original_route(node, msg, output)

    h.rt.route = stamped_route  # type: ignore[method-assign]
    await h.start()
    await h.wait(0.35)
    await h.stop()
    assert len(stamps) >= 2
    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert all(0.05 < g < 0.25 for g in gaps)


async def test_runtime_redeploy_stops_the_old_timer(rt):
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]], payload='"old"', repeat="interval", interval=0.1), nd("dbg", "debug")))
    await settle()
    await asyncio.sleep(0.15)
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]], payload='"new"', repeat="interval", interval=0.1), nd("dbg", "debug")))
    old_count = sum(1 for v in debug_values(rt) if v["payload"] == "old")
    await asyncio.sleep(0.25)
    assert sum(1 for v in debug_values(rt) if v["payload"] == "old") == old_count
    assert sum(1 for v in debug_values(rt) if v["payload"] == "new") >= 1


# ============================================================ 10. Inject: integration (real Runtime)


async def test_inject_button_sends_parsed_payload_to_debug(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["dbg"]], payload='{"temp": 21}', topic="home/temp"),
            nd("dbg", "debug"),
        )
    )
    assert rt.inject("inj")
    await settle()
    (entry,) = [e for e in rt.debug_log if e["kind"] == "debug"]
    assert entry["value"]["payload"] == {"temp": 21}
    assert entry["topic"] == "home/temp"


async def test_runtime_interval_inject_feeds_debug_and_clears_status_on_stop(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["dbg"]], payload='"tick"', repeat="interval", interval=0.1),
            nd("dbg", "debug"),
        )
    )
    assert rt.statuses["inj"] == {"color": "grey", "text": "every 0.1s"}
    await asyncio.sleep(0.25)
    assert len([v for v in debug_values(rt) if v["payload"] == "tick"]) >= 2
    await rt.stop()
    assert "inj" not in rt.statuses


async def test_runtime_stop_means_no_more_emissions(rt):
    await rt.deploy(
        flow(nd("inj", "inject", [["dbg"]], payload='"t"', repeat="interval", interval=0.1), nd("dbg", "debug"))
    )
    await rt.stop()
    count = len(rt.debug_log)
    await asyncio.sleep(0.2)
    assert len(rt.debug_log) == count


async def test_runtime_unknown_inject_id_returns_false(rt):
    await rt.deploy(flow(nd("inj", "inject", payload="1")))
    assert rt.inject("missing") is False


# ============================================================ Debug (runtime only)
# Debug calls runtime.debug(), which FakeRuntime lacks, so every test uses a real Runtime.


async def test_debug_logs_every_message_with_node_metadata(rt):
    await rt.deploy(flow(nd("d", "debug", name="Sensor")))
    rt.inject("d", {"_msgid": "abc12345", "topic": "t/1", "payload": 21, "extra": "x"})
    await settle()
    (entry,) = [e for e in rt.debug_log if e["kind"] == "debug"]
    assert entry["nodeId"] == "d"
    assert entry["nodeName"] == "Sensor"
    assert entry["nodeType"] == "debug"
    assert entry["tabId"] == "f1"
    assert entry["topic"] == "t/1"
    assert entry["output"] == 0
    assert entry["level"] == "info"
    assert entry["value"] == {"_msgid": "abc12345", "topic": "t/1", "payload": 21, "extra": "x"}


async def test_debug_never_sends_on_an_output(rt):
    # Debug has 0 outputs: nothing is routed and no status is set.
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"payload": 1})
    await settle()
    assert output_entries(rt, "d") == []
    assert "d" not in rt.statuses


async def test_inactive_debug_node_ignores_messages(rt):
    await rt.deploy(flow(nd("d", "debug", active=False)))
    rt.inject("d", {"payload": 1})
    await settle()
    assert debug_values(rt) == []
    assert error_entries(rt) == []


async def test_debug_active_flag_can_be_toggled_by_redeploy(rt):
    await rt.deploy(flow(nd("d", "debug", active=False)))
    rt.inject("d", {"payload": "lost"})
    await rt.deploy(flow(nd("d", "debug", active=True)))
    rt.inject("d", {"payload": "kept"})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["kept"]


@pytest.mark.parametrize(
    ("output", "expected"),
    [("msg.payload", "21"), ("msg", "{'payload': 21}")],
)
async def test_console_option_logs_payload_or_whole_message(rt, caplog, output, expected):
    caplog.set_level(logging.INFO, logger="wirefly.debug")
    await rt.deploy(flow(nd("d", "debug", console=True, output=output)))
    rt.inject("d", {"payload": 21})
    await settle()
    lines = [r.getMessage() for r in caplog.records if r.name == "wirefly.debug.d"]
    assert lines == [expected]


async def test_console_disabled_by_default_logs_nothing(rt, caplog):
    caplog.set_level(logging.INFO, logger="wirefly.debug")
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"payload": 21})
    await settle()
    assert [r for r in caplog.records if r.name == "wirefly.debug.d"] == []


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        ({"payload": None}, {"payload": None}),
        ({"payload": ""}, {"payload": ""}),
        ({"payload": "héllo ✓ 日本"}, {"payload": "héllo ✓ 日本"}),
        ({"payload": b"\x00\x01abc"}, {"payload": {"$bytes": base64.b64encode(b"\x00\x01abc").decode(), "size": 5}}),
        ({"payload": {"a": [1, {"b": 2}]}}, {"payload": {"a": [1, {"b": 2}]}}),
        ({"topic": "only-topic"}, {"topic": "only-topic"}),
        ({}, {}),
    ],
)
async def test_debug_renders_edge_case_messages(rt, msg, expected):
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", msg)
    await settle()
    assert debug_values(rt) == [expected]


async def test_debug_repr_of_unknown_objects(rt):
    class Weird:
        def __repr__(self) -> str:
            return "<Weird>"

    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"payload": Weird()})
    await settle()
    assert debug_values(rt) == [{"payload": "<Weird>"}]


async def test_debug_stop_then_redeploy_works_again(rt):
    await rt.deploy(flow(nd("d", "debug")))
    await rt.stop()
    assert rt.inject("d", {"payload": 1}) is False
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"payload": 2})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == [2]


async def test_debug_entry_carries_topic_and_message_id_when_present(rt):
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"_msgid": "deadbeef", "topic": "a/b", "payload": 1})
    await settle()
    (entry,) = [e for e in rt.debug_log if e["kind"] == "debug"]
    assert entry["value"]["_msgid"] == "deadbeef"
    assert entry["topic"] == "a/b"


async def test_debug_non_string_topic_is_not_copied_to_entry(rt):
    await rt.deploy(flow(nd("d", "debug")))
    rt.inject("d", {"topic": 7, "payload": 1})
    await settle()
    (entry,) = [e for e in rt.debug_log if e["kind"] == "debug"]
    assert entry["topic"] is None


# ============================================================ Comment


def test_comment_text_default_is_empty():
    assert Comment.Config().text == ""


@pytest.mark.parametrize("text", ["", "a note", "multi\nline ✓ 日本"])
def test_comment_accepts_any_text(text):
    assert Comment.Config.model_validate({"text": text}).text == text


async def test_comment_does_nothing_when_fed_a_message_directly():
    h = NodeHarness(Comment, {"text": "note"})
    await h.start()
    await h.input({"payload": 1})
    assert h.sent == []


async def test_comment_has_no_worker_so_wired_messages_are_never_processed(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["c"]], payload="1"),
            nd("c", "comment", text="hi"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert output_entries(rt, "c") == []
    assert debug_values(rt) == []
    assert "c" not in rt.statuses


async def test_comment_starts_and_stops_cleanly_on_redeploy(rt):
    await rt.deploy(flow(nd("c", "comment", text="one")))
    res = await rt.deploy(flow(nd("c", "comment", text="two")))
    assert res.stopped == 1 and res.started == 1 and res.errors == {}
    await rt.stop()
    assert rt.nodes == {}


# ============================================================ Catch (runtime only)


async def test_catch_receives_error_with_source_and_original_message(rt):
    code = 'def on_message(msg, send):\n    raise ValueError("boom")\n'
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=code),
            nd("c", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    (caught,) = debug_values(rt)
    assert caught["error"]["message"] == "ValueError: boom"
    assert caught["error"]["source"] == {"id": "fn", "type": "function", "name": "Function"}


async def test_catch_error_source_uses_custom_node_name(rt):
    code = 'def on_message(msg, send):\n    raise ValueError("x")\n'
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=code, name="Parser"),
            nd("c", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert debug_values(rt)[0]["error"]["source"]["name"] == "Parser"


async def test_catch_keeps_topic_msgid_and_extra_keys_of_failing_message(rt):
    code = 'def on_message(msg, send):\n    raise RuntimeError("bad")\n'
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]], payload="1", topic="t/9"),
            nd("fn", "function", [[]], code=code),
            nd("c", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    inj_msgid = output_entries(rt, "inj")[0]["value"]["_msgid"]
    (caught,) = debug_values(rt)
    assert caught["topic"] == "t/9"
    assert caught["_msgid"] == inj_msgid
    assert caught["payload"] == 1


async def test_catch_gets_error_without_message_when_start_fails(rt):
    # on_start errors have no message: the catch still gets an error with a msgid, but no payload.
    code = 'def on_start():\n    raise RuntimeError("no db")\n\ndef on_message(msg, send):\n    pass\n'
    await rt.deploy(
        flow(
            nd("c", "catch", [["dbg"]]),  # listed first so it is running when fn fails to start
            nd("fn", "function", [[]], code=code),
            nd("dbg", "debug"),
        )
    )
    await settle()
    (caught,) = debug_values(rt)
    assert caught["error"]["message"] == "RuntimeError: no db"
    assert caught["error"]["source"]["id"] == "fn"
    assert "payload" not in caught


async def test_catch_only_receives_errors_of_its_own_flow(rt):
    fail = 'def on_message(msg, send):\n    raise ValueError("f2 only")\n'
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="one",
                nodes=[nd("c1", "catch", [["dbg1"]], flow_id="f1"), nd("dbg1", "debug", flow_id="f1")],
            ),
            FlowDef(
                id="f2",
                label="two",
                nodes=[
                    nd("inj2", "inject", [["fn2"]], flow_id="f2"),
                    nd("fn2", "function", [["c2"]], flow_id="f2", code=fail),
                    nd("c2", "catch", [["dbg2"]], flow_id="f2"),
                    nd("dbg2", "debug", flow_id="f2"),
                ],
            ),
        ]
    )
    rt.inject("inj2")
    await settle()
    assert output_entries(rt, "c1") == []
    assert [e["nodeId"] for e in rt.debug_log if e["kind"] == "debug"] == ["dbg2"]


async def test_every_catch_in_the_flow_receives_the_error(rt):
    fail = 'def on_message(msg, send):\n    raise ValueError("twice")\n'
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=fail),
            nd("c1", "catch", [["d1"]]),
            nd("c2", "catch", [["d2"]]),
            nd("d1", "debug"),
            nd("d2", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    by_node = {e["nodeId"]: e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "debug"}
    assert by_node == {"d1": "ValueError: twice", "d2": "ValueError: twice"}


async def test_catch_does_not_fire_without_errors(rt):
    await rt.deploy(flow(nd("c", "catch", [["dbg"]]), nd("dbg", "debug")))
    await settle()
    assert debug_values(rt) == []
    assert output_entries(rt, "c") == []


async def test_catch_sets_no_status_of_its_own(rt):
    fail = 'def on_message(msg, send):\n    raise ValueError("x")\n'
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=fail),
            nd("c", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert "c" not in rt.statuses


async def test_removing_catch_stops_delivery_and_readding_restores_it(rt):
    fail = 'def on_message(msg, send):\n    raise ValueError("x")\n'
    nodes_with_catch = [
        nd("inj", "inject", [["fn"]]),
        nd("fn", "function", [[]], code=fail),
        nd("c", "catch", [["dbg"]]),
        nd("dbg", "debug"),
    ]
    await rt.deploy(flow(*nodes_with_catch))
    rt.inject("inj")
    await settle()
    await rt.deploy(flow(nodes_with_catch[0], nodes_with_catch[1]))
    rt.inject("inj")
    await settle()
    assert len(debug_values(rt)) == 1
    await rt.deploy(flow(*nodes_with_catch))
    rt.inject("inj")
    await settle()
    assert len(debug_values(rt)) == 2


async def test_catch_scope_selected_nodes_is_accepted_at_runtime(rt):
    # Deploy-level validity only; the routing semantics of the scope are covered by the
    # "Catch & Status: scope selected nodes" section below.
    fail = 'def on_message(msg, send):\n    raise ValueError("x")\n'
    res = await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=fail),
            nd("c", "catch", [["dbg"]], scope="selected nodes"),
            nd("dbg", "debug"),
        )
    )
    assert res.errors == {}


# ============================================================ Status (runtime only)


async def test_status_node_forwards_status_with_source_info(rt):
    code = 'def on_message(msg, send):\n    node.status("blue", "working " + str(msg["payload"]))\n    return msg\n'
    await rt.deploy(
        flow(
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
            nd("fn", "function", [[]], code=code, name="Doubler"),
            nd("inj", "inject", [["fn"]], payload="1"),
        )
    )
    rt.inject("inj")
    await settle()
    (entry,) = [v for v in debug_values(rt)]
    assert entry["payload"] == "working 1"
    assert entry["status"] == {
        "color": "blue",
        "text": "working 1",
        "source": {"id": "fn", "type": "function", "name": "Doubler"},
    }
    assert "_msgid" in entry


async def test_status_node_receives_one_message_per_distinct_change_in_order(rt):
    code = (
        "async def on_message(msg, send):\n"
        "    node.status('yellow', 'step ' + str(msg['payload']))\n"
        "    await send(msg)\n"
    )
    await rt.deploy(
        flow(
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
            nd("fn", "function", [[]], code=code),
        )
    )
    for i in range(3):
        rt.inject("fn", {"_msgid": f"0000000{i}", "topic": "", "payload": i})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["step 0", "step 1", "step 2"]


async def test_identical_repeated_status_is_reported_once(rt):
    code = "def on_message(msg, send):\n    node.status('green', 'ok')\n"
    await rt.deploy(
        flow(
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
            nd("fn", "function", code=code),
        )
    )
    rt.inject("fn", {"payload": 1})
    rt.inject("fn", {"payload": 2})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["ok"]


async def test_status_node_ignores_statuses_of_other_flows(rt):
    code = "def on_message(msg, send):\n    node.status('red', 'far away')\n"
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="one",
                nodes=[nd("st", "status", [["dbg"]], flow_id="f1"), nd("dbg", "debug", flow_id="f1")],
            ),
            FlowDef(
                id="f2",
                label="two",
                nodes=[nd("fn2", "function", code=code, flow_id="f2")],
            ),
        ]
    )
    rt.inject("fn2", {"payload": 1})
    await settle()
    assert debug_values(rt) == []
    assert rt.statuses["fn2"] == {"color": "red", "text": "far away"}


async def test_status_with_empty_text_has_empty_payload(rt):
    code = "def on_message(msg, send):\n    node.status('grey')\n"
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug"), nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": 1})
    await settle()
    (entry,) = debug_values(rt)
    assert entry["payload"] == "" and entry["status"]["color"] == "grey"


async def test_status_with_unicode_text_round_trips(rt):
    code = "def on_message(msg, send):\n    node.status('green', 'ça marche ✓')\n"
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug"), nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": 1})
    await settle()
    assert debug_values(rt)[0]["payload"] == "ça marche ✓"


async def test_clear_status_removes_the_node_status(rt):
    code = (
        "def on_message(msg, send):\n"
        "    if msg['payload'] == 'set':\n"
        "        node.status('red', 'x')\n"
        "    else:\n"
        "        node.clear_status()\n"
    )
    await rt.deploy(flow(nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": "set"})
    await settle()
    assert rt.statuses["fn"]["color"] == "red"
    rt.inject("fn", {"payload": "clear"})
    await settle()
    assert "fn" not in rt.statuses


async def test_status_node_stops_receiving_after_it_is_removed(rt):
    code = "def on_message(msg, send):\n    node.status('blue', msg['payload'])\n"
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug"), nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": "one"})
    await settle()
    await rt.deploy(flow(nd("dbg", "debug"), nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": "two"})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["one"]


async def test_status_node_deployed_before_source_gets_initial_status(rt):
    # Node start order is the flow order, so a status node listed before the emitter sees its on_start status.
    await rt.deploy(
        flow(
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
            nd("inj", "inject", repeat="interval", interval=0.1),
        )
    )
    await settle()
    assert "every 0.1s" in [v["payload"] for v in debug_values(rt)]


async def test_status_node_deployed_after_source_still_gets_initial_status(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", repeat="interval", interval=0.1),
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    await settle()
    assert "every 0.1s" in [v["payload"] for v in debug_values(rt)]


async def test_status_node_has_no_status_of_its_own(rt):
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug")))
    await settle()
    assert "st" not in rt.statuses


async def test_status_node_stop_then_start_works_again(rt):
    code = "def on_message(msg, send):\n    node.status('blue', msg['payload'])\n"
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug"), nd("fn", "function", code=code)))
    await rt.stop()
    await rt.deploy(flow(nd("st", "status", [["dbg"]]), nd("dbg", "debug"), nd("fn", "function", code=code)))
    rt.inject("fn", {"payload": "back"})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["back"]


# ============================================================ Catch & Status: scope "selected nodes"
# Catch and Status watch "all nodes" or only the ids listed in `nodes` (node_list_field).
# The routing lives in Runtime.report_error, Runtime.set_status and the status replay in Runtime.deploy.


def fail_with(text: str) -> str:
    return f'def on_message(msg, send):\n    raise ValueError("{text}")\n'


def status_on_message(color: str, text: str) -> str:
    return f"def on_message(msg, send):\n    node.status({color!r}, {text!r})\n"


def status_on_start(color: str, text: str) -> str:
    return f"def on_start():\n    node.status({color!r}, {text!r})\n\ndef on_message(msg, send):\n    pass\n"


def caught_sources(rt: Runtime) -> list[str]:
    return [v["error"]["source"]["id"] for v in debug_values(rt)]


def status_sources(rt: Runtime) -> list[str]:
    return [v["status"]["source"]["id"] for v in debug_values(rt)]


async def test_catch_selected_nodes_receives_only_the_listed_sources(rt):
    await rt.deploy(
        flow(
            nd("fa", "function", code=fail_with("a")),
            nd("fb", "function", code=fail_with("b")),
            nd("fc", "function", code=fail_with("c")),
            nd("c", "catch", [["dbg"]], scope="selected nodes", nodes=["fa", "fb"]),
            nd("dbg", "debug"),
        )
    )
    for node_id in ["fa", "fb", "fc"]:
        rt.inject(node_id, {"payload": 1})
    await settle()
    assert sorted(caught_sources(rt)) == ["fa", "fb"]
    assert len(error_entries(rt)) == 3  # the errors happened; only the routing was restricted


async def test_catch_all_nodes_ignores_the_list(rt):
    await rt.deploy(
        flow(
            nd("fa", "function", code=fail_with("a")),
            nd("fb", "function", code=fail_with("b")),
            nd("c", "catch", [["dbg"]], scope="all nodes", nodes=["fa"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("fa", {"payload": 1})
    rt.inject("fb", {"payload": 1})
    await settle()
    assert sorted(caught_sources(rt)) == ["fa", "fb"]


async def test_catch_selected_nodes_with_an_empty_list_receives_nothing(rt):
    await rt.deploy(
        flow(
            nd("fa", "function", code=fail_with("a")),
            nd("c", "catch", [["dbg"]], scope="selected nodes", nodes=[]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("fa", {"payload": 1})
    await settle()
    assert debug_values(rt) == []
    assert len(error_entries(rt)) == 1


async def test_catch_selected_nodes_never_receives_errors_of_another_flow(rt):
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="one",
                nodes=[
                    nd("c1", "catch", [["dbg1"]], flow_id="f1", scope="selected nodes", nodes=["fn2"]),
                    nd("dbg1", "debug", flow_id="f1"),
                ],
            ),
            FlowDef(id="f2", label="two", nodes=[nd("fn2", "function", code=fail_with("far"), flow_id="f2")]),
        ]
    )
    rt.inject("fn2", {"payload": 1})
    await settle()
    assert output_entries(rt, "c1") == []
    assert debug_values(rt) == []
    assert len(error_entries(rt)) == 1


async def test_status_selected_nodes_receives_only_the_listed_sources(rt):
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_message("blue", "a")),
            nd("sb", "function", code=status_on_message("red", "b")),
            nd("st", "status", [["dbg"]], scope="selected nodes", nodes=["sa"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("sa", {"payload": 1})
    rt.inject("sb", {"payload": 1})
    await settle()
    assert status_sources(rt) == ["sa"]
    assert rt.statuses["sb"] == {"color": "red", "text": "b"}  # the status itself still exists


async def test_status_all_nodes_ignores_the_list(rt):
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_message("blue", "a")),
            nd("sb", "function", code=status_on_message("red", "b")),
            nd("st", "status", [["dbg"]], scope="all nodes", nodes=["sa"]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("sa", {"payload": 1})
    rt.inject("sb", {"payload": 1})
    await settle()
    assert sorted(status_sources(rt)) == ["sa", "sb"]


async def test_status_selected_nodes_with_an_empty_list_receives_nothing(rt):
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_message("blue", "a")),
            nd("st", "status", [["dbg"]], scope="selected nodes", nodes=[]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("sa", {"payload": 1})
    await settle()
    assert debug_values(rt) == []
    assert rt.statuses["sa"] == {"color": "blue", "text": "a"}


async def test_status_selected_nodes_never_receives_statuses_of_another_flow(rt):
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="one",
                nodes=[
                    nd("st", "status", [["dbg"]], flow_id="f1", scope="selected nodes", nodes=["fn2"]),
                    nd("dbg", "debug", flow_id="f1"),
                ],
            ),
            FlowDef(
                id="f2",
                label="two",
                nodes=[nd("fn2", "function", code=status_on_message("red", "far"), flow_id="f2")],
            ),
        ]
    )
    rt.inject("fn2", {"payload": 1})
    await settle()
    assert debug_values(rt) == []
    assert rt.statuses["fn2"] == {"color": "red", "text": "far"}


async def test_status_replay_on_deploy_respects_selected_nodes(rt):
    # The sources set their status in on_start, before the Status node exists: the replay must
    # deliver only the statuses of the listed nodes.
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_start("green", "A up")),
            nd("sb", "function", code=status_on_start("red", "B down")),
            nd("st", "status", [["dbg"]], scope="selected nodes", nodes=["sb"]),
            nd("dbg", "debug"),
        )
    )
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["B down"]


async def test_status_replay_on_deploy_with_all_nodes_gets_every_status(rt):
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_start("green", "A up")),
            nd("sb", "function", code=status_on_start("red", "B down")),
            nd("st", "status", [["dbg"]], scope="all nodes", nodes=[]),
            nd("dbg", "debug"),
        )
    )
    await settle()
    assert sorted(v["payload"] for v in debug_values(rt)) == ["A up", "B down"]


async def test_status_replay_on_deploy_with_an_empty_selection_gets_nothing(rt):
    await rt.deploy(
        flow(
            nd("sa", "function", code=status_on_start("green", "A up")),
            nd("st", "status", [["dbg"]], scope="selected nodes", nodes=[]),
            nd("dbg", "debug"),
        )
    )
    await settle()
    assert debug_values(rt) == []


async def test_status_node_listed_after_its_source_gets_each_initial_status_once(rt):
    await rt.deploy(
        flow(
            nd("fn", "function", code=status_on_start("green", "up")),
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["up"]


async def test_status_node_listed_before_its_source_gets_each_initial_status_once(rt):
    await rt.deploy(
        flow(
            nd("st", "status", [["dbg"]]),
            nd("dbg", "debug"),
            nd("fn", "function", code=status_on_start("green", "up")),
        )
    )
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["up"]


# ---- watches(): the predicate the runtime uses


@pytest.mark.parametrize("cls", [Catch, Status])
def test_watches_everything_in_all_nodes_scope(cls):
    node = NodeHarness(cls).node  # default scope
    assert node.watches("anything") and node.watches("another")
    listed = NodeHarness(cls, {"scope": "all nodes", "nodes": ["a"]}).node
    assert listed.watches("zzz")


@pytest.mark.parametrize("cls", [Catch, Status])
def test_watches_only_listed_nodes_in_selected_scope(cls):
    node = NodeHarness(cls, {"scope": "selected nodes", "nodes": ["a", "b"]}).node
    assert node.watches("a") and node.watches("b")
    assert not node.watches("c")


@pytest.mark.parametrize("cls", [Catch, Status])
def test_selected_scope_with_an_empty_list_watches_nothing(cls):
    node = NodeHarness(cls, {"scope": "selected nodes"}).node
    assert not node.watches("a")


# ---- schema and config


@pytest.mark.parametrize("cls", [Catch, Status])
def test_scope_is_an_enum_defaulting_to_all_nodes(cls):
    prop = cls.describe()["config"]["properties"]["scope"]
    assert prop["enum"] == ["all nodes", "selected nodes"]
    assert prop["default"] == "all nodes"


@pytest.mark.parametrize(("cls", "title"), [(Catch, "Catch errors from"), (Status, "Report status of")])
def test_nodes_field_is_a_node_list_shown_only_for_selected_scope(cls, title):
    prop = cls.describe()["config"]["properties"]["nodes"]
    assert prop == {
        "type": "array",
        "items": {"type": "string"},
        "title": title,
        "default": [],
        "format": "node-list",
        "x-show-if": {"scope": "selected nodes"},
    }


@pytest.mark.parametrize("cls", [Catch, Status])
def test_nodes_defaults_to_an_empty_list_and_is_not_shared_between_configs(cls):
    assert cls.Config().nodes == []
    assert cls.Config().nodes is not cls.Config().nodes


@pytest.mark.parametrize("cls", [Catch, Status])
def test_nodes_must_be_a_list_of_strings(cls):
    with pytest.raises(ValidationError, match="nodes"):
        cls.Config.model_validate({"nodes": "fa"})
    with pytest.raises(ValidationError, match="nodes"):
        cls.Config.model_validate({"nodes": [1]})


@pytest.mark.parametrize("cls", [Catch, Status])
def test_scope_and_nodes_are_accepted_together(cls):
    cfg = cls.Config.model_validate({"scope": "selected nodes", "nodes": ["fa", "fb"]})
    assert (cfg.scope, cfg.nodes) == ("selected nodes", ["fa", "fb"])


# ---- show_if / node_list_field helpers (schema output)


def test_show_if_wraps_the_conditions_under_x_show_if():
    assert show_if(scope="selected nodes") == {"x-show-if": {"scope": "selected nodes"}}
    assert show_if(mode=["a", "b"]) == {"x-show-if": {"mode": ["a", "b"]}}
    assert show_if() == {"x-show-if": {}}


class _Picker(BaseModel):
    plain: list[str] = node_list_field()
    scoped: list[str] = node_list_field("Pick", scope="selected nodes")


def test_node_list_field_without_conditions_has_no_x_show_if():
    prop = _Picker.model_json_schema()["properties"]["plain"]
    assert prop == {"type": "array", "items": {"type": "string"}, "title": "Nodes", "default": [], "format": "node-list"}


def test_node_list_field_with_conditions_adds_x_show_if_and_title():
    prop = _Picker.model_json_schema()["properties"]["scoped"]
    assert prop["title"] == "Pick"
    assert prop["format"] == "node-list"
    assert prop["x-show-if"] == {"scope": "selected nodes"}


def test_node_list_field_copies_its_default_for_every_instance():
    a, b = _Picker(), _Picker()
    a.plain.append("x")
    assert b.plain == []


def test_show_if_merges_with_other_schema_extras():
    class Mergeable(BaseModel):
        x: str = Field(default="", json_schema_extra={**show_if(mode=["a", "b"]), "format": "textarea"})

    prop = Mergeable.model_json_schema()["properties"]["x"]
    assert prop["x-show-if"] == {"mode": ["a", "b"]}
    assert prop["format"] == "textarea"


def test_inject_interval_is_shown_only_when_repeating_on_an_interval():
    props = Inject.describe()["config"]["properties"]
    assert props["interval"]["x-show-if"] == {"repeat": "interval"}
    assert all("x-show-if" not in props[f] for f in ["payload", "topic", "repeat", "once"])


def test_change_search_is_shown_only_for_the_change_action():
    props = Change.describe()["config"]["properties"]
    assert props["search"]["x-show-if"] == {"action": "change"}
    assert all("x-show-if" not in props[f] for f in ["action", "property", "to"])
