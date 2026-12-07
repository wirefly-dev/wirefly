"""The time shape: numbers over time, in series, maybe aggregated per period."""

from __future__ import annotations

import pytest

from wirefly.charts.shapes import NotANumber, TimeShape


def values(rec, series: str = "") -> list[float]:  # noqa: ANN001
    return [p["point"]["v"] for p in rec.points if p["series"] == series]


@pytest.mark.parametrize("payload", [21.5, "21.5", 3, " 7 "])
def test_numbers_and_numeric_text(opts, rec, payload) -> None:  # noqa: ANN001
    TimeShape(opts()).read({"payload": payload})
    assert values(rec) == [float(str(payload).strip())]
    assert rec.points[0]["point"]["t"] == 1000.0 * 1000


@pytest.mark.parametrize("payload", ["warm", float("nan"), float("inf"), True, None, [1], {"a": "x"}])
def test_not_numbers(opts, rec, payload) -> None:  # noqa: ANN001
    with pytest.raises(NotANumber):
        TimeShape(opts()).read({"payload": payload})
    assert rec.points == []


def test_topic_names_the_series(opts, rec) -> None:  # noqa: ANN001
    s = TimeShape(opts())
    s.read({"payload": 1, "topic": "salon"})
    s.read({"payload": 2, "topic": ""})
    s.read({"payload": 3, "topic": 7})  # not a text: the default series
    assert values(rec, "salon") == [1.0] and values(rec) == [2.0, 3.0]


def test_an_object_gives_one_point_per_series(opts, rec) -> None:  # noqa: ANN001
    TimeShape(opts()).read({"payload": {"temp": 21, "hum": "40"}})
    assert values(rec, "temp") == [21.0] and values(rec, "hum") == [40.0]


def test_keep_and_window_reach_the_dashboard(opts, rec) -> None:  # noqa: ANN001
    TimeShape(opts(keep=7, window=60)).read({"payload": 1})
    assert (rec.points[0]["keep"], rec.points[0]["window"]) == (7, 60)


def test_twenty_series_at_most(opts) -> None:  # noqa: ANN001
    s = TimeShape(opts())
    for i in range(20):
        s.read({"payload": i, "topic": f"s{i}"})
    with pytest.raises(ValueError, match="20 series at most"):
        s.read({"payload": 1, "topic": "one more"})
    s.read({"payload": 1, "topic": "s3"})  # a known series is still fine


@pytest.mark.parametrize(("how", "expected"), [("avg", [1.0, 2.0, 2.0]), ("min", [1.0, 1.0, 1.0]), ("max", [1.0, 3.0, 3.0]), ("sum", [1.0, 4.0, 6.0])])
def test_aggregate_updates_the_period_then_starts_a_new_one(opts, rec, how, expected) -> None:  # noqa: ANN001
    s = TimeShape(opts(aggregate=how, period=60))
    rec.now = 1200.0  # period 1200..1260
    for v in (1, 3, 2):
        s.read({"payload": v})
        rec.now += 10
    assert values(rec) == expected
    assert [p["replace"] for p in rec.points] == [False, True, True]
    assert {p["point"]["t"] for p in rec.points} == {1200.0 * 1000}  # the period's start
    rec.now = 1265.0
    s.read({"payload": 9})
    assert rec.points[-1]["replace"] is False and rec.points[-1]["point"] == {"t": 1260.0 * 1000, "v": 9.0}


def test_candles(opts, rec) -> None:  # noqa: ANN001
    s = TimeShape(opts(candle=True, period=60))
    rec.now = 1200.0
    for v in (5, 8, 2, 4):
        s.read({"payload": v})
    assert rec.points[-1]["point"] == {"t": 1200.0 * 1000, "o": 5.0, "h": 8.0, "l": 2.0, "c": 4.0}
    assert rec.points[-1]["replace"] is True


def test_node_red_form_replaces_everything(opts, rec) -> None:  # noqa: ANN001
    s = TimeShape(opts())
    s.read({"payload": 1})
    s.read({"payload": [{"series": ["A", "B"], "data": [[{"x": 1000, "y": 1}, {"x": 2000, "y": 2}], [{"x": 1000, "y": 5}]], "labels": [""]}]})
    assert rec.replaced[-1] == {"A": [{"t": 1000.0, "v": 1.0}, {"t": 2000.0, "v": 2.0}], "B": [{"t": 1000.0, "v": 5.0}]}
    assert s.to_disk()["series"] == rec.replaced[-1]


def test_node_red_form_must_hold_numbers(opts) -> None:  # noqa: ANN001
    with pytest.raises(ValueError):
        TimeShape(opts()).read({"payload": [{"series": ["A"], "data": [[{"x": 1, "y": "hot"}]]}]})


def test_reset_clears(opts, rec) -> None:  # noqa: ANN001
    s = TimeShape(opts())
    s.read({"payload": 1, "topic": "a"})
    s.reset()
    assert rec.replaced[-1] == {} and s.to_disk()["series"] == {}
    for i in range(20):
        s.read({"payload": i, "topic": f"s{i}"})  # the series count starts again


def test_disk_round_trip(opts, rec) -> None:  # noqa: ANN001
    a = TimeShape(opts(keep=3))
    for v in (1, 2, 3, 4):
        a.read({"payload": v, "topic": "x"})
    b = TimeShape(opts(keep=3))
    b.from_disk(a.to_disk())
    assert [p["v"] for p in b.to_disk()["series"]["x"]] == [2.0, 3.0, 4.0]
    assert rec.replaced[-1] == b.to_disk()["series"]  # restored points go to the dashboard


def test_a_period_longer_than_the_window_still_shows(opts, rec) -> None:  # noqa: ANN001
    s = TimeShape(opts(aggregate="avg", period=3600, window=120))
    rec.now = 7200.0 + 1800
    s.read({"payload": 2})
    assert [p["v"] for p in s.to_disk()["series"][""]] == [2.0]


@pytest.mark.parametrize(
    "saved",
    [
        {"series": {"": [{"v": 1}]}},
        {"series": {"": [{"t": "x", "v": 1}]}},
        {"series": {"": [{"t": 1, "v": "hot"}]}},
        {"series": {"": [{"t": 1, "o": 1, "h": 2}]}},
        {"series": {f"s{i}": [{"t": 1, "v": 1}] for i in range(21)}},
    ],
)
def test_a_bad_saved_file_is_refused(opts, saved) -> None:  # noqa: ANN001
    with pytest.raises(ValueError):
        TimeShape(opts()).from_disk(saved)


def test_saved_candles_and_values_are_kept(opts) -> None:  # noqa: ANN001
    s = TimeShape(opts())
    s.from_disk({"series": {"": [{"t": 1, "v": "2"}], "c": [{"t": 1, "o": 1, "h": 2, "l": 0, "c": 1}]}})
    assert s.to_disk()["series"] == {"": [{"t": 1.0, "v": 2.0}], "c": [{"t": 1.0, "o": 1.0, "h": 2.0, "l": 0.0, "c": 1.0}]}
