"""Shapes are driven with a fake clock and record what they send to the dashboard."""

from __future__ import annotations

from typing import Any

import pytest

from wirefly.charts.shapes import ChartOpts


class Recorder:
    """What a shape sends: points (`ui.append`) and whole series (`ui.set_series`)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.points: list[dict[str, Any]] = []
        self.replaced: list[dict[str, Any]] = []

    def clock(self) -> float:
        return self.now

    def append(self, point: Any, keep: int = 50, series: str | None = None, *, replace: bool = False, window: float | None = None) -> None:
        self.points.append({"point": point, "keep": keep, "series": series or "", "replace": replace, "window": window})

    def set_series(self, series: dict[str, list[dict[str, float]]]) -> None:
        self.replaced.append(series)


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


@pytest.fixture
def opts(rec: Recorder):  # noqa: ANN201
    def make(**kw: Any) -> ChartOpts:
        base: dict[str, Any] = {"keep": 40, "append": rec.append, "set_series": rec.set_series, "clock": rec.clock}
        return ChartOpts(**{**base, **kw})

    return make
