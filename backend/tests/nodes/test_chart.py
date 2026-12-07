"""Tests for the Chart node (ui-chart) on the chart shapes: one node for every kind of chart.

Sections follow the checklist in tests/README.md. Time kinds stream their points (`rt.widget_series`); the
other kinds send their whole data as the widget value. Not applicable: 5 (the node has no output).
The drawing is the frontend's (charts/option.test.ts).
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

from wirefly.charts.kinds import KINDS
from wirefly.nodes.dashboard import UiChart
from wirefly.testing import NodeHarness


def value(h: NodeHarness):  # noqa: ANN201
    return h.rt.widget_values.get(h.node.id)


async def started(**config: object) -> NodeHarness:
    h = NodeHarness(UiChart, config)
    await h.start()
    return h


# ------------------------------------------------------------------ 1. metadata & schema


def test_metadata() -> None:
    d = UiChart.describe()
    assert (d["type"], d["inputs"], d["outputs"], d["widget"]) == ("ui-chart", 1, 0, "chart")


def test_every_field_has_a_title_and_a_default() -> None:
    for key, p in UiChart.Config.model_json_schema()["properties"].items():
        assert p.get("title") and "default" in p, key


def test_type_offers_every_kind_with_its_label() -> None:
    p = UiChart.Config.model_json_schema()["properties"]["kind"]
    assert p["enum"] == list(KINDS) and p["enumLabels"] == [k.label for k in KINDS.values()]
    assert p["default"] == "area"


def test_time_settings_only_for_time_kinds() -> None:
    props = UiChart.Config.model_json_schema()["properties"]
    time_kinds = [k for k, v in KINDS.items() if v.shape == "time"]
    assert set(props["window"]["x-show-if"]["kind"]) == set(time_kinds)
    assert "pie" not in props["aggregate"]["x-show-if"]["kind"]


# ------------------------------------------------------------------ 2. config validation


@pytest.mark.parametrize(
    "config",
    [{"kind": "sundial"}, {"points": 1}, {"points": 1001}, {"y_min": "abc"}, {"window_s": 0}, {"period": -1}, {"legend": "maybe"}],
)
def test_bad_settings_refused(config: dict) -> None:
    with pytest.raises(ValidationError):
        UiChart.Config(**config)


@pytest.mark.parametrize("config", [{"y_min": ""}, {"y_min": "-5", "y_max": "40.5"}, {"points": 2}, {"points": 1000}, {"window_s": 0.5}])
def test_good_settings_accepted(config: dict) -> None:
    UiChart.Config(**config)


# ------------------------------------------------------------------ 3. happy path, every family


async def test_time_kind_streams_its_points() -> None:
    h = await started(kind="line", points=3)
    for v in range(5):
        await h.input({"payload": v})
    assert h.rt.points(h.node.id) == [2.0, 3.0, 4.0]
    assert value(h) == {"shape": "time"}


async def test_series_by_topic() -> None:
    h = await started(kind="stacked-area")
    await h.input({"payload": 1, "topic": "salon"})
    await h.input({"payload": {"cuisine": 2, "salon": 3}})
    assert h.rt.points(h.node.id, "salon") == [1.0, 3.0] and h.rt.points(h.node.id, "cuisine") == [2.0]


async def test_window_and_aggregate_reach_the_shape() -> None:
    h = await started(kind="line", window="duration", window_s=120, aggregate="avg", period=3600)
    await h.input({"payload": 2})
    await h.input({"payload": 4})
    assert h.rt.points(h.node.id) == [3.0]
    assert h.rt.point_events[-1]["window"] == 120 and h.rt.point_events[-1]["replace"] is True


@pytest.mark.parametrize("kind", ["bars", "pie", "radar", "stacked-bars"])
async def test_category_kind_sends_its_data(kind: str) -> None:
    h = await started(kind=kind)
    await h.input({"payload": {"Salon": 21, "Cuisine": 19}})
    assert value(h) == {"shape": "categories", "data": {"series": {"": {"Salon": 21.0, "Cuisine": 19.0}}, "labels": ["Salon", "Cuisine"]}}


async def test_category_kind_starts_empty() -> None:
    h = await started(kind="pie")
    assert value(h) == {"shape": "categories", "data": {"series": {}, "labels": []}}


# ------------------------------------------------------------------ 4. input edge cases, 6. errors, 7. status


@pytest.mark.parametrize("payload", ["warm", None, float("nan"), True, {"v": "x"}])
async def test_time_kind_not_a_number_yellow_then_cleared(payload: object) -> None:
    h = await started(kind="area")
    await h.input({"payload": payload})
    assert h.status["color"] == "yellow" and "not a number" in h.status["text"]
    assert h.rt.points(h.node.id) == []
    await h.input({"payload": "21.5"})
    assert h.status is None and h.rt.points(h.node.id) == [21.5]


async def test_twenty_first_series_is_an_error_with_a_status() -> None:
    h = await started(kind="line")
    for i in range(20):
        await h.input({"payload": i, "topic": f"s{i}"})
    with pytest.raises(ValueError, match="20 series at most"):
        await h.input({"payload": 1, "topic": "more"})
    assert h.status == {"color": "yellow", "text": "20 series at most"}


@pytest.mark.parametrize("payload", [3, "x", {"a": "hot"}, None])
async def test_bad_category_payload_is_an_error_and_keeps_the_data(payload: object) -> None:
    h = await started(kind="bars")
    await h.input({"payload": {"a": 1}})
    with pytest.raises(ValueError):
        await h.input({"payload": payload})
    assert value(h)["data"]["series"] == {"": {"a": 1.0}}
    assert h.status["color"] == "yellow"


async def test_reset_clears_both_families() -> None:
    t = await started(kind="line")
    await t.input({"payload": 1})
    await t.input({"reset": True})
    assert t.rt.widget_series[t.node.id] == {}
    c = await started(kind="pie")
    await c.input({"payload": {"a": 1}})
    await c.input({"reset": True})
    await asyncio.sleep(0.3)
    assert value(c)["data"] == {"series": {}, "labels": []}


# ------------------------------------------------------------------ 8. lifecycle, 9. timing


async def test_a_burst_ends_on_the_last_state() -> None:
    h = await started(kind="bars")
    sent: list[object] = []
    real = h.rt.set_widget_value
    h.rt.set_widget_value = lambda nid, v: (sent.append(v), real(nid, v))  # type: ignore[method-assign]
    for i in range(10):
        await h.input({"payload": {"a": i}})
    assert len(sent) <= 2  # at most 4 a second
    await asyncio.sleep(0.3)
    assert value(h)["data"]["series"][""] == {"a": 9.0}
    assert len(sent) <= 3


async def test_stop_cancels_the_pending_update() -> None:
    h = await started(kind="bars")
    for i in range(3):
        await h.input({"payload": {"a": i}})
    await h.stop()
    before = value(h)
    await asyncio.sleep(0.3)
    assert value(h) == before


async def test_restart_starts_empty() -> None:
    h = await started(kind="line")
    await h.input({"payload": 1})
    await h.stop()
    await h.start()
    await h.input({"payload": 2})
    assert h.rt.points(h.node.id)[-1] == 2.0


# ------------------------------------------------------------------ lot 2


@pytest.mark.parametrize(
    ("kind", "payload", "data"),
    [
        ("scatter", {"x": 1, "y": 2}, {"series": {"": [[1.0, 2.0]]}}),
        ("bubble", {"x": 1, "y": 2, "size": 3}, {"series": {"": [[1.0, 2.0, 3.0]]}}),
        ("heatmap", {"x": "8h", "y": "Mon", "value": 3}, {"cells": [["8h", "Mon", 3.0]], "xs": ["8h"], "ys": ["Mon"]}),
        ("calendar", {"2026-11-26": 12}, {"days": {"2026-11-26": 12.0}}),
    ],
)
async def test_lot_two_kinds_send_their_data(kind: str, payload: object, data: dict) -> None:
    h = await started(kind=kind)
    await h.input({"payload": payload})
    assert value(h)["data"] == data


async def test_histogram_streams_numbers() -> None:
    h = await started(kind="histogram", points=100)
    for v in (1, 2, 2):
        await h.input({"payload": v})
    assert h.rt.points(h.node.id) == [1.0, 2.0, 2.0]


def test_bins_and_points_shown_where_they_apply() -> None:
    props = UiChart.Config.model_json_schema()["properties"]
    assert props["bins"]["x-show-if"] == {"kind": ["histogram"]} and props["bins"]["default"] == 10
    assert {"scatter", "bubble", "xy-line", "line"} <= set(props["points"]["x-show-if"]["kind"])


@pytest.mark.parametrize("bins", [1, 101])
def test_bad_bins_refused(bins: int) -> None:
    with pytest.raises(ValidationError):
        UiChart.Config(bins=bins)


# ------------------------------------------------------------------ lot 3


async def test_candlestick_streams_open_high_low_close() -> None:
    h = await started(kind="candlestick", period=3600)
    for v in (5, 8, 2, 4):
        await h.input({"payload": v})
    (candle,) = h.rt.widget_series[h.node.id][""]
    assert {k: candle[k] for k in "ohlc"} == {"o": 5.0, "h": 8.0, "l": 2.0, "c": 4.0}


def test_period_shown_when_aggregating_or_for_candlesticks() -> None:
    props = UiChart.Config.model_json_schema()["properties"]
    conds = props["period"]["x-show-if"]
    assert isinstance(conds, list) and {"kind": ["candlestick"]} in conds
    assert "candlestick" not in props["aggregate"]["x-show-if"]["kind"]  # a candlestick always aggregates


async def test_boxplot_streams_numbers() -> None:
    h = await started(kind="boxplot")
    for v in (1, 2, 3):
        await h.input({"payload": v})
    assert h.rt.points(h.node.id) == [1.0, 2.0, 3.0]


@pytest.mark.parametrize(
    ("kind", "payload", "data"),
    [
        ("sankey", [{"from": "Solar", "to": "House", "value": 3}], {"links": [{"from": "Solar", "to": "House", "value": 3.0}]}),
        ("funnel", {"Visits": 100, "Carts": 30}, {"series": {"": {"Visits": 100.0, "Carts": 30.0}}, "labels": ["Visits", "Carts"]}),
        ("treemap", {"Heating": 12, "Water": 4}, {"series": {"": {"Heating": 12.0, "Water": 4.0}}, "labels": ["Heating", "Water"]}),
    ],
)
async def test_lot_three_kinds_send_their_data(kind: str, payload: object, data: dict) -> None:
    h = await started(kind=kind)
    await h.input({"payload": payload})
    assert value(h)["data"] == data


# ------------------------------------------------------------------ keep after restart


def chart_file(h: NodeHarness):  # noqa: ANN201
    return h.rt.data_dir("charts") / f"{h.node.id}.json"


async def test_a_time_chart_survives_a_restart() -> None:
    h = await started(kind="line", persist=True)
    for v in (1, 2):
        await h.input({"payload": v})
    await h.stop()
    h.rt.widget_series.clear()
    await h.start()
    assert h.rt.points(h.node.id) == [1.0, 2.0]  # back on the dashboard
    await h.input({"payload": 3})
    assert h.rt.points(h.node.id) == [1.0, 2.0, 3.0]


async def test_a_category_chart_survives_a_restart() -> None:
    h = await started(kind="pie", persist=True)
    await h.input({"payload": {"a": 1}})
    await h.stop()
    await h.start()
    assert value(h)["data"]["series"] == {"": {"a": 1.0}}


async def test_writes_wait_five_seconds_then_the_stop_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    h = await started(kind="pie", persist=True)
    writes: list[int] = []
    real = UiChart._save_now
    monkeypatch.setattr(UiChart, "_save_now", lambda self: (writes.append(1), real(self)))
    await h.input({"payload": {"a": 1}})
    await h.input({"payload": {"a": 2}})
    assert writes == [] and not chart_file(h).exists()
    await h.stop()
    assert writes == [1]
    assert '"a": 2.0' in chart_file(h).read_text()


async def test_another_shape_deletes_the_file() -> None:
    h = await started(kind="pie", persist=True)
    await h.input({"payload": {"a": 1}})
    await h.stop()
    h2 = NodeHarness(UiChart, {"kind": "line", "persist": True}, node_id=h.node.id)
    h2.rt = h.rt
    h2.node._rt = h.rt
    await h2.start()
    assert not chart_file(h).exists()
    assert h.rt.points(h.node.id) == []


async def test_an_unreadable_file_starts_empty_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    h = NodeHarness(UiChart, {"kind": "pie", "persist": True})
    chart_file(h).write_text("{not json")
    await h.start()
    assert value(h)["data"] == {"series": {}, "labels": []}
    assert any("chart" in r.message.lower() for r in caplog.records if r.levelname == "WARNING")


async def test_without_the_setting_nothing_is_written() -> None:
    h = await started(kind="pie")
    await h.input({"payload": {"a": 1}})
    await h.stop()
    assert not chart_file(h).exists()


def test_keep_after_restart_setting() -> None:
    p = UiChart.Config.model_json_schema()["properties"]["persist"]
    assert (p["title"], p["default"]) == ("Keep after restart", False)


async def test_a_redeployed_time_chart_clears_the_dashboard() -> None:
    h = NodeHarness(UiChart, {"kind": "histogram"})
    h.rt.widget_series[h.node.id] = {"": [{"t": 1.0, "v": 9.0}]}  # what the dashboards still hold
    await h.start()
    assert h.rt.widget_series[h.node.id] == {}
