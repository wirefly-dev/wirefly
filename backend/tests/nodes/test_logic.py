"""Tests for the logic nodes: Switch, Change, Range, Delay, Trigger and Filter.

Organised by the checklist of tests/README.md (1 metadata … 10 integration).
Checklist items that do not apply to a node are explained in a comment.
"""

import asyncio
import gc
import re
import time
import warnings

import pytest
import regex
from pydantic import ValidationError

from wirefly.nodes.logic import NODES, Change, Delay, Filter, Range, Switch, Trigger
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import FakeRuntime, NodeHarness

REG = default_registry()
RANGE_01 = {"from_min": 0, "from_max": 10, "to_min": 0, "to_max": 100}


# ----------------------------------------------------------------- helpers


def payloads(h: NodeHarness) -> list:
    return [msg["payload"] for _, msg in h.sent]


def outputs(h: NodeHarness) -> list[int]:
    return [out for out, _ in h.sent]


def assert_schema_complete(cls) -> None:
    """Every config field has a title and a default (the editor form relies on both)."""
    props = cls.describe()["config"]["properties"]
    assert props, f"{cls.type} has no config fields"
    for name, prop in props.items():
        assert prop.get("title"), f"{cls.type}.{name} has no title"
        assert "default" in prop, f"{cls.type}.{name} has no default"


def record_statuses(h: NodeHarness) -> list[str | None]:
    """Log every status text the node sets (None means cleared), in order."""
    history: list[str | None] = []
    original = h.rt.set_status

    def spy(node_id: str, status: dict[str, str] | None) -> None:
        history.append(status["text"] if status else None)
        original(node_id, status)

    h.rt.set_status = spy  # type: ignore[method-assign]
    return history


async def wait_until(pred, timeout: float = 1.0) -> None:
    """Poll until pred() is true; returns as soon as it is, so the happy path stays fast."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


# =================================================================== Switch
# ---------------------------------------------------------- 1. metadata & schema


def test_switch_metadata_declares_two_outputs_with_labels():
    d = Switch.describe()
    assert d["type"] == "switch"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 2)
    assert d["outputLabels"] == ["match", "otherwise"]
    assert d["label"] and d["description"]


def test_switch_schema_and_defaults():
    assert_schema_complete(Switch)
    cfg = Switch.Config()
    assert (cfg.property, cfg.operator, cfg.value, cfg.otherwise) == ("msg.payload", ">", "24", True)


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("operator", ["~", "=>", "gt", "", "Contains", "EQ"])
def test_switch_rejects_unknown_operator(operator):
    with pytest.raises(ValidationError):
        Switch.Config.model_validate({"operator": operator})


@pytest.mark.parametrize("value", [[1], {"a": 1}, True, None])
def test_switch_rejects_wrong_type_for_value(value):
    with pytest.raises(ValidationError):
        Switch.Config.model_validate({"value": value})


@pytest.mark.parametrize(
    "raw, expected",
    [(24, "24"), (2.5, "2.5"), (-3, "-3"), ("", ""), ("abc", "abc")],
)
def test_switch_value_is_text_numbers_are_coerced(raw, expected):
    assert Switch.Config.model_validate({"value": raw}).value == expected


def test_switch_rejects_non_boolean_otherwise_and_accepts_yes_no_words():
    with pytest.raises(ValidationError):
        Switch.Config.model_validate({"otherwise": "maybe"})
    assert Switch.Config.model_validate({"otherwise": "no"}).otherwise is False


def test_switch_ignores_unknown_config_keys():
    assert Switch.Config.model_validate({"bogus": 1}).operator == ">"


# ---------------------------------------------------------- 3. happy path, every operator

# Numeric vs text: both sides are compared as numbers when both convert, otherwise as text.
@pytest.mark.parametrize(
    "operator, rule, payload, matches",
    [
        (">", "24", 30, True),
        (">", "24", "30", True),  # numeric string compared as a number
        (">", "24", "9", False),  # "9" > "24" would be True as text, False as numbers
        (">", "24", 24, False),
        (">=", "24", 24, True),
        (">=", "24", "24.0", True),
        ("<", "24", "9", True),
        ("<", "24", 24, False),
        ("<=", "24", 24.0, True),
        ("<=", "24", 25, False),
        ("<", "24", "hot", False),  # non-numeric never matches an ordering rule
        (">", "24", "", False),
        ("==", "24", "24.0", True),
        ("==", "24", 24, True),
        ("==", "24", "abc", False),
        ("==", "abc", "abc", True),  # text equality when not numeric
        ("==", "abc", "ABC", False),
        ("==", "", "", True),
        ("!=", "24", 24, False),
        ("!=", "24", "24.0", False),
        ("!=", "24", "abc", True),
        ("contains", "temp", "temperature", True),
        ("contains", "34", 12345, True),  # numbers compared as text
        ("contains", "Temp", "temperature", False),  # case sensitive
        ("contains", "é", "café", True),  # unicode
        ("regex", r"^\d+$", "123", True),
        ("regex", r"^\d+$", "12a", False),
        ("regex", r"^\d+$", 42, True),
        ("regex", "^hot", "hot water", True),
        ("regex", "^cold", "hot water", False),
    ],
    ids=lambda v: repr(v),
)
async def test_switch_rule_matches_payload(operator, rule, payload, matches):
    h = NodeHarness(Switch, {"operator": operator, "value": rule})
    await h.input({"payload": payload})
    assert outputs(h) == ([0] if matches else [1])


async def test_switch_routes_match_to_output_0_and_other_to_output_1():
    h = NodeHarness(Switch, {"operator": ">", "value": 24})
    await h.input({"payload": 30})
    await h.input({"payload": 10})
    assert [out for out, _ in h.sent] == [0, 1]
    assert h.node.config.value == "24"


async def test_switch_drops_non_matching_when_otherwise_is_disabled():
    h = NodeHarness(Switch, {"operator": ">", "value": "24", "otherwise": False})
    await h.input({"payload": 10})
    assert h.sent == []


async def test_switch_otherwise_disabled_still_sends_matches_to_output_0():
    h = NodeHarness(Switch, {"operator": ">", "value": "24", "otherwise": False})
    await h.input({"payload": 30})
    await h.input({"payload": 10})
    assert outputs(h) == [0]


async def test_switch_numeric_rule_never_matches_non_numeric_payload():
    h = NodeHarness(Switch, {"operator": ">", "value": "24"})
    await h.input({"payload": "hot"})
    assert [out for out, _ in h.sent] == [1]


async def test_switch_equality_is_numeric_when_both_sides_convert():
    h = NodeHarness(Switch, {"operator": "==", "value": "24"})
    await h.input({"payload": "24.0"})
    await h.input({"payload": "abc"})
    assert [out for out, _ in h.sent] == [0, 1]


async def test_switch_contains_and_regex_use_string_values():
    contains = NodeHarness(Switch, {"operator": "contains", "value": "temp", "property": "msg.data.label"})
    await contains.input({"data": {"label": "temperature"}})
    assert [out for out, _ in contains.sent] == [0]

    regex = NodeHarness(Switch, {"operator": "regex", "value": r"^\d+$"})
    await regex.input({"payload": "123"})
    await regex.input({"payload": "12a"})
    assert [out for out, _ in regex.sent] == [0, 1]


@pytest.mark.parametrize("prop", ["msg.a.b", "a.b"])
async def test_switch_reads_nested_property_paths(prop):
    h = NodeHarness(Switch, {"property": prop, "operator": "==", "value": "x"})
    await h.input({"a": {"b": "x"}})  # match
    await h.input({"a": {"b": "y"}})  # different value
    await h.input({"a": "x"})  # a is not an object: path missing
    await h.input({})  # path missing entirely
    assert outputs(h) == [0, 1, 1, 1]


async def test_switch_nested_path_with_numeric_compare():
    h = NodeHarness(Switch, {"property": "msg.sensor.temp.c", "operator": ">", "value": "30"})
    await h.input({"sensor": {"temp": {"c": "31.5"}}})
    assert outputs(h) == [0]


# ---------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize(
    "msg",
    [
        {},  # missing payload
        {"payload": None},
        {"payload": ""},
        {"payload": b"\xff\x00"},  # binary bytes are not numbers
        {"payload": [30]},
        {"payload": {"v": 30}},
    ],
    ids=["missing", "none", "empty", "binary-bytes", "list", "dict"],
)
async def test_switch_non_numeric_inputs_take_otherwise_without_crashing(msg):
    h = NodeHarness(Switch, {"operator": ">", "value": "24"})
    await h.input(msg)
    assert outputs(h) == [1]


async def test_switch_reads_ascii_bytes_as_numbers_like_mqtt_payloads():
    # float() accepts ASCII bytes, so a raw MQTT payload b"30" compares as 30.
    h = NodeHarness(Switch, {"operator": ">", "value": "24"})
    await h.input({"payload": b"30"})
    assert outputs(h) == [0]


async def test_switch_handles_unicode_payload_in_regex():
    h = NodeHarness(Switch, {"operator": "regex", "value": r"^\w+$"})
    await h.input({"payload": "naïve"})
    assert outputs(h) == [0]


async def test_switch_none_value_does_not_match_text_rules():
    h = NodeHarness(Switch, {"operator": "contains", "value": "one"})
    await h.input({"payload": None})
    assert outputs(h) == [1]


async def test_switch_equality_matches_nan_text_literally():
    h = NodeHarness(Switch, {"operator": "==", "value": "nan"})
    await h.input({"payload": "nan"})
    assert outputs(h) == [0]


# ---------------------------------------------- 5. message preservation


async def test_switch_preserves_msgid_topic_and_extra_keys_on_each_output():
    h = NodeHarness(Switch, {"operator": ">", "value": "24"})
    hi = {"_msgid": "m1", "topic": "t", "payload": 30, "extra": {"k": 1}}
    lo = {"_msgid": "m2", "topic": "t", "payload": 1, "extra": {"k": 2}}
    await h.input(hi)
    await h.input(lo)
    assert h.sent == [(0, hi), (1, lo)]


# ---------------------------------------------------- 6. errors


async def test_switch_invalid_regex_raises_a_regex_error_at_message_time():
    # Built without validation on purpose: exercises the message-time failure path.
    cfg = Switch.Config.model_construct(property="msg.payload", operator="regex", value="[", otherwise=True)
    node = Switch("n1", cfg, FakeRuntime(), "f1")  # type: ignore[arg-type]
    with pytest.raises(regex.error):
        await node.on_message({"payload": "x"}, node.send)


def test_switch_config_rejects_invalid_regex():
    with pytest.raises(ValidationError):
        Switch.Config.model_validate({"operator": "regex", "value": "["})


# ---------------------------------------------------- 7. status


async def test_switch_never_shows_a_status():
    # Switch is stateless: it never calls status(), so nothing is set or cleared.
    h = NodeHarness(Switch, {"operator": ">", "value": "24"})
    await h.input({"payload": 30})
    await h.input({"payload": 1})
    assert h.status is None


# ---------------------------------------------------- 8. lifecycle


async def test_switch_start_stop_start_keeps_working():
    h = NodeHarness(Switch, {"operator": "==", "value": "a"})
    await h.start()
    await h.stop()
    await h.start()
    await h.input({"payload": "a"})
    assert outputs(h) == [0]
    await h.stop()


# ---------------------------------------------------- 9. timing
# Not applicable: Switch has no timers or background tasks.


# ---------------------------------------------------- 10. integration


async def test_switch_in_runtime_routes_to_matching_debug_node():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["sw"]], payload="30"),
            nd("sw", "switch", [["hi"], ["lo"]], operator=">", value="24"),
            nd("hi", "debug"),
            nd("lo", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert [(e["nodeId"], e["value"]["payload"]) for e in debug_entries(rt)] == [("hi", 30)]
    await rt.stop()


# =================================================================== Change
# ---------------------------------------------------------- 1. metadata & schema


def test_change_metadata():
    d = Change.describe()
    assert d["type"] == "change"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 1)
    assert d["outputLabels"] is None


def test_change_schema_and_defaults():
    assert_schema_complete(Change)
    cfg = Change.Config()
    assert (cfg.action, cfg.property, cfg.to) == ("set", "msg.payload", "")


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("action", ["copy", "SET", "", "remove"])
def test_change_rejects_unknown_action(action):
    with pytest.raises(ValidationError):
        Change.Config.model_validate({"action": action})


@pytest.mark.parametrize("action", ["set", "change", "move", "delete"])
def test_change_accepts_every_documented_action(action):
    assert Change.Config.model_validate({"action": action}).action == action


def test_change_to_must_be_text():
    with pytest.raises(ValidationError):
        Change.Config.model_validate({"to": None})


# ---------------------------------------------------------- 3. happy path, every action


@pytest.mark.parametrize(
    "to, expected",
    [
        ("42", 42),
        ("4.5", 4.5),
        ("true", True),
        ("null", None),
        ('"quoted"', "quoted"),
        ('[1, "two"]', [1, "two"]),
        ('{"k": [1]}', {"k": [1]}),
        ("  7  ", 7),  # surrounding whitespace is still valid JSON
        ("hello", "hello"),  # not JSON: kept as text
        ("{", "{"),  # invalid JSON: kept as text
        ("", ""),
        ("héllo ✓", "héllo ✓"),
    ],
    ids=repr,
)
async def test_change_set_value_is_json_when_valid_else_text(to, expected):
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": to})
    await h.input({"payload": "x"})
    assert payloads(h) == [expected]


async def test_change_set_parses_json_and_keeps_plain_text():
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": "42"})
    await h.input({"payload": "x"})
    assert payloads(h) == [42]

    h = NodeHarness(Change, {"action": "set", "property": "msg.data.label", "to": "hello"})
    await h.input({"payload": "x"})
    assert h.sent[0][1]["data"] == {"label": "hello"}


async def test_change_set_creates_missing_nested_objects():
    h = NodeHarness(Change, {"action": "set", "property": "msg.a.b.c", "to": "1"})
    await h.input({"payload": "x"})
    assert h.sent[0][1]["a"] == {"b": {"c": 1}}


async def test_change_set_overwrites_leaf_and_keeps_siblings():
    h = NodeHarness(Change, {"action": "set", "property": "msg.a.b", "to": "5"})
    await h.input({"a": {"b": 1, "c": 2}})
    assert h.sent[0][1]["a"] == {"b": 5, "c": 2}


async def test_change_set_accepts_property_without_msg_prefix():
    h = NodeHarness(Change, {"action": "set", "property": "payload", "to": "9"})
    await h.input({"payload": "x"})
    assert payloads(h) == [9]


async def test_change_action_change_replaces_every_occurrence_in_text():
    h = NodeHarness(Change, {"action": "change", "property": "msg.payload", "search": "o", "to": "0"})
    await h.input({"payload": "foo boo"})
    assert payloads(h) == ["f00 b00"]


async def test_change_action_change_without_match_leaves_text_untouched():
    h = NodeHarness(Change, {"action": "change", "property": "msg.payload", "search": "zzz", "to": "x"})
    await h.input({"payload": "hello"})
    assert payloads(h) == ["hello"]


async def test_change_action_change_with_empty_search_does_nothing():
    h = NodeHarness(Change, {"action": "change", "property": "msg.payload", "search": "", "to": "x"})
    await h.input({"payload": "hello"})
    assert payloads(h) == ["hello"]


async def test_change_action_change_replaces_a_whole_non_text_value():
    h = NodeHarness(Change, {"action": "change", "property": "msg.payload", "search": "1", "to": "true"})
    await h.input({"payload": 1})
    assert payloads(h) == [True]


async def test_change_action_change_on_missing_property_does_nothing():
    h = NodeHarness(Change, {"action": "change", "property": "msg.nope", "search": "a", "to": "b"})
    await h.input({"payload": "a"})
    assert h.sent[0][1] == {"payload": "a"}


async def test_change_move_relocates_value_to_another_path():
    h = NodeHarness(Change, {"action": "move", "property": "msg.temp", "to": "msg.data.temp"})
    await h.input({"temp": 3})
    assert h.sent[0][1] == {"data": {"temp": 3}}


async def test_change_move_keeps_value_type_and_creates_destination_objects():
    h = NodeHarness(Change, {"action": "move", "property": "msg.src", "to": "msg.x.y.z"})
    await h.input({"src": {"k": [1, 2]}})
    assert h.sent[0][1] == {"x": {"y": {"z": {"k": [1, 2]}}}}


async def test_change_move_does_not_parse_destination_as_json():
    # `to` is a property path for move, never a JSON value.
    h = NodeHarness(Change, {"action": "move", "property": "msg.src", "to": "42"})
    await h.input({"src": "v"})
    assert h.sent[0][1] == {"42": "v"}


async def test_change_move_onto_itself_keeps_the_value():
    h = NodeHarness(Change, {"action": "move", "property": "msg.payload", "to": "msg.payload"})
    await h.input({"payload": "keep"})
    assert payloads(h) == ["keep"]


async def test_change_delete_removes_property():
    h = NodeHarness(Change, {"action": "delete", "property": "msg.secret"})
    await h.input({"payload": 1, "secret": "x"})
    assert h.sent[0][1] == {"payload": 1}


async def test_change_delete_nested_keeps_parent_object():
    h = NodeHarness(Change, {"action": "delete", "property": "msg.data.x"})
    await h.input({"data": {"x": 1, "y": 2}})
    assert h.sent[0][1] == {"data": {"y": 2}}


async def test_change_delete_missing_property_is_a_no_op():
    h = NodeHarness(Change, {"action": "delete", "property": "msg.nope.deeper"})
    await h.input({"payload": 1})
    assert h.sent == [(0, {"payload": 1})]


# ---------------------------------------------------------- 4. input edge cases


async def test_change_set_on_missing_payload_creates_it():
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": "1"})
    await h.input({})
    assert payloads(h) == [1]


@pytest.mark.parametrize("payload", [None, b"\x00\x01", "", {"nested": [1]}, [1, 2]])
async def test_change_set_overwrites_any_payload_type(payload):
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": '"new"'})
    await h.input({"payload": payload})
    assert payloads(h) == ["new"]


async def test_change_move_keeps_bytes_payload_intact():
    h = NodeHarness(Change, {"action": "move", "property": "msg.payload", "to": "msg.raw"})
    await h.input({"payload": b"\xff"})
    assert h.sent[0][1] == {"raw": b"\xff"}


# ---------------------------------------------------------- 5. message preservation


async def test_change_keeps_msgid_topic_and_extra_keys():
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": "2"})
    await h.input({"_msgid": "abc", "topic": "t/1", "payload": 1, "extra": "kept"})
    assert h.sent == [(0, {"_msgid": "abc", "topic": "t/1", "payload": 2, "extra": "kept"})]


async def test_change_delete_still_forwards_the_message():
    h = NodeHarness(Change, {"action": "delete", "property": "msg.payload"})
    await h.input({"_msgid": "abc", "topic": "t"})
    assert h.sent == [(0, {"_msgid": "abc", "topic": "t"})]


# ---------------------------------------------------------- 6. errors


async def test_change_empty_property_path_raises_clear_value_error():
    h = NodeHarness(Change, {"action": "set", "property": "msg.", "to": "1"})
    with pytest.raises(ValueError, match="invalid property path"):
        await h.input({"payload": 1})
    assert h.sent == []


async def test_change_move_to_invalid_destination_leaves_message_untouched():
    h = NodeHarness(Change, {"action": "move", "property": "msg.temp", "to": ""})
    msg = {"temp": 3}
    with pytest.raises(ValueError):
        await h.input(msg)
    assert msg == {"temp": 3}


async def test_change_move_of_missing_property_creates_nothing():
    h = NodeHarness(Change, {"action": "move", "property": "msg.nope", "to": "msg.dst"})
    await h.input({"payload": 1})
    assert h.sent == [(0, {"payload": 1})]


async def test_change_set_keeps_nan_text_as_text():
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": "NaN"})
    await h.input({"payload": 1})
    assert payloads(h) == ["NaN"]


# ---------------------------------------------------------- 7. status
# Not applicable: Change never calls status(); nothing to set or clear.


# ---------------------------------------------------------- 8. lifecycle


async def test_change_start_stop_start_keeps_working():
    h = NodeHarness(Change, {"action": "set", "property": "msg.payload", "to": "1"})
    await h.start()
    await h.stop()
    await h.start()
    await h.input({"payload": 0})
    assert payloads(h) == [1]
    await h.stop()


# ---------------------------------------------------------- 9. timing
# Not applicable: Change has no timers.


# ---------------------------------------------------------- 10. integration


async def test_change_in_runtime_sets_nested_value_seen_by_debug():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["chg"]], payload='{"id": 1}'),
            nd("chg", "change", [["dbg"]], action="set", property="msg.data.label", to="ready"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert debug_entries(rt)[0]["value"]["data"] == {"label": "ready"}
    await rt.stop()


# =================================================================== Range
# ---------------------------------------------------------- 1. metadata & schema


def test_range_metadata():
    d = Range.describe()
    assert d["type"] == "range"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 1)


def test_range_schema_and_defaults():
    assert_schema_complete(Range)
    cfg = Range.Config()
    assert (cfg.from_min, cfg.from_max, cfg.to_min, cfg.to_max) == (0.0, 1023.0, 0.0, 100.0)
    assert (cfg.clamp, cfg.round) == (True, False)


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("field", ["from_min", "from_max", "to_min", "to_max"])
def test_range_bounds_must_be_numbers(field):
    with pytest.raises(ValidationError):
        Range.Config.model_validate({field: "abc"})


@pytest.mark.parametrize("field", ["clamp", "round"])
def test_range_flags_must_be_booleans(field):
    with pytest.raises(ValidationError):
        Range.Config.model_validate({field: []})


def test_range_accepts_negative_bounds_and_numeric_text():
    cfg = Range.Config.model_validate({"from_min": "-10", "from_max": "1e3", "to_min": -5.5})
    assert (cfg.from_min, cfg.from_max, cfg.to_min) == (-10.0, 1000.0, -5.5)


def test_range_accepts_equal_bounds_at_config_time():
    # from_min == from_max is only an error when a message arrives (see errors section).
    assert Range.Config.model_validate({"from_min": 5, "from_max": 5}).from_min == 5


# ---------------------------------------------------------- 3. happy path, every mode


async def test_range_maps_default_configuration_linearly():
    h = NodeHarness(Range, {})
    await h.input({"payload": 512})
    assert payloads(h) == [pytest.approx(512 / 1023 * 100, abs=1e-6)]


async def test_range_maps_and_rounds_to_int_when_asked():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 1023, "to_min": 0, "to_max": 100, "round": True})
    await h.input({"payload": 512})
    assert payloads(h) == [50]
    assert isinstance(payloads(h)[0], int)


async def test_range_round_option_rounds_to_nearest_integer():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 10, "to_min": 0, "to_max": 10, "round": True})
    await h.input({"payload": 3.4})
    await h.input({"payload": 3.6})
    assert payloads(h) == [3, 4]


async def test_range_keeps_decimals_by_default():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 10, "to_min": 0, "to_max": 1})
    await h.input({"payload": 2.5})
    assert payloads(h) == [0.25]


async def test_range_rounds_result_to_six_decimals_without_round_option():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 3, "to_min": 0, "to_max": 1})
    await h.input({"payload": 1})
    assert payloads(h) == [0.333333]


async def test_range_clamps_to_target_unless_disabled():
    base = {"from_min": 0, "from_max": 10, "to_min": 0, "to_max": 100}
    clamped = NodeHarness(Range, base)
    await clamped.input({"payload": 20})
    assert payloads(clamped) == [100]

    unclamped = NodeHarness(Range, {**base, "clamp": False})
    await unclamped.input({"payload": 20})
    assert payloads(unclamped) == [200]


async def test_range_clamps_below_target_minimum():
    h = NodeHarness(Range, RANGE_01)
    await h.input({"payload": -5})
    assert payloads(h) == [0]


async def test_range_clamp_false_passes_values_below_target_minimum():
    h = NodeHarness(Range, {**RANGE_01, "clamp": False})
    await h.input({"payload": -5})
    assert payloads(h) == [-50]


async def test_range_inverted_target_range_maps_high_to_low():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 10, "to_min": 100, "to_max": 0})
    await h.input({"payload": 0})
    await h.input({"payload": 5})
    await h.input({"payload": 10})
    assert payloads(h) == [100, 50, 0]


async def test_range_inverted_target_range_still_clamps_inside_its_bounds():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 10, "to_min": 100, "to_max": 0})
    await h.input({"payload": 20})  # maps to -100, clamped into [0, 100]
    assert payloads(h) == [0]


async def test_range_inverted_source_range_maps_correctly():
    h = NodeHarness(Range, {"from_min": 10, "from_max": 0, "to_min": 0, "to_max": 100})
    await h.input({"payload": 10})
    await h.input({"payload": 0})
    assert payloads(h) == [0, 100]


async def test_range_negative_source_values():
    h = NodeHarness(Range, {"from_min": -10, "from_max": 10, "to_min": 0, "to_max": 100})
    await h.input({"payload": -10})
    await h.input({"payload": 0})
    await h.input({"payload": 10})
    assert payloads(h) == [0, 50, 100]


async def test_range_same_source_and_target_range_is_identity():
    h = NodeHarness(Range, {"from_min": 0, "from_max": 10, "to_min": 0, "to_max": 10})
    await h.input({"payload": 7})
    assert payloads(h) == [7]


async def test_range_scales_linearly_between_different_ranges():
    h = NodeHarness(Range, RANGE_01)
    await h.input({"payload": 7})
    assert payloads(h) == [70]


async def test_range_numeric_string_payload_is_accepted():
    h = NodeHarness(Range, RANGE_01)
    await h.input({"payload": "5"})
    assert payloads(h) == [50]


# ---------------------------------------------------------- 4. input edge cases


async def test_range_reads_ascii_bytes_as_numbers():
    h = NodeHarness(Range, RANGE_01)
    await h.input({"payload": b"5"})
    assert payloads(h) == [50]


@pytest.mark.parametrize(
    "payload",
    ["abc", "", None, b"\xff", [5], {"v": 5}, "é"],
    ids=["text", "empty", "none", "binary-bytes", "list", "dict", "unicode"],
)
async def test_range_rejects_non_numeric_payload(payload):
    h = NodeHarness(Range, RANGE_01)
    with pytest.raises(ValueError, match="payload is not a number"):
        await h.input({"payload": payload})
    assert h.sent == []


async def test_range_missing_payload_is_not_a_number():
    h = NodeHarness(Range, RANGE_01)
    with pytest.raises(ValueError, match="payload is not a number"):
        await h.input({"topic": "t"})


async def test_range_rejects_nan_payload_as_not_a_number():
    h = NodeHarness(Range, {**RANGE_01, "round": True})
    with pytest.raises(ValueError, match="not a number"):
        await h.input({"payload": "nan"})


async def test_range_rejects_boolean_payload():
    h = NodeHarness(Range, RANGE_01)
    with pytest.raises(ValueError, match="not a number"):
        await h.input({"payload": True})


# ---------------------------------------------------------- 5. message preservation


async def test_range_replaces_only_payload_and_keeps_other_keys():
    h = NodeHarness(Range, RANGE_01)
    await h.input({"_msgid": "r1", "topic": "sensor/a", "payload": 2, "unit": "V"})
    assert h.sent == [(0, {"_msgid": "r1", "topic": "sensor/a", "payload": 20, "unit": "V"})]


# ---------------------------------------------------------- 6. errors


async def test_range_equal_bounds_raise_clear_error_on_message():
    h = NodeHarness(Range, {"from_min": 5, "from_max": 5, "to_min": 0, "to_max": 100})
    with pytest.raises(ValueError, match="source range is empty"):
        await h.input({"payload": 5})
    assert h.sent == []


async def test_range_payload_error_is_reported_before_empty_range_error():
    h = NodeHarness(Range, {"from_min": 5, "from_max": 5, "to_min": 0, "to_max": 100})
    with pytest.raises(ValueError, match="payload is not a number"):
        await h.input({"payload": "x"})


# ---------------------------------------------------------- 7. status
# Not applicable: Range has no status; errors are reported by the runtime.


# ---------------------------------------------------------- 8. lifecycle


async def test_range_start_stop_start_keeps_working():
    h = NodeHarness(Range, RANGE_01)
    await h.start()
    await h.stop()
    await h.start()
    await h.input({"payload": 10})
    assert payloads(h) == [100]
    await h.stop()


# ---------------------------------------------------------- 9. timing
# Not applicable: Range has no timers.


# ---------------------------------------------------------- 10. integration


async def test_range_in_runtime_maps_inject_value_to_debug():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["rng"]], payload="512"),
            nd("rng", "range", [["dbg"]], from_min=0, from_max=1023, to_min=0, to_max=100, round=True),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert debug_entries(rt)[0]["value"]["payload"] == 50
    await rt.stop()


async def test_range_error_in_runtime_reaches_catch_node():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["rng"]], payload='"abc"'),
            nd("rng", "range", [[]], from_min=0, from_max=10),
            nd("catch", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert "payload is not a number" in debug_entries(rt)[0]["value"]["error"]["message"]
    await rt.stop()


# =================================================================== Delay
# ---------------------------------------------------------- 1. metadata & schema


def test_delay_metadata():
    d = Delay.describe()
    assert d["type"] == "delay"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 1)


def test_delay_schema_and_defaults():
    assert_schema_complete(Delay)
    cfg = Delay.Config()
    assert (cfg.mode, cfg.seconds) == ("delay", 1.0)


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("mode", ["burst", "Delay", "", "rate"])
def test_delay_rejects_unknown_mode(mode):
    with pytest.raises(ValidationError):
        Delay.Config.model_validate({"mode": mode})


@pytest.mark.parametrize("mode", ["delay", "rate limit"])
def test_delay_accepts_both_modes(mode):
    assert Delay.Config.model_validate({"mode": mode}).mode == mode


def test_delay_rejects_negative_seconds():
    with pytest.raises(ValidationError):
        Delay.Config.model_validate({"seconds": -0.001})


def test_delay_rejects_non_numeric_seconds():
    with pytest.raises(ValidationError):
        Delay.Config.model_validate({"seconds": "fast"})


def test_delay_accepts_zero_seconds_at_the_bound():
    assert Delay.Config.model_validate({"seconds": 0}).seconds == 0


# ---------------------------------------------------------- 3. happy path, every mode


async def test_delay_mode_releases_only_after_the_interval():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.wait(0.02)
    assert h.sent == []
    await h.wait(0.1)
    assert payloads(h) == [1]
    await h.stop()


async def test_delay_holds_each_message_then_releases_it():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"payload": 2})
    assert h.sent == []
    assert h.status == {"color": "blue", "text": "delaying 2"}

    await h.wait(0.15)
    assert payloads(h) == [1, 2]
    assert h.status is None
    await h.stop()


async def test_delay_mode_zero_seconds_releases_on_next_loop_turn():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0})
    await h.start()
    await h.input({"payload": "now"})
    await h.wait(0.01)
    assert payloads(h) == ["now"]
    await h.stop()


async def test_rate_limit_spaces_messages_and_queues_the_rest():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0.05})
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    await h.wait(0)
    assert payloads(h) == [0]
    assert h.status == {"color": "blue", "text": "queued 2"}

    await h.wait(0.3)
    assert payloads(h) == [0, 1, 2]
    assert h.status is None
    await h.stop()


async def test_rate_limit_zero_seconds_passes_everything_in_order():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0})
    await h.start()
    for i in range(4):
        await h.input({"payload": i})
    await h.wait(0.02)
    assert payloads(h) == [0, 1, 2, 3]
    await h.stop()


async def test_rate_limit_spaces_sends_by_at_least_the_interval():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0.05})
    stamps: list[float] = []

    async def stamp(node, msg, output):  # replaces FakeRuntime.route to record send times
        stamps.append(time.monotonic())
        h.rt.sent.append((output, msg))

    h.rt.route = stamp  # type: ignore[method-assign]
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    await h.wait(0.13)
    assert len(stamps) == 3
    gaps = [later - earlier for earlier, later in zip(stamps, stamps[1:], strict=False)]
    assert all(gap >= 0.045 for gap in gaps), gaps
    await h.stop()


async def test_rate_limit_accepts_new_messages_after_queue_drained():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0.01})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.05)
    assert payloads(h) == ["a"]
    assert h.status is None

    await h.input({"payload": "b"})
    await h.wait(0.03)
    assert payloads(h) == ["a", "b"]
    await h.stop()


# ---------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize("mode", ["delay", "rate limit"])
@pytest.mark.parametrize(
    "payload",
    [None, "", b"\x00\xff", {"nested": [1, {"deep": True}]}, [1, "two"], "héllo ✓"],
    ids=["none", "empty", "bytes", "nested", "list", "unicode"],
)
async def test_delay_passes_any_payload_type_through_unchanged(mode, payload):
    h = NodeHarness(Delay, {"mode": mode, "seconds": 0})
    await h.start()
    await h.input({"payload": payload})
    await h.wait(0.02)
    assert payloads(h) == [payload]
    await h.stop()


async def test_delay_missing_payload_is_forwarded_as_is():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0})
    await h.start()
    await h.input({"topic": "t"})
    await h.wait(0.01)
    assert h.sent == [(0, {"topic": "t"})]
    await h.stop()


# ---------------------------------------------------------- 5. message preservation


@pytest.mark.parametrize("mode", ["delay", "rate limit"])
async def test_delay_keeps_msgid_topic_and_extra_keys(mode):
    h = NodeHarness(Delay, {"mode": mode, "seconds": 0})
    await h.start()
    msg = {"_msgid": "d1", "topic": "a/b", "payload": 1, "extra": {"k": "v"}}
    await h.input(msg)
    await h.wait(0.02)
    assert h.sent == [(0, msg)]
    await h.stop()


async def test_delay_is_order_preserving_in_delay_mode():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.03})
    await h.start()
    for i in range(5):
        await h.input({"payload": i})
    await h.wait(0.1)
    assert payloads(h) == [0, 1, 2, 3, 4]
    await h.stop()


# ---------------------------------------------------------- 6. errors
# Not applicable: Delay never raises on a valid config and message.


# ---------------------------------------------------------- 7. status


async def test_delay_status_counts_pending_then_clears():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.03})
    history = record_statuses(h)
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    await h.wait(0.1)
    assert history == ["delaying 1", "delaying 2", "delaying 3", "delaying 2", "delaying 1", None]
    assert h.status is None
    await h.stop()


async def test_rate_limit_status_counts_queue_then_clears():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0})
    history = record_statuses(h)
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    await h.wait(0.02)
    assert history == ["queued 1", "queued 2", "queued 3", "queued 2", "queued 1", None]
    await h.stop()


# ---------------------------------------------------------- 8. lifecycle


async def test_delay_stop_cancels_pending_messages():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"payload": 2})
    await h.stop()
    await h.wait(0.1)
    assert h.sent == []


async def test_delay_stop_before_release_starts_leaves_no_unawaited_coroutine():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await h.input({"payload": 1})
        await h.stop()  # cancels the release task before it has run even once
        await asyncio.sleep(0.01)  # let the loop drop the cancelled handles
        gc.collect()
    assert not [w for w in caught if "never awaited" in str(w.message)]


async def test_rate_limit_stop_drops_queued_messages():
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 0.05})
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    await h.wait(0)  # the first message goes out, the rest wait in the backlog
    await h.stop()
    await h.wait(0.1)
    assert payloads(h) == [0]


@pytest.mark.parametrize("mode", ["delay", "rate limit"])
async def test_delay_restart_after_stop_forgets_old_messages(mode):
    h = NodeHarness(Delay, {"mode": mode, "seconds": 0.02})
    await h.start()
    await h.input({"payload": "old"})
    await h.stop()
    await h.start()
    await h.input({"payload": "new"})
    await h.wait(0.06)
    assert payloads(h) == ["new"]
    await h.stop()


# ---------------------------------------------------------- 9. timing


async def test_delay_mode_releases_messages_concurrently_not_one_after_another():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    # Sequential handling would only have released two messages by now.
    await h.wait(0.12)
    assert payloads(h) == [0, 1, 2]
    await h.stop()


async def test_delay_mode_nothing_is_emitted_synchronously_on_input():
    h = NodeHarness(Delay, {"mode": "delay", "seconds": 0.05})
    await h.start()
    await h.input({"payload": 1})
    assert h.sent == []
    await h.stop()


# ---------------------------------------------------------- 10. integration


async def test_delay_in_runtime_holds_message_and_reports_status():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["dly"]], payload='"hi"'),
            nd("dly", "delay", [["dbg"]], mode="delay", seconds=0.05),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: rt.statuses.get("dly", {}).get("text") == "delaying 1")
    assert debug_entries(rt) == []
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert debug_entries(rt)[0]["value"]["payload"] == "hi"
    assert "dly" not in rt.statuses
    await rt.stop()


async def test_delay_in_runtime_stop_prevents_late_delivery():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["dly"]], payload="1"),
            nd("dly", "delay", [["dbg"]], mode="delay", seconds=0.05),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: "dly" in rt.statuses)
    await rt.stop()
    await asyncio.sleep(0.1)
    assert debug_entries(rt) == []
    assert rt.statuses == {}


# =================================================================== Trigger
# ---------------------------------------------------------- 1. metadata & schema


def test_trigger_metadata():
    d = Trigger.describe()
    assert d["type"] == "trigger"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 1)


def test_trigger_schema_and_defaults():
    assert_schema_complete(Trigger)
    cfg = Trigger.Config()
    assert (cfg.first, cfg.then, cfg.after) == ("1", "0", 5.0)


# ---------------------------------------------------------- 2. config validation


def test_trigger_accepts_zero_delay_at_the_bound():
    assert Trigger.Config.model_validate({"after": 0}).after == 0


def test_trigger_rejects_non_numeric_delay():
    with pytest.raises(ValidationError):
        Trigger.Config.model_validate({"after": "soon"})


def test_trigger_rejects_negative_delay():
    with pytest.raises(ValidationError):
        Trigger.Config.model_validate({"after": -1})


# ---------------------------------------------------------- 3. happy path, every mode


async def test_trigger_sends_first_immediately_then_second_after_delay():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.05})
    await h.start()
    await h.input({"payload": "go"})
    assert payloads(h) == [1]
    assert h.status == {"color": "blue", "text": "triggered"}

    await h.wait(0.15)
    assert payloads(h) == [1, 0]
    assert h.status is None
    await h.stop()


async def test_trigger_first_is_not_sent_again_before_the_timer_expires():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.05})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.02)
    assert payloads(h) == [1]
    await h.stop()


async def test_trigger_parses_json_for_first_and_then():
    h = NodeHarness(Trigger, {"first": '{"state": "on"}', "then": '"done"', "after": 0})
    await h.start()
    await h.input({"payload": "x"})
    await h.wait(0.02)
    assert payloads(h) == [{"state": "on"}, "done"]
    await h.stop()


async def test_trigger_non_json_first_and_then_stay_text():
    h = NodeHarness(Trigger, {"first": "start", "then": "", "after": 0})
    await h.start()
    await h.input({"payload": "x"})
    await h.wait(0.02)
    assert payloads(h) == ["start", ""]
    await h.stop()


async def test_trigger_restarts_timer_without_resending_first():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.1})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.06)
    await h.input({"payload": "b"})
    await h.wait(0.06)
    assert payloads(h) == [1]

    await h.wait(0.12)
    assert payloads(h) == [1, 0]
    await h.stop()


async def test_trigger_repeated_messages_extend_the_delay_and_fire_then_once():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.wait(0.02)
    await h.input({"payload": 2})
    await h.wait(0.02)
    await h.input({"payload": 3})
    # Without the restarts "then" would already have fired at t = 0.05.
    await h.wait(0.02)
    assert payloads(h) == [1]
    await h.wait(0.1)
    assert payloads(h) == [1, 0]
    await h.stop()


async def test_trigger_rearms_after_the_sequence_completes():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.02})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.06)
    assert payloads(h) == [1, 0]
    await h.input({"payload": "b"})
    await h.wait(0.06)
    assert payloads(h) == [1, 0, 1, 0]
    await h.stop()


async def test_trigger_zero_delay_sends_then_right_after_first():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.02)
    assert payloads(h) == [1, 0]
    await h.stop()


# ---------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize(
    "msg",
    [{}, {"payload": None}, {"payload": b"\x00"}, {"payload": {"x": [1]}}, {"payload": "héllo ✓"}],
    ids=["missing", "none", "bytes", "nested", "unicode"],
)
async def test_trigger_ignores_incoming_payload(msg):
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.02})
    await h.start()
    await h.input(msg)
    assert payloads(h) == [1]
    await h.wait(0.06)
    assert payloads(h) == [1, 0]
    await h.stop()


# ---------------------------------------------------------- 5. message preservation


async def test_trigger_keeps_msgid_topic_and_extra_keys_on_both_messages():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.02})
    await h.start()
    msg = {"_msgid": "t1", "topic": "door/front", "payload": "open", "extra": 7}
    await h.input(msg)
    await h.wait(0.06)
    assert h.sent == [
        (0, {"_msgid": "t1", "topic": "door/front", "payload": 1, "extra": 7}),
        (0, {"_msgid": "t1", "topic": "door/front", "payload": 0, "extra": 7}),
    ]
    await h.stop()


# ---------------------------------------------------------- 6. errors
# Not applicable: Trigger never raises on a valid config and message.


# ---------------------------------------------------------- 7. status


async def test_trigger_status_is_triggered_until_then_fires():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.05})
    history = record_statuses(h)
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.02)
    await h.input({"payload": "b"})
    await h.wait(0.1)
    assert history == ["triggered", "triggered", None]
    await h.stop()


# ---------------------------------------------------------- 8. lifecycle


async def test_trigger_stop_cancels_the_pending_then():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.05})
    await h.start()
    await h.input({"payload": "a"})
    await h.stop()
    await h.wait(0.1)
    assert payloads(h) == [1]


async def test_trigger_restart_after_stop_arms_a_fresh_sequence():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.02})
    await h.start()
    await h.input({"payload": "a"})
    await h.stop()
    await h.start()
    await h.input({"payload": "b"})
    await h.wait(0.06)
    assert payloads(h) == [1, 1, 0]
    await h.stop()


# ---------------------------------------------------------- 9. timing


async def test_trigger_then_is_sent_only_after_the_configured_delay():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.06})
    await h.start()
    await h.input({"payload": "a"})
    await h.wait(0.02)
    assert payloads(h) == [1]
    await h.wait(0.1)
    assert payloads(h) == [1, 0]
    await h.stop()


# ---------------------------------------------------------- 10. integration


async def test_trigger_in_runtime_sends_two_messages_on_inject():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["trg"]], payload="1"),
            nd("trg", "trigger", [["dbg"]], first="1", then="0", after=0.03),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 2)
    assert [e["value"]["payload"] for e in debug_entries(rt)] == [1, 0]
    assert "trg" not in rt.statuses
    await rt.stop()


# =================================================================== Filter
# ---------------------------------------------------------- 1. metadata & schema


def test_filter_metadata():
    d = Filter.describe()
    assert d["type"] == "filter"
    assert d["category"] == "logic"
    assert (d["inputs"], d["outputs"]) == (1, 1)


def test_filter_schema_and_defaults():
    assert_schema_complete(Filter)
    cfg = Filter.Config()
    assert (cfg.mode, cfg.band) == ("on change", 0.5)


def test_node_list_registers_every_logic_node_in_default_registry():
    assert {cls.type for cls in NODES} == {"switch", "change", "range", "delay", "trigger", "filter"}
    for cls in NODES:
        assert REG.get(cls.type) is cls


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("mode", ["always", "On change", "", "deadband "])
def test_filter_rejects_unknown_mode(mode):
    with pytest.raises(ValidationError):
        Filter.Config.model_validate({"mode": mode})


def test_filter_rejects_non_numeric_band():
    with pytest.raises(ValidationError):
        Filter.Config.model_validate({"band": "wide"})


def test_filter_accepts_zero_band_at_the_bound():
    assert Filter.Config.model_validate({"band": 0}).band == 0


def test_filter_rejects_negative_band():
    with pytest.raises(ValidationError):
        Filter.Config.model_validate({"band": -1})


# ---------------------------------------------------------- 3. happy path, every mode


async def test_on_change_drops_repeated_values_per_topic():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"topic": "a", "payload": 1})
    await h.input({"topic": "a", "payload": 1})
    await h.input({"topic": "a", "payload": 2})
    await h.input({"topic": "b", "payload": 2})
    assert [(m["topic"], m["payload"]) for _, m in h.sent] == [("a", 1), ("a", 2), ("b", 2)]
    await h.stop()


async def test_on_change_passes_a_value_that_returns_to_an_earlier_one():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    for value in (1, 2, 1):
        await h.input({"payload": value})
    assert payloads(h) == [1, 2, 1]
    await h.stop()


async def test_on_change_treats_text_and_number_as_different_values():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": "1"})
    await h.input({"payload": 1})
    assert payloads(h) == ["1", 1]
    await h.stop()


async def test_on_change_compares_containers_by_value():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": {"a": 1}})
    await h.input({"payload": {"a": 1}})
    await h.input({"payload": {"a": 2}})
    await h.input({"payload": [1, 2]})
    await h.input({"payload": [1, 2]})
    assert payloads(h) == [{"a": 1}, {"a": 2}, [1, 2]]
    await h.stop()


async def test_on_change_does_not_confuse_true_with_one():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"payload": True})
    assert payloads(h) == [1, True]
    await h.stop()


async def test_on_change_compares_against_a_snapshot_of_what_was_sent():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": {"a": 1}})
    h.sent[0][1]["payload"]["a"] = 2  # a downstream node edits the shared message in place
    await h.input({"payload": {"a": 2}})  # differs from the last value that was passed on
    assert len(h.sent) == 2
    await h.stop()


async def test_on_change_groups_messages_without_topic_together():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": "on"})
    await h.input({"payload": "on"})
    await h.input({"topic": "", "payload": "off"})
    assert payloads(h) == ["on", "off"]
    await h.stop()


async def test_on_change_first_message_passes_even_when_falsy():
    for first in (0, "", None, False, []):
        h = NodeHarness(Filter, {"mode": "on change"})
        await h.start()
        await h.input({"payload": first})
        assert payloads(h) == [first]
        await h.stop()


async def test_deadband_passes_only_large_enough_steps():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": 10})
    await h.input({"payload": 10.2})
    await h.input({"payload": 10.6})
    assert payloads(h) == [10, 10.6]

    await h.input({"payload": "x"})
    assert payloads(h) == [10, 10.6]
    assert h.status == {"color": "yellow", "text": "not a number"}
    await h.stop()


async def test_deadband_step_exactly_equal_to_band_passes():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": 10.0})
    await h.input({"payload": 10.5})
    assert payloads(h) == [10.0, 10.5]
    await h.stop()


async def test_deadband_detects_decreases_as_well_as_increases():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": 10})
    await h.input({"payload": 9.4})
    await h.input({"payload": 9.45})
    assert payloads(h) == [10, 9.4]
    await h.stop()


async def test_deadband_band_zero_passes_every_number():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0})
    await h.start()
    for value in (5, 5, 5):
        await h.input({"payload": value})
    assert payloads(h) == [5, 5, 5]
    await h.stop()


async def test_deadband_keeps_a_separate_reference_per_topic():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 1})
    await h.start()
    await h.input({"topic": "a", "payload": 10})
    await h.input({"topic": "b", "payload": 10.2})  # first value of topic b: passes
    await h.input({"topic": "a", "payload": 10.4})  # within band of a's reference: dropped
    assert [(m["topic"], m["payload"]) for _, m in h.sent] == [("a", 10), ("b", 10.2)]
    await h.stop()


async def test_deadband_accepts_numeric_text_payloads():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": "10"})
    await h.input({"payload": "10.2"})
    await h.input({"payload": "11"})
    assert payloads(h) == ["10", "11"]
    await h.stop()


# ---------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize(
    "payload",
    [None, "", "abc", b"\xff", [1], {"v": 1}],
    ids=["none", "empty", "text", "binary-bytes", "list", "dict"],
)
async def test_deadband_non_numeric_payload_is_dropped_with_status(payload):
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": payload})
    assert h.sent == []
    assert h.status == {"color": "yellow", "text": "not a number"}
    await h.stop()


async def test_deadband_missing_payload_is_dropped():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"topic": "t"})
    assert h.sent == []
    await h.stop()


@pytest.mark.parametrize("payload", [None, "", b"\x00", {"x": [1]}, "héllo ✓"], ids=repr)
async def test_on_change_accepts_any_payload_type(payload):
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    await h.input({"payload": payload})
    await h.input({"payload": payload})  # identical value: dropped
    assert payloads(h) == [payload]
    await h.stop()


# ---------------------------------------------------------- 5. message preservation


@pytest.mark.parametrize("mode", ["on change", "deadband"])
async def test_filter_forwards_message_untouched_with_msgid_topic_and_extras(mode):
    h = NodeHarness(Filter, {"mode": mode, "band": 0})
    await h.start()
    msg = {"_msgid": "f1", "topic": "room/1", "payload": 4, "extra": "keep"}
    await h.input(msg)
    assert h.sent == [(0, msg)]
    await h.stop()


# ---------------------------------------------------------- 6. errors
# Not applicable: non-numeric deadband input is a status, not an exception.


# ---------------------------------------------------------- 7. status


async def test_deadband_status_is_cleared_when_a_valid_number_arrives():
    h = NodeHarness(Filter, {"mode": "deadband", "band": 0.5})
    await h.start()
    await h.input({"payload": "x"})
    await h.input({"payload": 3})
    assert h.status is None
    await h.stop()


# ---------------------------------------------------------- 8. lifecycle


@pytest.mark.parametrize("mode", ["on change", "deadband"])
async def test_filter_restart_forgets_previous_values(mode):
    h = NodeHarness(Filter, {"mode": mode, "band": 0.5})
    await h.start()
    await h.input({"payload": 1})
    await h.stop()
    await h.start()
    await h.input({"payload": 1})
    assert payloads(h) == [1, 1]
    await h.stop()


# ---------------------------------------------------------- 9. timing
# Not applicable: Filter has no timers.


# ---------------------------------------------------------- 10. integration


async def test_filter_in_runtime_drops_repeated_values():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["flt"]], payload="5", topic="t"),
            nd("flt", "filter", [["dbg"]], mode="on change"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) >= 1)
    await asyncio.sleep(0.03)
    assert [e["value"]["payload"] for e in debug_entries(rt)] == [5]
    await rt.stop()


# --- regressions found while writing the node help -------------------------------------------


async def test_rate_limit_queue_is_bounded(monkeypatch) -> None:
    import wirefly.nodes.logic as logic_mod

    monkeypatch.setattr(logic_mod, "MAX_BACKLOG", 3)
    h = NodeHarness(Delay, {"mode": "rate limit", "seconds": 10})
    await h.start()
    for i in range(4):  # the 1st is released at once, 3 wait
        await h.input({"payload": i})
        await asyncio.sleep(0)
    with pytest.raises(OverflowError, match="queue full"):
        await h.input({"payload": 99})
    await h.stop()


# ---------------------------------------------------- review regressions


@pytest.mark.parametrize(
    ("value", "payload", "match"),
    [
        ("true", True, True),
        ("false", False, True),
        ("null", None, True),
        ("True", True, True),  # Python's spelling still accepted
        ("None", None, True),
        ("true", "true", True),
        ("true", False, False),
        ("true", 1, False),  # a number is not a boolean
        ("1", True, False),
        ("null", "", False),
    ],
)
async def test_switch_equality_with_booleans_and_null_uses_their_json_text(value, payload, match):
    h = NodeHarness(Switch, {"operator": "==", "value": value})
    await h.input({"payload": payload})
    assert h.sent[0][0] == (0 if match else 1)


async def test_switch_regex_does_not_freeze_on_a_catastrophic_pattern():
    h = NodeHarness(Switch, {"operator": "regex", "value": r"^(a+)+$"})
    start = time.monotonic()
    await h.input({"payload": "a" * 40 + "!"})  # `re` would need hours on this
    assert time.monotonic() - start < 2
    assert h.sent[0][0] == 1


async def test_switch_regex_that_runs_too_long_is_a_clear_error(monkeypatch):
    from wirefly.nodes import logic

    def slow(pattern, text, timeout=None):
        raise TimeoutError

    monkeypatch.setattr(logic.regex, "search", slow)
    h = NodeHarness(Switch, {"operator": "regex", "value": "x"})
    with pytest.raises(TimeoutError, match="regular expression took more than"):
        await h.input({"payload": "x"})


async def test_change_move_inside_itself_is_refused_and_keeps_the_value():
    h = NodeHarness(Change, {"action": "move", "property": "msg.data", "to": "msg.data.inner"})
    msg = {"payload": 1, "data": {"x": 1}}
    with pytest.raises(ValueError, match="inside itself"):
        await h.input(msg)
    assert msg["data"] == {"x": 1} and h.sent == []


async def test_change_move_onto_its_parent_keeps_the_value():
    h = NodeHarness(Change, {"action": "move", "property": "msg.data.inner", "to": "msg.data"})
    await h.input({"data": {"inner": {"v": 7}, "other": 1}})
    assert h.sent[0][1]["data"] == {"v": 7}


async def test_change_move_between_similar_names_still_works():
    h = NodeHarness(Change, {"action": "move", "property": "msg.data", "to": "msg.data2"})
    await h.input({"data": 5})
    assert h.sent[0][1] == {"data2": 5}


async def test_trigger_second_message_does_not_share_objects_with_the_first():
    h = NodeHarness(Trigger, {"first": "1", "then": "0", "after": 0.02})
    await h.start()
    await h.input({"data": {"temp": 20}})
    first = h.sent[0][1]
    first["data"]["temp"] = 99  # a downstream node edits the first message in place
    await h.wait(0.08)
    assert h.sent[1][1]["data"] == {"temp": 20}
    await h.stop()


async def test_filter_treats_a_repeated_nan_as_unchanged():
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    for _ in range(3):
        await h.input({"payload": float("nan")})
    assert len(h.sent) == 1
    await h.input({"payload": 1.0})
    await h.input({"payload": float("nan")})
    assert len(h.sent) == 3


async def test_filter_forgets_the_oldest_topics_beyond_its_limit(monkeypatch):
    from wirefly.nodes import logic

    monkeypatch.setattr(logic, "MAX_TOPICS", 3)
    h = NodeHarness(Filter, {"mode": "on change"})
    await h.start()
    for topic in ["a", "b", "c"]:
        await h.input({"topic": topic, "payload": 1})
    await h.input({"topic": "a", "payload": 1})  # unchanged, and refreshes "a"… no: unchanged values are not re-stored
    await h.input({"topic": "d", "payload": 1})
    assert len(h.node._last) == 3 and "a" not in h.node._last  # the oldest was dropped
    await h.input({"topic": "a", "payload": 1})  # forgotten: passes again
    assert [m["topic"] for _, m in h.sent] == ["a", "b", "c", "d", "a"]
