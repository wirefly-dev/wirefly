"""Tests for the ready-made widget nodes: Clock, Timer, Calendar and Alerts (nodes/widgets.py).

Sections follow the checklist in tests/README.md, node by node. Each node shows one of Wirefly's own HTML
widgets: what the widget shows is the node's widget value, what it does comes back through `on_widget`.
Not applicable to all: 5 (messages are not passed on, they set what the widget shows); 9 only for the Timer.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from wirefly.nodes import widgets as w
from wirefly.nodes.widgets import NODES, UiAlerts, UiCalendar, UiClock, UiTimer
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness
from wirefly.widgets import BUILTIN_DIR


def value(h: NodeHarness) -> Any:
    return h.rt.widget_values.get(h.node.id)


# ------------------------------------------------------------------ 1. metadata (all four)


@pytest.mark.parametrize(
    ("cls", "type_", "name", "outputs"),
    [
        (UiClock, "ui-clock", "clock", 0),
        (UiTimer, "ui-timer", "timer", 2),
        (UiCalendar, "ui-calendar", "calendar", 1),
        (UiAlerts, "ui-alerts", "alerts", 1),
    ],
)
def test_metadata_and_their_widget_file(cls: Any, type_: str, name: str, outputs: int) -> None:
    assert cls in NODES
    d = default_registry().get(type_).describe()  # type: ignore[union-attr]
    assert (d["category"], d["inputs"], d["outputs"], d["widget"]) == ("dashboard", 1, outputs, f"html:wirefly/{name}")
    assert (BUILTIN_DIR / f"{name}.html").is_file()  # shipped with the package
    props = cls.Config.model_json_schema()["properties"]
    assert props["group"]["format"] == "dashboard-page"
    for key, p in props.items():
        assert p["title"] and "default" in p, key
    cls.Config()  # the defaults are valid


def test_timer_output_labels() -> None:
    assert UiTimer.output_labels == ["state", "done"]


# ------------------------------------------------------------------ Clock


async def test_clock_shows_the_configured_display() -> None:
    for display in ("analog", "digital"):
        h = NodeHarness(UiClock, {"display": display})
        await h.start()
        assert value(h) == {"mode": display}


async def test_clock_message_switches_the_display() -> None:
    h = NodeHarness(UiClock)
    await h.start()
    await h.input({"payload": "digital", "topic": "mode"})
    assert value(h) == {"mode": "digital"} and h.sent == []


async def test_clock_widget_click_is_kept_by_the_node() -> None:
    h = NodeHarness(UiClock)
    await h.start()
    await h.node.on_widget_set("mode", "digital")  # wirefly.set('mode', 'digital')
    assert value(h) == {"mode": "digital"}


@pytest.mark.parametrize("payload", [None, "", "hands", 1, {"mode": "digital"}])
async def test_clock_other_payloads_are_errors(payload: object) -> None:
    h = NodeHarness(UiClock)
    await h.start()
    with pytest.raises(ValueError, match="analog' or 'digital"):
        await h.input({"payload": payload})
    assert value(h) == {"mode": "analog"}


def test_clock_unknown_display_refused() -> None:
    with pytest.raises(ValidationError):
        UiClock.Config(display="sundial")


# ------------------------------------------------------------------ Timer: 2. config


@pytest.mark.parametrize("presets", ["abc", "5, x", "0", "-1", "1441"])
def test_timer_bad_presets_refused(presets: str) -> None:
    with pytest.raises(ValidationError):
        UiTimer.Config(presets=presets)


@pytest.mark.parametrize(("presets", "minutes"), [("1, 5, 10, 25", [1, 5, 10, 25]), ("0.5,1440", [0.5, 1440]), ("", []), (" 3 ,, 4 ", [3, 4])])
def test_timer_presets_reach_the_widget(presets: str, minutes: list[float]) -> None:
    assert UiTimer.preset_minutes(UiTimer.Config(presets=presets).presets) == minutes


# ------------------------------------------------------------------ Timer: 3. happy path, 9. timing


def states(h: NodeHarness) -> list[str]:
    return [m["payload"]["status"] for out, m in h.sent if out == 0]


async def test_timer_counts_down_and_rings_once() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    assert value(h)["status"] == "idle" and value(h)["presets"] == [1, 5, 10, 25]
    await h.input({"topic": "start", "payload": 0.05})
    assert value(h)["status"] == "running" and h.status["color"] == "blue"
    await h.wait(0.12)
    assert states(h) == ["running", "done"]
    assert [m for out, m in h.sent if out == 1] == [{"topic": "timer", "payload": 0.05}]
    assert value(h)["status"] == "done" and h.status == {"color": "green", "text": "done"}


async def test_timer_a_number_without_topic_starts_it() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"payload": 30})
    assert states(h) == ["running"] and h.sent[0][1]["payload"]["duration"] == 30
    await h.stop()


async def test_timer_pause_keeps_the_time_left_and_resume_goes_on() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"topic": "start", "payload": 0.2})
    await h.wait(0.05)
    await h.input({"topic": "pause"})
    left = value(h)["left"]
    assert 0.1 < left <= 0.16 and h.status == {"color": "yellow", "text": "paused"}
    await h.wait(0.2)  # paused: does not ring
    assert all(out == 0 for out, _ in h.sent)
    await h.input({"topic": "resume"})
    await h.wait(left + 0.08)
    assert states(h) == ["running", "paused", "running", "done"]


async def test_timer_add_extends_the_countdown() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"topic": "start", "payload": 0.05})
    await h.input({"topic": "add", "payload": 0.1})
    assert value(h)["duration"] == pytest.approx(0.15)
    await h.wait(0.08)
    assert "done" not in states(h)
    await h.wait(0.12)
    assert states(h)[-1] == "done"


async def test_timer_stop_cancels_and_a_new_start_replaces() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"topic": "start", "payload": 0.05})
    await h.input({"topic": "stop"})
    await h.wait(0.08)
    assert states(h) == ["running", "idle"] and h.status is None
    await h.input({"topic": "start", "payload": 0.05})
    await h.input({"topic": "start", "payload": 0.2})  # starts again: the first never rings
    await h.wait(0.1)
    assert [out for out, _ in h.sent].count(1) == 0
    await h.stop()


async def test_timer_widget_buttons_do_what_messages_do() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.widget({"topic": "start", "payload": 60})
    await h.widget({"topic": "pause", "payload": None})
    await h.widget({"topic": "stop", "payload": None})
    await h.widget("nonsense")  # not an interaction of this widget: ignored
    assert states(h) == ["running", "paused", "idle"]


async def test_timer_commands_that_do_not_apply_send_nothing() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    for topic in ("pause", "resume", "stop"):
        await h.input({"topic": topic})
    await h.input({"topic": "add", "payload": 10})
    assert h.sent == []


# ------------------------------------------------------------------ Timer: 4./6. edge cases and errors


@pytest.mark.parametrize("payload", [None, "", "soon", -1, 24 * 3600 + 1, float("nan"), [1]])
async def test_timer_bad_durations_are_errors(payload: object) -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    with pytest.raises(ValueError, match="seconds"):
        await h.input({"topic": "start", "payload": payload})
    assert h.sent == [] and value(h)["status"] == "idle"


async def test_timer_text_number_and_zero_are_accepted() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"topic": "start", "payload": "0"})
    await h.wait(0.02)
    assert states(h) == ["running", "done"]


@pytest.mark.parametrize("topic", [None, "", "go", 3])
async def test_timer_unknown_command_is_an_error(topic: object) -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    with pytest.raises(ValueError, match="start, add, pause, resume or stop"):
        await h.input({"topic": topic, "payload": "x"})


async def test_timer_booleans_are_not_durations() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": True})


# ------------------------------------------------------------------ Timer: 7. status, 8. lifecycle


def test_timer_status_text_rounds_up() -> None:
    assert (w._fmt(0), w._fmt(0.2), w._fmt(59.5), w._fmt(61), w._fmt(3661)) == ("0:00", "0:01", "1:00", "1:01", "1:01:01")


async def test_timer_stop_of_the_node_cancels_the_countdown() -> None:
    h = NodeHarness(UiTimer)
    await h.start()
    await h.input({"topic": "start", "payload": 0.05})
    await h.stop()
    await h.wait(0.08)
    assert states(h) == ["running"]
    await h.start()  # start → stop → start
    assert value(h)["status"] == "idle"


# ------------------------------------------------------------------ Calendar


async def test_calendar_shows_events_and_settings() -> None:
    h = NodeHarness(UiCalendar, {"holidays": "fr", "week_start": "sunday"})
    await h.start()
    assert value(h) == {"events": {}, "holidays": "fr", "weekStart": "sunday"} and h.status is None
    await h.input({"payload": {"2026-12-24": "Christmas Eve", "2026-12-31": ["Party", "Fireworks"], "2026-01-01": []}})
    assert value(h)["events"] == {"2026-12-24": ["Christmas Eve"], "2026-12-31": ["Party", "Fireworks"]}
    assert h.status == {"color": "green", "text": "3 events"} and h.sent == []


async def test_calendar_topic_date_sets_or_removes_a_day() -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    await h.input({"topic": "2026-05-01", "payload": "Picnic"})
    await h.input({"topic": "2026-05-02", "payload": 42})
    assert value(h)["events"] == {"2026-05-01": ["Picnic"], "2026-05-02": ["42"]}
    assert h.status == {"color": "green", "text": "2 events"}
    await h.input({"topic": "2026-05-01", "payload": None})
    await h.input({"topic": "2026-05-02", "payload": ""})
    assert value(h)["events"] == {} and h.status is None


async def test_calendar_reset_and_replace() -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    await h.input({"payload": {"2026-01-02": "a"}})
    await h.input({"payload": {"2026-01-03": "b"}})
    assert list(value(h)["events"]) == ["2026-01-03"]
    await h.input({"reset": True})
    assert value(h)["events"] == {}


async def test_calendar_click_sends_the_day_and_its_events() -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    await h.input({"topic": "2026-12-24", "payload": ["Dinner", "Gifts"]})
    await h.widget({"topic": "day", "payload": "2026-12-24"})
    await h.widget({"topic": "day", "payload": "2026-12-25"})
    await h.widget({"topic": "day", "payload": "tomorrow"})  # not a date: ignored
    assert h.sent == [
        (0, {"topic": "day", "payload": "2026-12-24", "events": ["Dinner", "Gifts"]}),
        (0, {"topic": "day", "payload": "2026-12-25", "events": []}),
    ]


@pytest.mark.parametrize(
    "msg",
    [
        {"payload": {"24/12/2026": "x"}},
        {"payload": {"2026-02-30": "x"}},
        {"payload": {"2026-12-24": {"what": "x"}}},
        {"payload": {"2026-12-24": [True]}},
        {"payload": "Christmas"},
        {"payload": None},
        {},
    ],
)
async def test_calendar_bad_input_is_an_error_and_keeps_the_events(msg: dict) -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    await h.input({"payload": {"2026-12-24": "Christmas Eve"}})
    with pytest.raises(ValueError):
        await h.input(msg)
    assert value(h)["events"] == {"2026-12-24": ["Christmas Eve"]}


async def test_calendar_too_many_events_refused() -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    with pytest.raises(ValueError, match="at most"):
        await h.input({"payload": {"2026-01-01": ["e"] * (UiCalendar.MAX_EVENTS + 1)}})


def test_calendar_unknown_settings_refused() -> None:
    with pytest.raises(ValidationError):
        UiCalendar.Config(holidays="mars")
    with pytest.raises(ValidationError):
        UiCalendar.Config(week_start="friday")


async def test_calendar_unicode_events() -> None:
    h = NodeHarness(UiCalendar)
    await h.start()
    await h.input({"topic": "2026-07-14", "payload": "Fête nationale 🎆"})
    assert value(h)["events"]["2026-07-14"] == ["Fête nationale 🎆"]


# ------------------------------------------------------------------ Alerts


async def test_alerts_text_object_and_catch_messages() -> None:
    h = NodeHarness(UiAlerts)
    await h.start()
    assert value(h) == {"alerts": []} and h.status == {"color": "green", "text": "nothing to acknowledge"}
    await h.input({"payload": "Door open", "topic": "hall"})
    await h.input({"payload": {"level": "warning", "text": "Hot", "source": "Living room"}})
    await h.input({"payload": 0, "error": {"message": "boom", "source": {"id": "f1", "type": "function", "name": "Parse"}}})
    alerts = value(h)["alerts"]
    assert [(a["level"], a["text"], a["source"]) for a in alerts] == [
        ("error", "boom", "Parse"),
        ("warning", "Hot", "Living room"),
        ("info", "Door open", "hall"),
    ]
    assert [a["id"] for a in alerts] == [3, 2, 1] and not any(a["ack"] for a in alerts)
    assert all(isinstance(a["time"], int) for a in alerts)
    assert h.status == {"color": "red", "text": "3 to acknowledge"} and h.sent == []


async def test_alerts_level_from_the_message_and_message_key() -> None:
    h = NodeHarness(UiAlerts)
    await h.start()
    await h.input({"payload": "Saved", "level": "success"})
    await h.input({"payload": {"message": "No text key"}})
    await h.input({"payload": 0, "error": {"source": {"type": "exec"}}})
    assert [(a["level"], a["text"], a["source"]) for a in value(h)["alerts"]] == [
        ("error", "Error", "exec"),
        ("info", "No text key", None),
        ("success", "Saved", None),
    ]


async def test_alerts_keeps_the_newest() -> None:
    h = NodeHarness(UiAlerts, {"keep": 2})
    await h.start()
    for t in ("a", "b", "c"):
        await h.input({"payload": t})
    assert [a["text"] for a in value(h)["alerts"]] == ["c", "b"]


async def test_alerts_widget_actions_go_out() -> None:
    h = NodeHarness(UiAlerts)
    await h.start()
    for t in ("a", "b", "c"):
        await h.input({"payload": t})
    await h.widget({"topic": "ack", "payload": 2})
    await h.widget({"topic": "ack", "payload": 2})  # already acknowledged: nothing more
    await h.widget({"topic": "ack", "payload": 99})  # no such alert
    assert [a["ack"] for a in value(h)["alerts"]] == [False, True, False]
    assert h.status == {"color": "red", "text": "2 to acknowledge"}
    await h.widget({"topic": "ack_all", "payload": True})
    assert h.status == {"color": "green", "text": "nothing to acknowledge"}
    await h.widget({"topic": "clear", "payload": True})
    await h.widget("nonsense")
    assert value(h) == {"alerts": []}
    assert [(m["topic"], m["payload"] if m["topic"] != "ack" else m["payload"]["text"]) for _, m in h.sent] == [
        ("ack", "b"),
        ("ack_all", 2),
        ("clear", None),
    ]


async def test_alerts_reset_clears() -> None:
    h = NodeHarness(UiAlerts)
    await h.start()
    await h.input({"payload": "a"})
    await h.input({"reset": True})
    assert value(h) == {"alerts": []}


@pytest.mark.parametrize(
    "msg",
    [{"payload": None}, {"payload": ""}, {}, {"payload": {"level": "info"}}, {"payload": "x", "level": "panic"}, {"payload": {"text": "x", "level": "fatal"}}],
)
async def test_alerts_bad_input_is_an_error(msg: dict) -> None:
    h = NodeHarness(UiAlerts)
    await h.start()
    with pytest.raises(ValueError):
        await h.input(msg)
    assert value(h) == {"alerts": []}


@pytest.mark.parametrize("keep", [0, 1001, "many"])
def test_alerts_bad_keep_refused(keep: object) -> None:
    with pytest.raises(ValidationError):
        UiAlerts.Config(keep=keep)


@pytest.mark.parametrize("keep", [1, 1000])
def test_alerts_keep_bounds_accepted(keep: int) -> None:
    assert UiAlerts.Config(keep=keep).keep == keep


# ------------------------------------------------------------------ 10. integration


async def test_in_a_runtime_the_timer_rings_and_the_alert_list_gets_it() -> None:
    rt = Runtime(default_registry())
    nodes = [
        NodeDef("go", "inject", "f", {"payload": "0.05", "topic": "start", "once": True}, wires=[["t"]]),
        NodeDef("t", "ui-timer", "f", {}, wires=[[], ["tpl"]]),
        NodeDef("tpl", "change", "f", {"to": '"Timer done"'}, wires=[["a"]]),
        NodeDef("a", "ui-alerts", "f", {}, wires=[["d"]]),
        NodeDef("d", "debug", "f", {}),
    ]
    await rt.deploy([FlowDef("f", "F", nodes)])
    try:
        for _ in range(40):
            await asyncio.sleep(0.02)
            if (rt.widget_values.get("a") or {}).get("alerts"):
                break
        assert [x["text"] for x in rt.widget_values["a"]["alerts"]] == ["Timer done"]
        assert rt.widget_values["t"]["status"] == "done"
    finally:
        await rt.stop()
