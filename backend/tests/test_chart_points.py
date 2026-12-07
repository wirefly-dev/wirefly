"""Chart points: series of points per widget, sent to the dashboard by `point` events.

`self.ui.append(value, keep)` adds a point to the default series `""`; a series name, `replace` (the point
replaces the last one of its series) and `window` (seconds: older points are dropped) are for the Chart node.
"""

from __future__ import annotations

from unittest.mock import ANY

import pytest

from wirefly.registry import default_registry
from wirefly.runtime import Runtime
from wirefly.testing import NodeHarness
from wirefly.node import Node


@pytest.fixture
def rt() -> Runtime:
    return Runtime(default_registry())


def drain(q) -> list[dict]:  # noqa: ANN001
    out = []
    while not q.empty():
        ev = q.get_nowait()
        if ev.get("t") == "point":
            out.append(ev)
    return out


def test_default_series_and_event_shape(rt: Runtime) -> None:
    q = rt.bus.subscribe()
    rt.append_widget_point("n", 1.0, keep=5)
    assert rt.widget_series["n"] == {"": [{"t": ANY, "v": 1.0}]}
    (ev,) = drain(q)
    assert ev == {"t": "point", "node": "n", "point": {"t": ANY, "v": 1.0}, "keep": 5}


def test_named_series_kept_apart_and_keep_per_series(rt: Runtime) -> None:
    q = rt.bus.subscribe()
    for v in (1, 2, 3):
        rt.append_widget_point("n", v, keep=2, series="a")
    rt.append_widget_point("n", 9, keep=2, series="b")
    assert [p["v"] for p in rt.widget_series["n"]["a"]] == [2, 3]
    assert [p["v"] for p in rt.widget_series["n"]["b"]] == [9]
    assert drain(q)[-1]["s"] == "b"


def test_replace_swaps_the_last_point(rt: Runtime) -> None:
    q = rt.bus.subscribe()
    rt.append_widget_point("n", 1, keep=5)
    rt.append_widget_point("n", 2, keep=5, replace=True)
    assert [p["v"] for p in rt.widget_series["n"][""]] == [2]
    assert drain(q)[-1]["replace"] is True


def test_replace_on_an_empty_series_adds(rt: Runtime) -> None:
    rt.append_widget_point("n", 4, keep=5, replace=True)
    assert [p["v"] for p in rt.widget_series["n"][""]] == [4]


def test_window_drops_old_points(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
    q = rt.bus.subscribe()
    now = [1000.0]
    monkeypatch.setattr("wirefly.runtime.time.time", lambda: now[0])
    rt.append_widget_point("n", 1, keep=50, window=10)
    now[0] += 6
    rt.append_widget_point("n", 2, keep=50, window=10)
    now[0] += 6
    rt.append_widget_point("n", 3, keep=50, window=10)
    assert [p["v"] for p in rt.widget_series["n"][""]] == [2, 3]
    assert drain(q)[-1]["window"] == 10


def test_candle_point_kept_as_given(rt: Runtime) -> None:
    rt.append_widget_point("n", {"t": 5.0, "o": 1, "h": 3, "l": 0.5, "c": 2}, keep=5)
    assert rt.widget_series["n"][""] == [{"t": 5.0, "o": 1, "h": 3, "l": 0.5, "c": 2}]
    rt.append_widget_point("n", {"o": 1, "h": 1, "l": 1, "c": 1}, keep=5)
    assert rt.widget_series["n"][""][-1]["t"] > 0  # the time is added when missing


def test_snapshot_series_by_series(rt: Runtime) -> None:
    rt.append_widget_point("n", 1, keep=5, series="a")
    rt.append_widget_point("n", 2, keep=5)
    assert rt.snapshot()["series"] == {"n": {"a": [{"t": ANY, "v": 1.0}], "": [{"t": ANY, "v": 2.0}]}}


class Meter(Node):
    type = "test-meter"
    widget = "chart"

    async def on_message(self, msg, send):  # noqa: ANN001, ANN201
        self.ui.append(msg["payload"], keep=2)


async def test_studio_style_append_still_works() -> None:
    h = NodeHarness(Meter)
    for v in (1, 2, 3):
        await h.input({"payload": v})
    assert [p["v"] for p in h.rt.widget_series["n1"][""]] == [2, 3]


async def test_handle_passes_series_replace_and_window() -> None:
    h = NodeHarness(Meter)
    h.node.ui.append(1.0, keep=5, series="x")
    h.node.ui.append(2.0, keep=5, series="x", replace=True, window=60)
    assert [p["v"] for p in h.rt.widget_series["n1"]["x"]] == [2.0]


def test_set_series_replaces_every_series_and_says_so(rt: Runtime) -> None:
    q = rt.bus.subscribe()
    rt.append_widget_point("n", 1, keep=5, series="a")
    rt.set_widget_series("n", {"b": [{"t": 1.0, "v": 2.0}]})
    assert rt.widget_series["n"] == {"b": [{"t": 1.0, "v": 2.0}]}
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert events[-1] == {"t": "series", "node": "n", "series": {"b": [{"t": 1.0, "v": 2.0}]}}
    rt.set_widget_series("n", {})
    assert rt.widget_series["n"] == {}


async def test_handle_set_series() -> None:
    h = NodeHarness(Meter)
    h.node.ui.append(1.0)
    h.node.ui.set_series({})
    assert h.rt.widget_series["n1"] == {}


def test_window_never_drops_the_newest_point(rt: Runtime) -> None:
    rt.append_widget_point("n", {"t": 0.0, "v": 1.0}, keep=5, window=10)  # a period that started long ago
    assert [p["v"] for p in rt.widget_series["n"][""]] == [1.0]
