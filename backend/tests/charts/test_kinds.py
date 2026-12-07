"""The table of chart kinds: each kind belongs to a shape that exists."""

from __future__ import annotations

from wirefly.charts.kinds import KINDS
from wirefly.charts.shapes import SHAPES


def test_every_kind_has_a_shape_and_a_label() -> None:
    for name, kind in KINDS.items():
        assert kind.shape in SHAPES, name
        assert kind.label and kind.family


def test_the_kinds_of_saved_flows_are_time_kinds() -> None:
    assert [KINDS[k].shape for k in ("line", "area", "bar")] == ["time"] * 3


def test_lot_one_kinds() -> None:
    assert {"line", "step", "area", "stacked-area", "bar", "scatter-time"} <= KINDS.keys()
    assert {"bars", "hbars", "grouped-bars", "stacked-bars", "pie", "donut", "radar"} <= KINDS.keys()
    assert {k for k, v in KINDS.items() if v.shape == "categories"} >= {"pie", "radar"}


def test_lot_two_kinds() -> None:
    assert {k: KINDS[k].shape for k in ("scatter", "bubble", "xy-line", "heatmap", "calendar", "histogram")} == {
        "scatter": "xy", "bubble": "xy", "xy-line": "xy", "heatmap": "grid", "calendar": "calendar", "histogram": "time"}


def test_lot_three_kinds() -> None:
    assert {k: KINDS[k].shape for k in ("boxplot", "candlestick", "sankey", "funnel", "treemap")} == {
        "boxplot": "time", "candlestick": "time", "sankey": "links", "funnel": "categories", "treemap": "categories"}
