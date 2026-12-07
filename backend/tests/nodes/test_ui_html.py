"""Tests for the Custom widget node (ui-html): a dashboard widget with its own look, an HTML file.

Sections follow the checklist in tests/README.md: 1 metadata & schema, 3 happy path, 4 input edge cases,
6 errors, 7 status. Not applicable: 2 (no constraint beyond types), 5 (messages are not passed on),
8 (no resources), 9 (no timers), 10 (the dashboard side is the frontend's).
"""

from __future__ import annotations

import json
import math

from wirefly.events import sanitize
from wirefly.nodes.dashboard import NODES, UiHtml
from wirefly.testing import NodeHarness


def harness(config: dict | None = None) -> NodeHarness:
    return NodeHarness(UiHtml, {"widget": "house-plan", **(config or {})})


# 1 metadata & schema


def test_metadata() -> None:
    assert UiHtml in NODES
    assert (UiHtml.type, UiHtml.label, UiHtml.category, UiHtml.widget) == ("ui-html", "Custom widget", "dashboard", "html")
    assert (UiHtml.inputs, UiHtml.outputs) == (1, 1)
    props = UiHtml.Config.model_json_schema()["properties"]
    assert props["widget"]["format"] == "html-widget"
    assert props["group"]["format"] == "dashboard-page"


# 3 happy path


async def test_state_per_topic() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "salon", "payload": {"on": True}})
    await h.input({"topic": "cuisine", "payload": {"on": False}})
    assert h.rt.widget_values["n1"] == {"salon": {"on": True}, "cuisine": {"on": False}}
    assert h.sent == []  # not passed on
    await h.input({"topic": "salon", "payload": {"on": False}})
    assert h.rt.widget_values["n1"]["salon"] == {"on": False}


async def test_no_topic_replaces_and_reset_clears() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "salon", "payload": 1})
    await h.input({"payload": {"a": 1}})
    assert h.rt.widget_values["n1"] == {"a": 1}
    await h.input({"reset": True})
    assert h.rt.widget_values["n1"] == {}


async def test_interaction_to_message() -> None:
    h = harness()
    await h.start()
    await h.widget({"topic": "salon", "payload": "click"})
    await h.widget(42)
    await h.widget({"topic": "cuisine"})
    assert [m for _o, m in h.sent] == [
        {"topic": "salon", "payload": "click"},
        {"payload": 42},
        {"topic": "cuisine", "payload": None},
    ]


# 4 input edge cases


async def test_nan_payload_is_json_safe() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "t", "payload": math.nan})
    json.dumps(sanitize(h.rt.widget_values), allow_nan=False)  # what the dashboard receives is valid JSON


async def test_empty_topic_is_no_topic() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "", "payload": 5})
    assert h.rt.widget_values["n1"] == 5


# 7 status


async def test_status_counts_topics() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "a", "payload": 1})
    assert h.status == {"color": "green", "text": "1 topic"}
    await h.input({"topic": "b", "payload": 2})
    assert h.status == {"color": "green", "text": "2 topics"}


async def test_missing_widget_status() -> None:
    h = harness({"widget": "nope"})
    h.rt.widget_exists = lambda name: False
    await h.start()
    assert h.status == {"color": "red", "text": "widget nope not found"}


async def test_no_widget_chosen_status() -> None:
    h = harness({"widget": ""})
    await h.start()
    assert h.status == {"color": "grey", "text": "choose a widget"}


async def test_set_from_the_widget_is_state_not_a_message() -> None:
    h = harness()
    await h.start()
    await h.input({"topic": "salon", "payload": {"on": True}})
    await h.node.on_widget_set("mode", "digital")
    assert h.rt.widget_values["n1"] == {"salon": {"on": True}, "mode": "digital"}
    assert h.sent == []
    assert h.status == {"color": "green", "text": "2 topics"}
    await h.input({"topic": "cuisine", "payload": 1})  # the state it set is kept
    assert h.rt.widget_values["n1"]["mode"] == "digital"
