"""The calendar shape: a number per day."""

from __future__ import annotations

import pytest

from wirefly.charts import shapes
from wirefly.charts.shapes import CalendarShape


def test_days_merge_and_one_day_by_topic(opts) -> None:  # noqa: ANN001
    s = CalendarShape(opts())
    s.read({"payload": {"2026-11-25": 12.4, "2026-11-26": "9"}})
    s.read({"payload": {"2026-11-26": 10}})
    s.read({"topic": "2026-11-27", "payload": 3})
    assert s.snapshot() == {"days": {"2026-11-25": 12.4, "2026-11-26": 10.0, "2026-11-27": 3.0}}


@pytest.mark.parametrize(
    "msg",
    [{"payload": {"26/11/2026": 1}}, {"payload": {"2026-02-30": 1}}, {"payload": {"2026-11-26": "lots"}}, {"payload": 3}, {"topic": "today", "payload": 3}, {"topic": "2026-11-26", "payload": "x"}],
)
def test_bad_days(opts, msg) -> None:  # noqa: ANN001
    s = CalendarShape(opts())
    s.read({"payload": {"2026-01-01": 1}})
    with pytest.raises(ValueError):
        s.read(msg)
    assert s.snapshot() == {"days": {"2026-01-01": 1.0}}


def test_the_oldest_days_go_first(opts, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(shapes, "MAX_DAYS", 2)
    s = CalendarShape(opts())
    s.read({"payload": {"2026-01-03": 3, "2026-01-01": 1, "2026-01-02": 2}})
    assert s.snapshot() == {"days": {"2026-01-02": 2.0, "2026-01-03": 3.0}}


def test_reset_and_disk(opts) -> None:  # noqa: ANN001
    a = CalendarShape(opts())
    a.read({"payload": {"2026-01-01": 1}})
    b = CalendarShape(opts())
    b.from_disk(a.to_disk())
    assert b.snapshot() == a.snapshot()
    a.reset()
    assert a.snapshot() == {"days": {}}
