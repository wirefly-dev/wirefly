"""Tests for the dashboard widget nodes (wirefly.nodes.dashboard).

Sections follow the checklist in tests/README.md:
1 metadata & schema, 2 config validation, 3 happy path per widget,
4 input edge cases, 5 message preservation, 6 errors, 7 status,
8 lifecycle, 9 timing (not applicable: no timers), 10 integration.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jinja2 import TemplateSyntaxError
from pydantic import ValidationError

from wirefly.fields import validate_config
from wirefly.nodes.dashboard import (
    NODES,
    UiButton,
    UiChart,
    UiFlow,
    UiHtml,
    UiEnergyFlow,
    UiGauge,
    UiLight,
    UiMap,
    UiNotification,
    UiSlider,
    UiSwitch,
    UiTable,
    UiText,
)
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()
ALL_WIDGETS = [
    UiButton,
    UiSwitch,
    UiSlider,
    UiText,
    UiLight,
    UiGauge,
    UiEnergyFlow,
    UiTable,
    UiMap,
    UiChart,
    UiNotification,
    UiFlow,
    UiHtml,
]


# ----------------------------------------------------------------- helpers


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict[str, Any]]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


async def until(pred, timeout: float = 0.5) -> None:
    """Poll `pred` until true. Returns at once when it already holds; only a broken test waits the full timeout."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.001)


async def wait_event(queue: asyncio.Queue, kind: str, timeout: float = 0.5) -> dict[str, Any]:
    """Return the next bus event of the given kind."""

    async def _find() -> dict[str, Any]:
        while True:
            event = await queue.get()
            if event.get("t") == kind:
                return event

    return await asyncio.wait_for(_find(), timeout)


def only(h: NodeHarness) -> tuple[int, dict[str, Any]]:
    assert len(h.sent) == 1, h.sent
    return h.sent[0]


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


# ------------------------------------------------ 1. metadata & schema


@pytest.mark.parametrize(
    ("cls", "type_", "widget", "inputs", "outputs"),
    [
        (UiButton, "ui-button", "button", 1, 1),
        (UiSwitch, "ui-switch", "switch", 1, 1),
        (UiSlider, "ui-slider", "slider", 1, 1),
        (UiText, "ui-text", "text", 1, 0),
        (UiLight, "ui-light", "light", 1, 0),
        (UiGauge, "ui-gauge", "gauge", 1, 0),
        (UiEnergyFlow, "ui-energy-flow", "energy-flow", 1, 0),
        (UiTable, "ui-table", "table", 1, 1),
        (UiMap, "ui-map", "map", 1, 0),
        (UiChart, "ui-chart", "chart", 1, 0),
        (UiNotification, "ui-notification", "notification", 1, 0),
        (UiFlow, "ui-flow", "flow", 0, 0),
    ],
)
def test_describe_reports_type_widget_category_and_ports(cls, type_, widget, inputs, outputs) -> None:
    d = cls.describe()
    assert d["type"] == type_
    assert d["widget"] == widget
    assert d["category"] == "dashboard"
    assert (d["inputs"], d["outputs"]) == (inputs, outputs)
    assert d["config"] == cls.Config.model_json_schema()


def test_describe_takes_description_from_docstring() -> None:
    assert UiButton.describe()["description"] == "A dashboard button that emits a message when pressed."


def test_all_widgets_are_exported_and_registered() -> None:
    assert NODES == ALL_WIDGETS
    for cls in ALL_WIDGETS:
        assert cls.type in REG


@pytest.mark.parametrize("cls", ALL_WIDGETS)
def test_every_schema_field_has_a_title_and_a_default(cls) -> None:
    props = cls.Config.model_json_schema()["properties"]
    assert "name" in props  # inherited from Node.Config
    for field, prop in props.items():
        assert prop.get("title"), f"{field} has no title"
        assert "default" in prop, f"{field} has no default"


# UiNotification has no `group`: toasts are shown on every connected dashboard.
@pytest.mark.parametrize("cls", [c for c in ALL_WIDGETS if c is not UiNotification])
def test_group_field_is_a_dashboard_page_selector_defaulting_to_home(cls) -> None:
    prop = cls.Config.model_json_schema()["properties"]["group"]
    assert prop["format"] == "dashboard-page"
    assert prop["default"] == "Home"


@pytest.mark.parametrize("cls", ALL_WIDGETS)
def test_default_config_is_valid(cls) -> None:
    assert cls.Config().name == ""


# ------------------------------------------------ 2. config validation


@pytest.mark.parametrize("points", [1, 0, -5, 1001, 2.5, "many"])
def test_chart_points_out_of_bounds_or_wrong_type_are_rejected(points) -> None:
    with pytest.raises(ValidationError):
        UiChart.Config(points=points)


@pytest.mark.parametrize("points", [2, 40, 1000])
def test_chart_points_bounds_are_accepted(points) -> None:
    assert UiChart.Config(points=points).points == points


@pytest.mark.parametrize("kind", ["sundial", "LINE", ""])
def test_chart_unknown_kind_is_rejected(kind) -> None:
    with pytest.raises(ValidationError):
        UiChart.Config(kind=kind)


@pytest.mark.parametrize("kind", ["line", "area", "bar"])
def test_chart_kinds_are_accepted(kind) -> None:
    assert UiChart.Config(kind=kind).kind == kind


@pytest.mark.parametrize("level", ["debug", "INFO", "danger", ""])
def test_notification_unknown_level_is_rejected(level) -> None:
    with pytest.raises(ValidationError):
        UiNotification.Config(level=level)


@pytest.mark.parametrize("level", ["info", "success", "warning", "error"])
def test_notification_levels_are_accepted(level) -> None:
    assert UiNotification.Config(level=level).level == level


@pytest.mark.parametrize(
    ("cls", "field", "bad"),
    [
        (UiButton, "payload", {"cmd": 1}),  # payload is text; JSON is written as text
        (UiSwitch, "on", ["ON"]),
        (UiSwitch, "off", None),
        (UiText, "format", 5),
        (UiSlider, "min", "low"),
        (UiSlider, "max", None),
        (UiSlider, "step", [1]),
        (UiGauge, "min", "zero"),
        (UiGauge, "max", {"v": 1}),
        (UiEnergyFlow, "grid", "both"),
        (UiEnergyFlow, "battery", "maybe"),
    ],
)
def test_wrong_types_are_rejected(cls, field, bad) -> None:
    with pytest.raises(ValidationError):
        cls.Config(**{field: bad})


def test_slider_accepts_negative_and_zero_bounds() -> None:
    cfg = UiSlider.Config(min=-10, max=0, step=0.5)
    assert (cfg.min, cfg.max, cfg.step) == (-10, 0, 0.5)


def test_unknown_config_keys_are_ignored() -> None:
    assert UiButton.Config(label="Go", no_such_key=1).label == "Go"


# ------------------------------------------------ 3. happy path, every mode


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ("toggle", "toggle"),  # plain text
        ('{"cmd": "reboot"}', {"cmd": "reboot"}),  # JSON object
        ("42", 42),
        ("[1, 2]", [1, 2]),
        ('"quoted"', "quoted"),
        ("true", True),
        ("null", None),
    ],
)
async def test_button_press_emits_parsed_payload_with_label_as_topic(payload, expected) -> None:
    h = NodeHarness(UiButton, {"label": "Reboot", "payload": payload})
    await h.start()
    await h.widget(None)
    out, msg = only(h)
    assert out == 0
    assert msg["payload"] == expected
    assert msg["topic"] == "Reboot"
    assert isinstance(msg["_msgid"], str)


async def test_button_default_label_is_the_topic() -> None:
    h = NodeHarness(UiButton)
    await h.start()
    await h.widget(None)
    _, msg = only(h)
    assert msg["topic"] == "Press me"
    assert msg["payload"] == "toggle"


async def test_button_timestamp_payload_is_a_millisecond_clock_value() -> None:
    h = NodeHarness(UiButton, {"payload": "timestamp"})
    before = time.time() * 1000
    await h.widget(None)
    after = time.time() * 1000
    _, msg = only(h)
    assert isinstance(msg["payload"], int)
    assert before - 1 <= msg["payload"] <= after + 1


async def test_button_passes_incoming_messages_through() -> None:
    # UiButton has no inbound behaviour of its own: it relies on the base Node pass-through.
    h = NodeHarness(UiButton)
    await h.start()
    msg = {"_msgid": "m1", "payload": 1, "topic": "t"}
    await h.input(msg)
    assert h.sent == [(0, msg)]
    assert h.sent[0][1] is msg


async def test_switch_starts_off_on_the_dashboard() -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    assert h.rt.widget_values[h.node.id] is False
    assert h.sent == []


async def test_switch_widget_on_sends_on_payload_and_stores_state() -> None:
    h = NodeHarness(UiSwitch, {"label": "Lights", "on": "ON", "off": "OFF"})
    await h.start()
    await h.widget(True)
    assert h.rt.widget_values[h.node.id] is True
    out, msg = only(h)
    assert out == 0
    assert msg["payload"] == "ON"
    assert msg["topic"] == "Lights"


async def test_switch_widget_off_sends_off_payload_and_stores_state() -> None:
    h = NodeHarness(UiSwitch, {"on": "ON", "off": "OFF"})
    await h.start()
    await h.widget(True)
    await h.widget(False)
    assert h.rt.widget_values[h.node.id] is False
    assert [m["payload"] for _, m in h.sent] == ["ON", "OFF"]


async def test_switch_payloads_are_parsed_as_json() -> None:
    h = NodeHarness(UiSwitch, {"on": '{"power": true}', "off": "0"})
    await h.start()
    await h.widget(True)
    await h.widget(False)
    assert [m["payload"] for _, m in h.sent] == [{"power": True}, 0]


@pytest.mark.parametrize(
    ("payload", "state"),
    [
        ("ON", True),
        ("OFF", False),
        (True, True),
        (False, False),
        ("true", True),
        ("1", True),
        (1, True),
        ("maybe", False),
        (None, False),
    ],
)
async def test_incoming_message_sets_the_switch_state(payload, state) -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    h.rt.set_widget_value(h.node.id, not state)  # start from the opposite state
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] is state


async def test_incoming_message_matches_a_custom_on_text() -> None:
    h = NodeHarness(UiSwitch, {"on": "HIGH"})
    await h.start()
    await h.input({"payload": "HIGH"})
    assert h.rt.widget_values[h.node.id] is True
    await h.input({"payload": "ON"})
    assert h.rt.widget_values[h.node.id] is False


async def test_incoming_message_is_passed_through_unchanged() -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    msg = {"_msgid": "abc12345", "topic": "home/light", "payload": "ON", "extra": 1}
    await h.input(msg)
    assert h.sent == [(0, msg)]
    assert h.sent[0][1] is msg


async def test_slider_starts_at_its_minimum() -> None:
    h = NodeHarness(UiSlider, {"min": 10, "max": 50})
    await h.start()
    assert h.rt.widget_values[h.node.id] == 10


@pytest.mark.parametrize(
    ("payload", "expected"),
    [(42.5, 42.5), (7, 7.0), ("12", 12.0), ("-3.5", -3.5)],
)
async def test_slider_numeric_message_moves_the_widget_and_passes_through(payload, expected) -> None:
    h = NodeHarness(UiSlider)
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] == expected
    assert len(h.sent) == 1
    assert h.sent[0][1]["payload"] == payload  # the message itself is forwarded untouched


@pytest.mark.parametrize(("value", "expected"), [(33, 33.0), ("12", 12.0), (0.5, 0.5)])
async def test_slider_widget_value_is_numeric_and_emitted_with_label_topic(value, expected) -> None:
    h = NodeHarness(UiSlider, {"label": "Volume"})
    await h.start()
    await h.widget(value)
    out, msg = only(h)
    assert out == 0
    assert msg["payload"] == expected
    assert msg["topic"] == "Volume"
    assert h.rt.widget_values[h.node.id] == expected


async def test_text_default_format_shows_the_payload() -> None:
    h = NodeHarness(UiText)
    await h.start()
    await h.input({"payload": 21})
    assert h.rt.widget_values[h.node.id] == "21"


@pytest.mark.parametrize(("payload", "expected"), [("hi", "hi"), (21.5, "21.5"), ("", "")])
async def test_text_default_format_renders_common_payloads(payload, expected) -> None:
    h = NodeHarness(UiText)
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] == expected


async def test_text_format_can_use_topic_and_unicode_literals() -> None:
    h = NodeHarness(UiText, {"format": "{{ topic }}: {{ payload }} °C"})
    await h.start()
    await h.input({"topic": "kitchen", "payload": 21})
    assert h.rt.widget_values[h.node.id] == "kitchen: 21 °C"


async def test_text_format_can_reach_into_objects_and_lists() -> None:
    h = NodeHarness(UiText, {"format": "{{ payload.temp }} °C / {{ payload.hum[0] }} %"})
    await h.start()
    await h.input({"payload": {"temp": 19, "hum": [55]}})
    assert h.rt.widget_values[h.node.id] == "19 °C / 55 %"


async def test_text_is_not_html_escaped() -> None:
    h = NodeHarness(UiText)
    await h.start()
    await h.input({"payload": "<b>Tom & Jerry</b>"})
    assert h.rt.widget_values[h.node.id] == "<b>Tom & Jerry</b>"


def test_text_renders_as_plain_text_by_default() -> None:
    assert UiText.Config().render == "text"


@pytest.mark.parametrize("render", ["text", "markdown", "html"])
def test_text_render_modes_are_accepted(render) -> None:
    assert UiText.Config(render=render).render == render


@pytest.mark.parametrize("bad", ["md", "HTML", "", None, 1])
def test_text_unknown_render_mode_is_rejected(bad) -> None:
    with pytest.raises(ValidationError):
        UiText.Config(render=bad)


@pytest.mark.parametrize("render", ["markdown", "html"])
async def test_text_markdown_and_html_are_sent_raw_for_the_browser_to_sanitize(render) -> None:
    # sanitizing happens in the browser (richtext.ts), on every value: the node sends the text as is
    h = NodeHarness(UiText, {"render": render, "format": "**{{ payload.name }}**\n<i>{{ payload.size }}</i>"})
    await h.start()
    await h.input({"payload": {"name": "Abyss <x>", "size": 5}})
    assert h.rt.widget_values[h.node.id] == "**Abyss <x>**\n<i>5</i>"


async def test_text_html_value_can_be_escaped_in_the_template() -> None:
    h = NodeHarness(UiText, {"render": "html", "format": "<b>{{ payload | e }}</b>"})
    await h.start()
    await h.input({"payload": "<script>x</script>"})
    assert h.rt.widget_values[h.node.id] == "<b>&lt;script&gt;x&lt;/script&gt;</b>"


async def test_text_has_no_output() -> None:
    h = NodeHarness(UiText)
    await h.start()
    await h.input({"payload": "x"})
    assert h.sent == []


@pytest.mark.parametrize(("payload", "expected"), [(17, 17.0), ("17.5", 17.5), (0, 0.0), (-4, -4.0), ("  9 ", 9.0)])
async def test_gauge_numeric_payload_sets_the_value(payload, expected) -> None:
    h = NodeHarness(UiGauge)
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] == expected
    assert h.sent == []


async def test_gauge_has_no_status_after_a_valid_value() -> None:
    h = NodeHarness(UiGauge)
    await h.start()
    await h.input({"payload": 3})
    assert h.status is None


async def test_chart_keeps_only_the_last_points_values() -> None:
    h = NodeHarness(UiChart, {"points": 3})
    await h.start()
    for v in range(1, 6):
        await h.input({"payload": v})
    assert h.rt.points(h.node.id) == [3.0, 4.0, 5.0]
    assert h.sent == []


async def test_chart_default_keeps_40_points() -> None:
    h = NodeHarness(UiChart)
    await h.start()
    for v in range(45):
        await h.input({"payload": v})
    series = h.rt.points(h.node.id)
    assert len(series) == 40
    assert series[0] == 5.0 and series[-1] == 44.0


async def test_chart_with_two_points_keeps_the_last_two() -> None:
    h = NodeHarness(UiChart, {"points": 2})
    await h.start()
    for v in ("1", "2", "3"):
        await h.input({"payload": v})
    assert h.rt.points(h.node.id) == [2.0, 3.0]


@pytest.mark.parametrize(("level", "text"), [("info", "Door open"), ("success", "Door open")])
async def test_notification_shows_payload_as_toast_with_configured_level(level, text) -> None:
    h = NodeHarness(UiNotification, {"level": level})
    await h.start()
    await h.input({"payload": text})
    assert h.rt.toasts == [(text, level)]
    assert h.sent == []


@pytest.mark.parametrize("level", ["info", "success", "warning", "error"])
async def test_notification_every_level_reaches_the_toast(level) -> None:
    h = NodeHarness(UiNotification, {"level": level})
    await h.start()
    await h.input({"payload": "x"})
    assert h.rt.toasts == [("x", level)]


async def test_notification_default_level_is_info() -> None:
    h = NodeHarness(UiNotification)
    await h.start()
    await h.input({"payload": "Door open"})
    assert h.rt.toasts == [("Door open", "info")]


# ------------------------------------------------ 4. input edge cases


@pytest.mark.parametrize("payload", ["abc", None, "", {"v": 1}, [1]])
async def test_slider_ignores_non_numeric_messages_but_still_passes_them_on(payload) -> None:
    h = NodeHarness(UiSlider, {"min": 10})
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] == 10
    assert len(h.sent) == 1


async def test_slider_message_without_payload_is_ignored() -> None:
    h = NodeHarness(UiSlider, {"min": 10})
    await h.start()
    await h.input({"topic": "x"})
    assert h.rt.widget_values[h.node.id] == 10


@pytest.mark.parametrize("value", ["abc", None, [], {}])
async def test_slider_ignores_non_numeric_widget_values(value) -> None:
    h = NodeHarness(UiSlider, {"min": 5})
    await h.start()
    await h.widget(value)
    assert h.sent == []
    assert h.rt.widget_values[h.node.id] == 5


@pytest.mark.parametrize("payload", ["n/a", None, {"v": 1}, ""])
async def test_gauge_non_numeric_payload_sets_yellow_status_and_keeps_value(payload) -> None:
    h = NodeHarness(UiGauge)
    await h.start()
    await h.input({"payload": payload})
    assert h.status == {"color": "yellow", "text": "payload is not a number"}
    assert h.node.id not in h.rt.widget_values
    assert h.sent == []


async def test_gauge_non_numeric_unicode_payload_is_yellow() -> None:
    h = NodeHarness(UiGauge)
    await h.start()
    await h.input({"payload": "température"})
    assert h.status == {"color": "yellow", "text": "payload is not a number"}


@pytest.mark.parametrize("payload", ["n/a", None, [1]])
async def test_chart_non_numeric_payload_is_not_plotted(payload) -> None:
    h = NodeHarness(UiChart)
    await h.start()
    await h.input({"payload": payload})
    assert h.status == {"color": "yellow", "text": "payload is not a number"}
    assert h.rt.points(h.node.id) == []  # nothing plotted
    assert h.sent == []


async def test_notification_converts_non_text_payloads_to_text() -> None:
    h = NodeHarness(UiNotification)
    await h.start()
    await h.input({"payload": 42})
    assert h.rt.toasts == [("42", "info")]


async def test_notification_accepts_unicode_text() -> None:
    h = NodeHarness(UiNotification, {"level": "warning"})
    await h.start()
    await h.input({"payload": "Température élevée ☃"})
    assert h.rt.toasts == [("Température élevée ☃", "warning")]


async def test_notification_without_payload_still_shows_one_toast() -> None:
    # The exact text for a missing payload is not specified (it is currently "None"),
    # so only the presence of exactly one toast is asserted.
    h = NodeHarness(UiNotification)
    await h.start()
    await h.input({"topic": "x"})
    assert len(h.rt.toasts) == 1


async def test_text_message_without_payload_renders_empty_field() -> None:
    h = NodeHarness(UiText, {"format": "[{{ payload }}]"})
    await h.start()
    await h.input({"topic": "t"})
    assert h.rt.widget_values[h.node.id] == "[]"


# ------------------------------------------------ 5. message preservation


async def test_notification_and_gauge_never_emit_messages() -> None:
    for cls in (UiNotification, UiGauge, UiChart, UiText):
        h = NodeHarness(cls)
        await h.start()
        await h.input({"_msgid": "keep", "topic": "t", "payload": 1})
        assert h.sent == [], cls.__name__


# ------------------------------------------------ 6. errors


async def test_text_invalid_template_fails_at_start() -> None:
    h = NodeHarness(UiText, {"format": "{{ payload "})
    with pytest.raises(TemplateSyntaxError):
        await h.start()


async def test_text_render_error_is_raised_and_leaves_no_value() -> None:
    h = NodeHarness(UiText, {"format": "{{ 1 / 0 }}"})
    await h.start()
    with pytest.raises(ZeroDivisionError):
        await h.input({"payload": 1})
    assert h.node.id not in h.rt.widget_values


# ------------------------------------------------ 7. status


@pytest.mark.parametrize(
    ("cls", "payload"),
    [(UiButton, None), (UiSwitch, "ON"), (UiSlider, 3), (UiText, "x"), (UiNotification, "x")],
)
async def test_widgets_without_status_leave_it_unset(cls, payload) -> None:
    h = NodeHarness(cls)
    await h.start()
    await h.input({"payload": payload})
    assert h.status is None


async def test_gauge_status_is_cleared_after_a_valid_value() -> None:
    h = NodeHarness(UiGauge)
    await h.start()
    await h.input({"payload": "hot"})
    await h.input({"payload": 21})
    assert h.status is None


async def test_chart_status_is_cleared_after_a_valid_value() -> None:
    h = NodeHarness(UiChart)
    await h.start()
    await h.input({"payload": "hot"})
    await h.input({"payload": 21})
    assert h.status is None


# ------------------------------------------------ 4/6 bugs found on edge inputs


async def test_switch_widget_string_false_turns_it_off() -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    await h.widget("false")
    assert h.rt.widget_values[h.node.id] is False


@pytest.mark.parametrize("raw", ["nan", "inf"])
async def test_slider_rejects_non_finite_numbers(raw) -> None:
    h = NodeHarness(UiSlider, {"min": 0})
    await h.start()
    await h.input({"payload": raw})
    assert math.isfinite(h.rt.widget_values[h.node.id])


# ------------------------------------------------ 8. lifecycle


async def test_slider_restart_resets_to_minimum() -> None:
    h = NodeHarness(UiSlider, {"min": 5})
    await h.start()
    await h.widget("40")
    await h.stop()
    await h.start()
    assert h.rt.widget_values[h.node.id] == 5


async def test_switch_restart_resets_state_to_off() -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    await h.widget(True)
    await h.stop()
    await h.start()
    assert h.rt.widget_values[h.node.id] is False


async def test_text_restart_recompiles_the_template() -> None:
    h = NodeHarness(UiText, {"format": "A{{ payload }}"})
    await h.start()
    await h.input({"payload": 1})
    assert h.rt.widget_values[h.node.id] == "A1"
    await h.stop()
    await h.start()
    await h.input({"payload": 2})
    assert h.rt.widget_values[h.node.id] == "A2"


# ------------------------------------------------ 9. timing
# Not applicable: dashboard nodes own no timers or background tasks; widget updates are synchronous.


# ------------------------------------------------ 10. integration (real Runtime + debug node)


async def test_button_press_through_runtime_reaches_debug_with_label_topic(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("btn", "ui-button", [["dbg"]], label="Go", payload='{"cmd": 1}'),
            nd("dbg", "debug"),
        )
    )
    assert await rt.widget_input("btn", None) is True
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert entry["value"]["payload"] == {"cmd": 1}
    assert entry["topic"] == "Go"


async def test_switch_widget_input_updates_state_bus_and_debug(rt: Runtime) -> None:
    await rt.deploy(flow(nd("sw", "ui-switch", [["dbg"]], label="Lights"), nd("dbg", "debug")))
    assert rt.widget_values["sw"] is False
    queue = rt.bus.subscribe()
    await rt.widget_input("sw", True)
    assert rt.widget_values["sw"] is True
    assert await wait_event(queue, "value") == {"t": "value", "node": "sw", "value": True}
    await until(lambda: debug_entries(rt))
    assert debug_entries(rt)[0]["value"]["payload"] == "ON"
    rt.bus.unsubscribe(queue)


async def test_incoming_message_sets_switch_and_passes_it_on(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["sw"]], payload='"ON"'),
            nd("sw", "ui-switch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await until(lambda: rt.widget_values.get("sw") is True and debug_entries(rt))
    assert debug_entries(rt)[0]["value"]["payload"] == "ON"


async def test_slider_widget_input_is_numeric_and_reaches_debug(rt: Runtime) -> None:
    await rt.deploy(flow(nd("sl", "ui-slider", [["dbg"]], label="Vol"), nd("dbg", "debug")))
    await rt.widget_input("sl", "42")
    assert rt.widget_values["sl"] == 42.0
    await until(lambda: debug_entries(rt))
    assert debug_entries(rt)[0]["value"]["payload"] == 42.0
    assert debug_entries(rt)[0]["topic"] == "Vol"
    # a non-numeric value is accepted by the runtime (node exists) but changes nothing
    assert await rt.widget_input("sl", "loud") is True
    assert rt.widget_values["sl"] == 42.0
    assert len(debug_entries(rt)) == 1


async def test_gauge_and_chart_are_fed_by_an_inject_node(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["g", "c"]], payload="21.5"),
            nd("g", "ui-gauge"),
            nd("c", "ui-chart", points=5),
        )
    )
    rt.inject("inj")
    await until(lambda: rt.widget_values.get("g") == 21.5 and rt.widget_series.get("c"))
    point = rt.widget_series["c"][""][-1]
    assert point["v"] == 21.5
    assert set(point) == {"t", "v"}


async def test_gauge_non_numeric_message_shows_yellow_status_in_runtime(rt: Runtime) -> None:
    await rt.deploy(flow(nd("inj", "inject", [["g"]], payload='"hot"'), nd("g", "ui-gauge")))
    rt.inject("inj")
    await until(lambda: rt.statuses.get("g"))
    assert rt.statuses["g"] == {"color": "yellow", "text": "payload is not a number"}
    assert "g" not in rt.widget_values


async def test_text_widget_renders_inject_payload_in_runtime(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["t"]], payload='"hi"'),
            nd("t", "ui-text", format="[{{ payload }}]"),
        )
    )
    rt.inject("inj")
    await until(lambda: rt.widget_values.get("t"))
    assert rt.widget_values["t"] == "[hi]"


async def test_notification_emits_toast_event_with_level(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["n"]], payload='"Hello"'),
            nd("n", "ui-notification", level="success"),
        )
    )
    queue = rt.bus.subscribe()
    rt.inject("inj")
    assert await wait_event(queue, "toast") == {"t": "toast", "text": "Hello", "level": "success", "duration": 4}
    rt.bus.unsubscribe(queue)


async def test_notification_duration_reaches_the_toast_event(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["n"]], payload='"Hello"'),
            nd("n", "ui-notification", duration=2.5),
        )
    )
    queue = rt.bus.subscribe()
    rt.inject("inj")
    event = await wait_event(queue, "toast")
    assert event["duration"] == 2.5
    rt.bus.unsubscribe(queue)


async def test_error_in_text_template_is_logged_as_runtime_error(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["t"]], payload="1"),
            nd("t", "ui-text", format="{{ 1 / 0 }}"),
        )
    )
    rt.inject("inj")
    await until(lambda: any(e["kind"] == "error" for e in rt.debug_log))
    err = next(e for e in rt.debug_log if e["kind"] == "error")
    assert err["nodeId"] == "t"
    assert "ZeroDivisionError" in err["value"]["error"]["message"]


async def test_removing_a_widget_clears_its_value_status_and_stops_input(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("inj", "inject", [["g"]], payload='"hot"'),
            nd("g", "ui-gauge"),
            nd("sw", "ui-switch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await until(lambda: rt.statuses.get("g"))
    await rt.widget_input("sw", True)
    assert rt.widget_values["sw"] is True

    res = await rt.deploy([])  # remove every node
    assert res.stopped == 4
    assert "sw" not in rt.widget_values
    assert "g" not in rt.statuses
    before = len(debug_entries(rt))
    assert await rt.widget_input("sw", False) is False
    assert len(debug_entries(rt)) == before


async def test_changed_config_restarts_switch_with_fresh_state(rt: Runtime) -> None:
    await rt.deploy(flow(nd("sw", "ui-switch", label="A")))
    await rt.widget_input("sw", True)
    res = await rt.deploy(flow(nd("sw", "ui-switch", label="B")))
    assert res.stopped == 1 and res.started == 1
    assert rt.widget_values["sw"] is False


async def test_invalid_chart_config_is_reported_by_deploy(rt: Runtime) -> None:
    res = await rt.deploy(flow(nd("c", "ui-chart", points=1)))
    assert "c" in res.errors
    assert "points" in res.errors["c"]
    assert rt.statuses["c"]["color"] == "red"


async def test_widget_input_on_unknown_node_returns_false(rt: Runtime) -> None:
    assert await rt.widget_input("nope", 1) is False


# --- regressions found while writing the node help -------------------------------------------


async def test_text_template_accepts_a_message_with_a_self_key() -> None:
    # used to crash: render(**msg) got two values for `self` (in Jinja, `self` is the template)
    h = NodeHarness(UiText, {"format": "{{ payload }} {{ topic }}"})
    await h.start()
    await h.input({"payload": 1, "topic": "t", "self": "me"})
    assert h.rt.widget_values[h.node.id] == "1 t"


@pytest.mark.parametrize("text", ["on", "On", "ON", " on "])
async def test_switch_on_payload_matches_in_any_case(text: str) -> None:
    h = NodeHarness(UiSwitch)
    await h.start()
    await h.input({"payload": text})
    assert h.rt.widget_values[h.node.id] is True


# ------------------------------------------------------------------ Flow view (ui-flow)
# A display-only node: the frontend draws the flow and talks to the other nodes directly
# (inject, widget inputs). Checklist items 3-9 have no runtime behaviour to test here.


def test_flow_view_defaults() -> None:
    cfg = UiFlow.Config()
    assert (cfg.group, cfg.label, cfg.flow, cfg.interactive) == ("Home", "", "", True)


def test_flow_view_schema_marks_the_flow_picker() -> None:
    props = UiFlow.Config.model_json_schema()["properties"]
    assert props["flow"]["format"] == "flow-tab"
    assert props["group"]["format"] == "dashboard-page"
    assert all("title" in p and "default" in p for p in props.values())


@pytest.mark.parametrize("bad", [{"label": "x" * 201}, {"flow": "f" * 201}, {"interactive": "maybe"}])
def test_flow_view_rejects_bad_config(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        UiFlow.Config.model_validate(bad)


async def test_flow_view_has_no_runtime_behaviour() -> None:
    h = NodeHarness(UiFlow, {"group": "Rack", "flow": "heating", "interactive": False})
    await h.start()
    await h.stop()
    assert h.sent == [] and h.status is None


async def test_flow_view_deploys_next_to_the_flow_it_shows() -> None:
    runtime = Runtime(REG)
    res = await runtime.deploy(
        [FlowDef(id="f1", label="Flow 1", nodes=[NodeDef(id="v", type="ui-flow", flow_id="f1", config={"flow": "f1"}, wires=[])])]
    )
    assert res.errors == {} and res.started == 1
    await runtime.stop()


# ------------------------------------------------------------------ Light (ui-light)
# A status light: the state of a message becomes a colored dot and a label.


@pytest.mark.parametrize(
    ("value", "color", "status"),
    [
        ("ok", "#22c55e", "green"),
        ("on", "#22c55e", "green"),
        (1, "#22c55e", "green"),
        (True, "#22c55e", "green"),
        ("ko", "#ef4444", "red"),
        ("off", "#ef4444", "red"),
        (0, "#ef4444", "red"),
        (False, "#ef4444", "red"),
    ],
)
async def test_light_ok_and_ko_values(value, color, status) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": value})
    assert h.rt.widget_values[h.node.id] == {"color": color, "label": "Status"}
    assert h.status == {"color": status, "text": "Status"}


async def test_light_float_one_is_ok_and_float_zero_is_ko() -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": 1.0})
    assert h.rt.widget_values[h.node.id]["color"] == "#22c55e"
    await h.input({"payload": 0.0})
    assert h.rt.widget_values[h.node.id]["color"] == "#ef4444"


@pytest.mark.parametrize("value", [2, -1, 0.5, float("nan"), "1", "yes", [1], {"a": 1}])
async def test_light_rejects_other_numbers_and_types(value) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": value})


@pytest.mark.parametrize(
    ("payload", "color"),
    [("orange", "orange"), ("#abc", "#abc"), ("#00ff00", "#00ff00")],
)
async def test_light_css_colors_pass_through(payload, color) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id] == {"color": color, "label": "Status"}


@pytest.mark.parametrize("payload", ["#12345", "#gggggg", "rebeccapurple"])
async def test_light_rejects_bad_css_colors(payload) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": payload})


@pytest.mark.parametrize(
    ("payload", "color"),
    [("ORANGE", "orange"), ("#ABC", "#abc"), ("Ok", "#22c55e"), ("KO", "#ef4444")],
)
async def test_light_is_case_insensitive(payload, color) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": payload})
    assert h.rt.widget_values[h.node.id]["color"] == color


@pytest.mark.parametrize("msg", [{"payload": None}, {}])
async def test_light_null_or_missing_is_off(msg) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input(msg)
    assert h.rt.widget_values[h.node.id] == {"color": None, "label": "Status"}
    assert h.status == {"color": "grey", "text": "Status"}


async def test_light_message_label_overrides_the_label_for_that_message() -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": "orange", "label": "Défaut non critique"})
    assert h.rt.widget_values[h.node.id] == {"color": "orange", "label": "Défaut non critique"}
    assert h.status == {"color": "yellow", "text": "Défaut non critique"}
    await h.input({"payload": "ok"})
    assert h.rt.widget_values[h.node.id] == {"color": "#22c55e", "label": "Status"}


@pytest.mark.parametrize("label", ["", 5, None])
async def test_light_empty_or_non_text_message_label_is_ignored(label) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": "ok", "label": label})
    assert h.rt.widget_values[h.node.id]["label"] == "Status"


async def test_light_invalid_value_keeps_the_previous_state() -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": "ok"})
    with pytest.raises(ValueError) as exc:
        await h.input({"payload": "banana"})
    assert "'banana'" in str(exc.value)
    assert "ko/off" in str(exc.value)  # the message lists the accepted forms
    assert h.rt.widget_values[h.node.id] == {"color": "#22c55e", "label": "Status"}
    assert h.status == {"color": "red", "text": "invalid value"}


async def test_light_reads_a_dotted_property() -> None:
    h = NodeHarness(UiLight, {"property": "result.state"})
    await h.start()
    await h.input({"payload": "ok", "result": {"state": "ko"}})
    assert h.rt.widget_values[h.node.id]["color"] == "#ef4444"
    await h.input({"result": 3})
    assert h.rt.widget_values[h.node.id]["color"] is None
    await h.input({})
    assert h.rt.widget_values[h.node.id]["color"] is None


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ("ok", "green"),
        ("ko", "red"),
        ("orange", "yellow"),
        ("navy", "blue"),
        ("gray", "grey"),
        ("#ff0000", "red"),
        ("#00ff00", "green"),
        ("olive", "yellow"),
        ("teal", "blue"),
        ("purple", "red"),
        ("silver", "grey"),
        ("black", "grey"),
    ],
)
async def test_light_status_color_buckets(payload, status) -> None:
    h = NodeHarness(UiLight)
    await h.start()
    await h.input({"payload": payload})
    assert h.status == {"color": status, "text": "Status"}


async def test_light_uses_the_configured_ok_color() -> None:
    h = NodeHarness(UiLight, {"ok_color": "#0000ff"})
    await h.start()
    await h.input({"payload": "on"})
    assert h.rt.widget_values[h.node.id] == {"color": "#0000ff", "label": "Status"}


@pytest.mark.parametrize("field", ["ok_color", "ko_color"])
@pytest.mark.parametrize("bad", ["blue", "#fff", "#gggggg"])
def test_light_colors_must_be_six_digit_hex(field, bad) -> None:
    errors = validate_config(UiLight, {field: bad})
    assert [(e["field"], e["message"]) for e in errors] == [(field, "#rrggbb")]


def test_light_property_must_be_a_dotted_name() -> None:
    assert validate_config(UiLight, {"property": "result.ok"}) == []
    errors = validate_config(UiLight, {"property": "1x"})
    assert [e["field"] for e in errors] == ["property"]


@pytest.mark.parametrize("field", ["property", "ok_color", "ko_color"])
def test_light_required_fields_reject_empty(field) -> None:
    errors = validate_config(UiLight, {field: ""})
    assert [(e["field"], e["message"]) for e in errors] == [(field, "required")]


async def test_light_is_fed_by_an_inject_node(rt: Runtime) -> None:
    await rt.deploy(flow(nd("inj", "inject", [["l"]], payload='"ko"'), nd("l", "ui-light", label="Door")))
    rt.inject("inj")
    await until(lambda: "l" in rt.widget_values)
    assert rt.widget_values["l"] == {"color": "#ef4444", "label": "Door"}
    assert rt.statuses["l"] == {"color": "red", "text": "Door"}


# ------------------------------------------------ energy flow


def energy(**config: Any) -> NodeHarness:
    return NodeHarness(UiEnergyFlow, config)


def shown(h: NodeHarness) -> dict[str, Any]:
    return h.rt.widget_values[h.node.id]


async def test_energy_flow_takes_every_power_of_a_payload() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 1460, "grid": "-320", "home": 1130}})
    assert shown(h) == {"solar": 1460.0, "grid": -320.0, "home": 1130.0}
    assert h.status == {"color": "green", "text": "solar 1.5 kW · home 1.1 kW · grid -320 W"}
    assert h.sent == []


async def test_energy_flow_keeps_what_a_message_does_not_give() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 800}})
    await h.input({"topic": "grid", "payload": 150})
    await h.input({"topic": " Home ", "payload": "950"})
    assert shown(h) == {"solar": 800.0, "grid": 150.0, "home": 950.0}


async def test_energy_flow_works_out_the_home() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 1000, "grid": -300}})
    assert shown(h) == {"solar": 1000.0, "grid": -300.0, "home": 700.0, "home_worked_out": True}
    await h.input({"payload": {"solar": 0, "grid": -50}})  # a meter that lags: never a negative home
    assert shown(h)["home"] == 0.0


async def test_energy_flow_grid_given_positive() -> None:
    h = energy(grid="given")
    await h.start()
    await h.input({"payload": {"solar": 1000, "grid": 300}})
    assert shown(h)["grid"] == -300.0 and shown(h)["home"] == 700.0


async def test_energy_flow_solar_never_below_zero() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": -5, "grid": 200}})
    assert shown(h)["solar"] == 0.0 and shown(h)["home"] == 200.0


async def test_energy_flow_battery_only_when_shown() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 500, "grid": 0, "battery": 300}})
    assert "battery" not in shown(h) and shown(h)["home"] == 500.0
    b = energy(battery=True)
    await b.start()
    await b.input({"payload": {"solar": 500, "grid": 0, "battery": 300}})
    assert shown(b)["battery"] == 300.0 and shown(b)["home"] == 800.0
    assert b.status["text"] == "solar 500 W · home 800 W · grid 0 W · battery 300 W"


async def test_energy_flow_reset_forgets_everything() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 500}})
    await h.input({"reset": True})
    assert shown(h) == {} and h.status is None
    await h.input({"payload": {"grid": 100}})
    assert shown(h) == {"grid": 100.0, "home": 100.0, "home_worked_out": True}


@pytest.mark.parametrize(
    "msg",
    [
        {"payload": 42},
        {"payload": "warm"},
        {"payload": {}},
        {"payload": {"sun": 5}},
        {"payload": {"solar": "lots", "grid": None}},
        {"payload": {"solar": float("nan")}},
        {"payload": {"solar": True}},
        {"topic": "wind", "payload": 3},
        {"topic": "solar", "payload": "x"},
        {"topic": 5, "payload": 3},
        {},
    ],
)
async def test_energy_flow_without_a_power_is_yellow_and_keeps_its_values(msg) -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 300}})
    await h.input(msg)
    assert h.status["color"] == "yellow" and "no power" in h.status["text"]
    assert shown(h)["solar"] == 300.0


async def test_energy_flow_ignores_unknown_keys_next_to_a_power() -> None:
    h = energy()
    await h.start()
    await h.input({"payload": {"solar": 300, "wind": 50, "grid": "?"}})
    assert shown(h) == {"solar": 300.0, "home": 300.0, "home_worked_out": True}


@pytest.mark.parametrize(
    ("w", "text"), [(0, "0 W"), (999.4, "999 W"), (1000, "1.0 kW"), (-1460, "-1.5 kW"), (12345, "12 kW")]
)
def test_watts(w, text) -> None:
    from wirefly.nodes.dashboard import _watts

    assert _watts(w) == text


@settings(max_examples=200, deadline=None)
@given(
    st.lists(
        st.fixed_dictionaries(
            {},
            optional={
                k: st.one_of(st.none(), st.floats(), st.integers(), st.text(max_size=5), st.booleans())
                for k in ("solar", "grid", "home", "battery", "x")
            },
        ),
        max_size=6,
    ),
    st.booleans(),
    st.sampled_from(["taken", "given"]),
)
async def test_energy_flow_fuzz_always_shows_json_and_a_home(payloads, battery, grid) -> None:
    h = energy(battery=battery, grid=grid)
    await h.start()
    for p in payloads:
        await h.input({"payload": p})
        if h.node.id in h.rt.widget_values:
            v = shown(h)
            json.dumps(v, allow_nan=False)
            assert v["home"] >= 0 or "home_worked_out" not in v
            assert v.get("solar", 0) >= 0
            assert battery or "battery" not in v


# ------------------------------------------------ table


def table(**config: Any) -> NodeHarness:
    return NodeHarness(UiTable, config)


async def rows_of(h: NodeHarness) -> list[dict[str, Any]]:
    h.node._push.now()  # what the widget gets once the throttle lets it go
    return h.rt.widget_values[h.node.id]["rows"]


async def test_table_starts_empty_and_a_list_replaces_the_rows() -> None:
    h = table()
    await h.start()
    assert h.rt.widget_values[h.node.id] == {"rows": []}
    await h.input({"payload": [{"name": "nginx"}, {"name": "db"}]})
    await h.input({"payload": [{"name": "redis"}, 7, "x", None, [1]]})
    assert await rows_of(h) == [{"name": "redis"}, {"value": 7}, {"value": "x"}, {"value": None}, {"value": [1]}]
    assert h.status == {"color": "green", "text": "5 rows"}
    assert h.sent == []


async def test_table_object_of_objects_replaces_the_rows_with_their_key() -> None:
    h = table(key="name")
    await h.start()
    await h.input({"payload": {"nginx": {"state": "up"}, "db": {"state": "exited", "name": "ignored"}}})
    assert await rows_of(h) == [{"name": "nginx", "state": "up"}, {"name": "ignored", "state": "exited"}]
    k = table()
    await k.start()
    await k.input({"payload": {"a": {"x": 1}}})
    assert await rows_of(k) == [{"key": "a", "x": 1}]


async def test_table_one_row_with_a_key_replaces_or_adds() -> None:
    h = table(key="id")
    await h.start()
    await h.input({"payload": [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]})
    await h.input({"payload": {"id": 2, "v": "B"}})
    await h.input({"payload": {"id": 3, "v": "c"}})
    await h.input({"payload": {"v": "no id"}})  # key None: a row of its own
    assert await rows_of(h) == [{"id": 1, "v": "a"}, {"id": 2, "v": "B"}, {"id": 3, "v": "c"}, {"v": "no id"}]
    assert h.status["text"] == "4 rows"


async def test_table_dotted_key() -> None:
    h = table(key="c.id")
    await h.start()
    await h.input({"payload": {"c": {"id": "x"}, "v": 1}})
    await h.input({"payload": {"c": {"id": "x"}, "v": 2}})
    assert await rows_of(h) == [{"c": {"id": "x"}, "v": 2}]


async def test_table_without_key_logs_rows_and_drops_the_oldest() -> None:
    h = table(rows=3)
    await h.start()
    for i in range(5):
        await h.input({"payload": {"i": i}})
    assert await rows_of(h) == [{"i": 2}, {"i": 3}, {"i": 4}]
    await h.input({"payload": [{"i": n} for n in range(10)]})  # a list keeps its first rows
    assert await rows_of(h) == [{"i": 0}, {"i": 1}, {"i": 2}]
    assert h.status["text"] == "3 rows"


async def test_table_remove_and_reset() -> None:
    h = table(key="name")
    await h.start()
    await h.input({"payload": [{"name": "a"}, {"name": "b"}, {"name": "c"}]})
    await h.input({"remove": True, "payload": "b"})
    await h.input({"remove": True, "payload": {"name": "c"}})
    await h.input({"remove": True, "payload": "zzz"})  # not there: nothing happens
    assert await rows_of(h) == [{"name": "a"}]
    assert h.status["text"] == "1 row"
    await h.input({"reset": True})
    assert await rows_of(h) == [] and h.status["text"] == "0 rows"


async def test_table_remove_without_key_is_yellow() -> None:
    h = table()
    await h.start()
    await h.input({"payload": [{"a": 1}]})
    await h.input({"remove": True, "payload": 0})
    assert h.status == {"color": "yellow", "text": "remove needs a Key"}
    assert await rows_of(h) == [{"a": 1}]


@pytest.mark.parametrize("payload", [None, 3, "text", True, b"x", 2.5])
async def test_table_refuses_what_is_not_a_row_and_keeps_its_rows(payload) -> None:
    h = table()
    await h.start()
    await h.input({"payload": [{"a": 1}]})
    await h.input({"payload": payload})
    assert h.status == {"color": "yellow", "text": "payload is not a row: a list of objects, or one object"}
    assert await rows_of(h) == [{"a": 1}]


async def test_table_missing_payload_and_empty_object() -> None:
    h = table()
    await h.start()
    await h.input({})
    assert h.status["color"] == "yellow"
    await h.input({"payload": {}})  # an empty object: an empty row (no key, a log row)
    assert await rows_of(h) == [{}]


async def test_table_click_sends_the_row_by_index() -> None:
    h = table(label="Containers")
    await h.start()
    await h.input({"payload": [{"name": "a"}, {"name": "b", "n": 2}]})
    await h.widget({"index": 1})
    assert h.sent == [(0, {"_msgid": h.sent[0][1]["_msgid"], "payload": {"name": "b", "n": 2}, "topic": "Containers"})]


async def test_table_click_with_a_key_finds_the_row_even_after_a_change() -> None:
    h = table(key="name")
    await h.start()
    await h.input({"payload": [{"name": "a"}, {"name": "b"}]})
    await h.input({"payload": [{"name": "b", "v": 1}]})  # the dashboard still shows b at index 1
    await h.widget({"index": 1, "key": "b"})
    assert [m["payload"] for _, m in h.sent] == [{"name": "b", "v": 1}]


@pytest.mark.parametrize("value", [None, 3, "1", {"index": 9}, {"index": -1}, {"index": True}, {"index": "0"}, {}, []])
async def test_table_click_out_of_place_sends_nothing(value) -> None:
    h = table()
    await h.start()
    await h.input({"payload": [{"a": 1}]})
    await h.widget(value)
    k = table(key="a")
    await k.start()
    await k.input({"payload": [{"a": 1}]})
    await k.widget({"key": 2, "index": 0})
    assert h.sent == [] and k.sent == []


async def test_table_click_sends_a_copy_as_json() -> None:
    h = table()
    await h.start()
    row = {"when": time, "n": [1]}  # an object JSON cannot write becomes text
    await h.input({"payload": [row]})
    await h.widget({"index": 0})
    sent = h.sent[0][1]["payload"]
    assert isinstance(sent["when"], str) and sent["n"] == [1]
    sent["n"].append(2)
    assert row["n"] == [1]


async def test_table_pushes_at_most_every_quarter_second_and_the_last_state_goes() -> None:
    h = table()
    await h.start()
    await h.input({"payload": {"i": 0}})
    for i in range(1, 20):
        await h.input({"payload": {"i": i}})
    assert len(h.rt.widget_values[h.node.id]["rows"]) < 20
    await until(lambda: len(h.rt.widget_values[h.node.id]["rows"]) == 20, timeout=1)
    await h.stop()


async def test_table_stop_cancels_the_pending_push() -> None:
    h = table()
    await h.start()
    await h.input({"payload": {"i": 0}})
    await h.input({"payload": {"i": 1}})
    await h.stop()
    before = h.rt.widget_values[h.node.id]
    await asyncio.sleep(0.3)
    assert h.rt.widget_values[h.node.id] is before


@pytest.mark.parametrize("columns", ["", "name", "name, state:State", " a.b : A B , c:", "x:"])
def test_table_columns_accepted(columns) -> None:
    assert UiTable.Config(columns=columns).columns == columns


@pytest.mark.parametrize("columns", [":Title", "a, :B", " : "])
def test_table_columns_without_a_field_refused(columns) -> None:
    with pytest.raises((ValidationError, ValueError), match="field name"):
        UiTable.Config(columns=columns)


@pytest.mark.parametrize("rows", [0, 5001, -1])
def test_table_rows_bounds(rows) -> None:
    with pytest.raises(ValidationError):
        UiTable.Config(rows=rows)
    assert UiTable.Config(rows=1).rows == 1 and UiTable.Config(rows=5000).rows == 5000


def test_table_columns_parsed() -> None:
    from wirefly.nodes.dashboard import _columns

    assert _columns("name, stats.cpu:CPU %, x:") == [
        {"field": "name", "title": "name"},
        {"field": "stats.cpu", "title": "CPU %"},
        {"field": "x", "title": "x"},
    ]


async def test_table_big_list_reaches_the_dashboard_whole(rt) -> None:
    rows = json.dumps([{"i": i} for i in range(800)])
    await rt.deploy(flow(nd("inj", "inject", [["t"]], payload=rows), nd("t", "ui-table", rows=1000)))
    rt.inject("inj")
    await until(lambda: len((rt.widget_values.get("t") or {}).get("rows", [])) == 800)
    assert len(rt.snapshot()["values"]["t"]["rows"]) == 800  # not cut at the 200 items of a log message


async def test_table_integration_click_reaches_debug(rt) -> None:
    await rt.deploy(
        flow(nd("inj", "inject", [["t"]], payload='[{"name": "a", "v": 1}]'), nd("t", "ui-table", [["d"]], key="name", label="Boxes"), nd("d", "debug"))
    )
    rt.inject("inj")
    await until(lambda: rt.widget_values.get("t") == {"rows": [{"name": "a", "v": 1}]})
    assert await rt.widget_input("t", {"index": 0, "key": "a"})
    await until(lambda: len(debug_entries(rt)) == 1)
    assert debug_entries(rt)[0]["value"]["payload"] == {"name": "a", "v": 1}


# ------------------------------------------------ map


def gmap(**config: Any) -> NodeHarness:
    return NodeHarness(UiMap, config)


def marks(h: NodeHarness) -> dict[str, Any]:
    h.node._push.now()
    return {k: {kk: vv for kk, vv in v.items() if kk != "t"} for k, v in h.rt.widget_values[h.node.id]["markers"].items()}


@pytest.mark.parametrize(
    "payload",
    [
        {"lat": 48.8584, "lon": 2.2945},
        {"lat": "48.8584", "lng": "2.2945"},
        {"latitude": 48.8584, "longitude": 2.2945},
        {"lat": 48.8584, "long": 2.2945},
        [48.8584, 2.2945],
        (48.8584, 2.2945),
    ],
)
async def test_map_reads_every_form_of_position(payload) -> None:
    h = gmap()
    await h.start()
    await h.input({"topic": "car", "payload": payload})
    assert marks(h) == {"car": {"pos": [48.8584, 2.2945], "trace": [[48.8584, 2.2945]]}}
    assert h.status == {"color": "green", "text": "car 48.85840, 2.29450"}
    assert h.sent == []


async def test_map_markers_by_topic_default_name_and_label() -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": [1, 2]})
    await h.input({"topic": " bike ", "payload": {"lat": 3, "lon": 4, "label": "Sportster"}})
    await h.input({"topic": 7, "payload": [5, 6]})
    m = marks(h)
    assert set(m) == {"position", "bike", "7"}
    assert m["bike"]["label"] == "Sportster"
    assert isinstance(h.rt.widget_values[h.node.id]["markers"]["bike"]["t"], int)


async def test_map_trace_keeps_the_last_points_without_repeats() -> None:
    h = gmap(trace=3)
    await h.start()
    for p in ([1, 1], [2, 2], [2, 2], [3, 3], [4, 4]):
        await h.input({"payload": p})
    assert marks(h)["position"] == {"pos": [4.0, 4.0], "trace": [[2.0, 2.0], [3.0, 3.0], [4.0, 4.0]]}


async def test_map_trace_zero_draws_no_line() -> None:
    h = gmap(trace=0)
    await h.start()
    await h.input({"payload": [1, 1]})
    await h.input({"payload": [[1, 1], [2, 2]]})
    assert marks(h)["position"] == {"pos": [2.0, 2.0], "trace": []}


async def test_map_a_list_replaces_the_trace() -> None:
    h = gmap(trace=2)
    await h.start()
    await h.input({"topic": "ride", "payload": [9, 9]})
    await h.input({"topic": "ride", "payload": [{"lat": 1, "lon": 1}, "junk", [2, 2], [3, 3]]})
    assert marks(h)["ride"] == {"pos": [3.0, 3.0], "trace": [[2.0, 2.0], [3.0, 3.0]]}


async def test_map_a_pair_of_positions_is_a_trace_not_a_position() -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": [[1, 1], [2, 2]]})
    assert marks(h)["position"]["pos"] == [2.0, 2.0]


async def test_map_remove_and_reset() -> None:
    h = gmap()
    await h.start()
    await h.input({"topic": "a", "payload": [1, 1]})
    await h.input({"topic": "b", "payload": [2, 2]})
    await h.input({"topic": "a", "remove": True})
    assert set(marks(h)) == {"b"} and h.status is None
    await h.input({"reset": True})
    assert marks(h) == {}


@pytest.mark.parametrize(
    "payload",
    [None, 3, "Paris", True, {}, {"lat": 1}, {"lat": "x", "lon": 1}, {"lat": True, "lon": 1}, [91, 0], [0, 181],
     [float("nan"), 0], [1, 2, 3], ["a", "b"], {"lat": None, "lon": None}],
)
async def test_map_refuses_what_is_not_a_position(payload) -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": [1, 1]})
    await h.input({"payload": payload})
    assert h.status == {"color": "yellow", "text": "payload is not a position: {lat, lon}"}
    assert marks(h)["position"]["pos"] == [1.0, 1.0]


async def test_map_a_list_without_any_position_is_yellow() -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": ["x", [100, 0], {}]})
    assert h.status == {"color": "yellow", "text": "no position in the list: [{lat, lon}, ...]"}
    assert marks(h) == {}


async def test_map_bounds_are_accepted() -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": [-90, -180]})
    await h.input({"topic": "b", "payload": [90, 180]})
    assert marks(h)["b"]["pos"] == [90.0, 180.0]


async def test_map_too_many_markers_is_an_error() -> None:
    h = gmap()
    await h.start()
    for i in range(UiMap.MAX_MARKERS):
        await h.input({"topic": f"m{i}", "payload": [0, 0]})
    with pytest.raises(ValueError, match="50 markers at most"):
        await h.node.on_message({"topic": "one more", "payload": [0, 0]}, h.node.send)
    await h.input({"topic": "m0", "payload": [1, 1]})  # a known one still moves
    assert marks(h)["m0"]["pos"] == [1.0, 1.0]


@pytest.mark.parametrize(
    "tiles", ["https://tile.openstreetmap.org/{z}/{x}/{y}.png", " //tiles.example/{z}/{x}/{y}@2x.png ", "http://local:8080/{z}/{y}/{x}"]
)
def test_map_tiles_accepted(tiles) -> None:
    assert UiMap.Config(tiles=tiles).tiles == tiles.strip()


@pytest.mark.parametrize("tiles", ["", "tiles/{z}/{x}/{y}.png", "javascript:alert(1)//{z}{x}{y}", "https://x/{z}/{x}.png"])
def test_map_tiles_refused(tiles) -> None:
    with pytest.raises(ValidationError):
        UiMap.Config(tiles=tiles)


@pytest.mark.parametrize(("field", "bad"), [("trace", -1), ("trace", 5001), ("zoom", 0), ("zoom", 20)])
def test_map_bounds_of_settings(field, bad) -> None:
    with pytest.raises(ValidationError):
        UiMap.Config(**{field: bad})


async def test_map_keeps_markers_after_restart() -> None:
    h = gmap(persist=True)
    await h.start()
    await h.input({"topic": "car", "payload": {"lat": 1, "lon": 2, "label": "Zoé"}})
    await h.input({"topic": "car", "payload": [3, 4]})
    await h.stop()  # the pending save is written now
    again = gmap(persist=True)
    again.rt._data_root = h.rt._data_root
    await again.start()
    assert marks(again) == {"car": {"pos": [3.0, 4.0], "trace": [[1.0, 2.0], [3.0, 4.0]], "label": "Zoé"}}
    await again.stop()


async def test_map_without_persist_writes_nothing_and_a_broken_file_starts_empty() -> None:
    h = gmap()
    await h.start()
    await h.input({"payload": [1, 1]})
    await h.stop()
    assert h.rt._data_root is None or not any(h.rt._data_root.rglob("*.json"))
    b = gmap(persist=True)
    path = b.rt.data_dir("maps") / "n1.json"
    for broken in ("not json", '{"markers": 3}', '{"markers": {"a": {"pos": [100, 0]}, "b": {"pos": [1, 1], "trace": "x"}}}'):
        path.write_text(broken)
        b = NodeHarness(UiMap, {"persist": True})
        b.rt._data_root = path.parents[1]
        await b.start()
        assert set(marks(b)) <= {"b"}
        await b.stop()


async def test_map_integration_value_reaches_the_snapshot(rt) -> None:
    points = json.dumps([[i / 1000, 0] for i in range(600)])
    await rt.deploy(flow(nd("inj", "inject", [["m"]], payload=points, topic="gps"), nd("m", "ui-map", trace=1000)))
    rt.inject("inj")
    await until(lambda: len((rt.widget_values.get("m") or {}).get("markers", {}).get("gps", {}).get("trace", [])) == 600)
    assert len(rt.snapshot()["values"]["m"]["markers"]["gps"]["trace"]) == 600
