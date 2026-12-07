"""Shapes of chart data: how a Chart node reads its messages and keeps what it draws.

One class per form of data. `read(msg)` applies a message (a `ValueError` with a useful text when it does
not fit), `reset()` clears, `snapshot()` is what a non-streaming chart sends to the dashboard, and
`to_disk()` / `from_disk()` keep the data across restarts. The time shape streams: it sends each point
itself, through the node's `ui.append`.
"""

from __future__ import annotations

import datetime
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

MAX_SERIES = 20
MAX_LABELS = 500
MAX_CELLS = 10_000
MAX_DAYS = 3660
MAX_LINKS = 500

Points = list[dict[str, float]]


class NotANumber(ValueError):
    """A time chart got a payload that is not a number (the node shows a yellow status)."""


def number(value: Any) -> float | None:
    """A finite number, or numeric text, as a float; None otherwise (booleans are not numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def series_name(msg: dict[str, Any]) -> str:
    topic = msg.get("topic")
    return topic if isinstance(topic, str) else ""


def node_red_series(payload: Any) -> tuple[list[str], list[list[Any]], list[Any]] | None:
    """Node-RED's chart data, `[{series: [...], data: [[...], ...], labels: [...]}]`, or None."""
    if not (isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict)):
        return None
    d = payload[0]
    names, data = d.get("series"), d.get("data")
    if not (isinstance(names, list) and isinstance(data, list) and len(names) == len(data)):
        return None
    if not all(isinstance(rows, list) for rows in data):
        return None
    labels = d.get("labels") if isinstance(d.get("labels"), list) else []
    return [str(n) for n in names], data, labels


@dataclass
class ChartOpts:
    keep: int
    append: Callable[..., None]  # the node's ui.append
    set_series: Callable[[dict[str, Points]], None]  # the node's ui.set_series: replaces every series
    window: float | None = None
    aggregate: str = "none"  # none, avg, min, max, sum
    period: float = 60.0
    candle: bool = False
    clock: Callable[[], float] = field(default=time.time)


class Shape:
    name: ClassVar[str]
    streams: ClassVar[bool] = False

    def __init__(self, opts: ChartOpts) -> None:
        self.opts = opts

    def read(self, msg: dict[str, Any]) -> None:
        raise NotImplementedError

    def reset(self) -> None:
        raise NotImplementedError

    def snapshot(self) -> dict[str, Any]:
        raise NotImplementedError

    def to_disk(self) -> dict[str, Any]:
        return self.snapshot()

    def from_disk(self, data: dict[str, Any]) -> None:
        raise NotImplementedError


# ------------------------------------------------------------------ time


@dataclass
class _Bucket:
    start: float
    count: int
    total: float
    low: float
    high: float
    first: float
    last: float


class TimeShape(Shape):
    """Numbers over time: a point per message, in series named by `msg.topic` or by an object's keys."""

    name = "time"
    streams = True

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.series: dict[str, Points] = {}
        self.buckets: dict[str, _Bucket] = {}

    def read(self, msg: dict[str, Any]) -> None:
        payload = msg.get("payload")
        nr = node_red_series(payload)
        if nr is not None:
            self._replace(nr)
            return
        if isinstance(payload, dict):
            values = {str(k): number(v) for k, v in payload.items()}
            bad = [k for k, v in values.items() if v is None]
            if bad or not values:
                raise NotANumber(f"payload.{bad[0]} is not a number" if bad else "payload is not a number")
            self._room_for(list(values))
            for name, v in values.items():
                self._add(name, v)  # type: ignore[arg-type]
            return
        v = number(payload)
        if v is None:
            raise NotANumber("payload is not a number")
        name = series_name(msg)
        self._room_for([name])
        self._add(name, v)

    def _room_for(self, names: list[str]) -> None:
        new = {n for n in names if n not in self.series}
        if len(self.series) + len(new) > MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")

    def _add(self, name: str, v: float) -> None:
        now = self.opts.clock()
        o = self.opts
        if o.aggregate == "none" and not o.candle:
            point: dict[str, float] = {"t": now * 1000, "v": v}
            replace = False
        else:
            start = math.floor(now / o.period) * o.period
            b = self.buckets.get(name)
            replace = b is not None and b.start == start
            if b is None or not replace:
                b = self.buckets[name] = _Bucket(start, 0, 0.0, v, v, v, v)
            b.count += 1
            b.total += v
            b.low, b.high, b.last = min(b.low, v), max(b.high, v), v
            if o.candle:
                point = {"t": start * 1000, "o": b.first, "h": b.high, "l": b.low, "c": b.last}
            else:
                agg = {"avg": b.total / b.count, "min": b.low, "max": b.high, "sum": b.total}[o.aggregate]
                point = {"t": start * 1000, "v": agg}
        self._keep(name, point, replace, now)
        o.append(point, o.keep, name or None, replace=replace, window=o.window)

    def _keep(self, name: str, point: dict[str, float], replace: bool, now: float) -> None:
        points = self.series.setdefault(name, [])
        if replace and points:
            points[-1] = point
        else:
            points.append(point)
        if self.opts.window is not None:
            oldest = (now - self.opts.window) * 1000
            points[:] = [p for p in points[:-1] if p["t"] >= oldest] + points[-1:]  # never the newest
        del points[: -self.opts.keep]

    def _replace(self, nr: tuple[list[str], list[list[Any]], list[Any]]) -> None:
        names, data, _labels = nr
        if len(names) > MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")
        series: dict[str, Points] = {}
        for name, rows in zip(names, data, strict=True):
            points: Points = []
            for row in rows:
                t = number(row.get("x")) if isinstance(row, dict) else None
                v = number(row.get("y")) if isinstance(row, dict) else None
                if t is None or v is None:
                    raise ValueError(f"series {name!r}: each point is {{x: time in ms, y: number}}")
                points.append({"t": t, "v": v})
            series[name] = points[-self.opts.keep :]
        self.series, self.buckets = series, {}
        self.opts.set_series(series)

    def reset(self) -> None:
        self.series, self.buckets = {}, {}
        self.opts.set_series({})

    def snapshot(self) -> dict[str, Any]:
        return {}

    def to_disk(self) -> dict[str, Any]:
        return {"series": self.series}

    def from_disk(self, data: dict[str, Any]) -> None:
        series = data.get("series")
        if not isinstance(series, dict):
            raise ValueError("no series")
        if len(series) > MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")
        self.series = {str(k): [self._saved_point(p) for p in v][-self.opts.keep :] for k, v in series.items() if isinstance(v, list)}
        self.opts.set_series(self.series)

    @staticmethod
    def _saved_point(raw: Any) -> dict[str, float]:
        """A point of a saved file: {t, v} or a candle {t, o, h, l, c}, every field a number."""
        keys = ("t", "o", "h", "l", "c") if isinstance(raw, dict) and "o" in raw else ("t", "v")
        values = {k: number(raw.get(k)) if isinstance(raw, dict) else None for k in keys}
        if any(v is None for v in values.values()):
            raise ValueError(f"saved point {raw!r}: {', '.join(keys)} are numbers")
        return values  # type: ignore[return-value]


# ------------------------------------------------------------------ categories


class CategoryShape(Shape):
    """Values by label: `{label: number}`, or `{series: {label: number}}`, replace them all; a number with
    `msg.topic` sets that one label."""

    name = "categories"

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.series: dict[str, dict[str, float]] = {}
        self.labels: list[str] = []

    def read(self, msg: dict[str, Any]) -> None:
        payload = msg.get("payload")
        if not isinstance(payload, dict | list) and payload is not None:
            self._one_label(msg)
            return
        nr = node_red_series(payload)
        if nr is not None:
            series = self._from_node_red(nr)
        elif isinstance(payload, dict) and payload and all(isinstance(v, dict) for v in payload.values()):
            series = {str(k): self._values(str(k), v) for k, v in payload.items()}
        elif isinstance(payload, dict) and payload and not any(isinstance(v, dict) for v in payload.values()):
            series = {"": self._values("", payload)}
        else:
            raise ValueError('payload: {"label": number, ...}, or {"series": {"label": number, ...}, ...}')
        self._set(series)

    def _one_label(self, msg: dict[str, Any]) -> None:
        """`payload` a number and `msg.topic` its label: that label of the default series (Node-RED's way)."""
        label, v = msg.get("topic"), number(msg.get("payload"))
        if not isinstance(label, str) or not label:
            raise ValueError("payload: a number needs msg.topic, its label; or send {\"label\": number, ...}")
        if v is None:
            raise ValueError(f"payload: {msg.get('payload')!r} is not a number")
        values = dict(self.series.get("", {}))
        values[label] = v
        self._set({**self.series, "": values})

    @staticmethod
    def _values(name: str, values: dict[Any, Any]) -> dict[str, float]:
        out: dict[str, float] = {}
        for k, v in values.items():
            n = number(v)
            if n is None:
                where = f"{name}.{k}" if name else str(k)
                raise ValueError(f"payload.{where}: {v!r} is not a number")
            out[str(k)] = n
        return out

    @staticmethod
    def _from_node_red(nr: tuple[list[str], list[list[Any]], list[Any]]) -> dict[str, dict[str, float]]:
        names, data, labels = nr
        series: dict[str, dict[str, float]] = {}
        for name, row in zip(names, data, strict=True):
            if len(row) != len(labels):
                raise ValueError(f"series {name!r}: {len(row)} values for {len(labels)} labels")
            series[name] = CategoryShape._values(name, dict(zip((str(lb) for lb in labels), row, strict=True)))
        return series

    def _set(self, series: dict[str, dict[str, float]]) -> None:
        if len(series) > MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")
        labels = list(dict.fromkeys(k for values in series.values() for k in values))
        if len(labels) > MAX_LABELS:
            raise ValueError(f"{MAX_LABELS} labels at most")
        self.series, self.labels = series, labels

    def reset(self) -> None:
        self.series, self.labels = {}, []

    def snapshot(self) -> dict[str, Any]:
        return {"series": self.series, "labels": self.labels}

    def from_disk(self, data: dict[str, Any]) -> None:
        series = data.get("series")
        if not isinstance(series, dict):
            raise ValueError("no series")
        self._set({str(k): self._values(str(k), v) for k, v in series.items() if isinstance(v, dict)})


# ------------------------------------------------------------------ x / y


class XYShape(Shape):
    """Points (x, y), with a size for bubbles: `{x, y, size}` adds one to the series `msg.topic`, a list
    `[[x, y(, size)], ...]` replaces that series."""

    name = "xy"

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.series: dict[str, list[list[float]]] = {}

    @staticmethod
    def _point(raw: Any) -> list[float]:
        if isinstance(raw, dict):
            parts = [raw.get("x"), raw.get("y")] + ([raw["size"]] if "size" in raw else [])
        elif isinstance(raw, list) and len(raw) in (2, 3):
            parts = list(raw)
        else:
            raise ValueError("a point is {x, y} (and size), or [x, y] (or [x, y, size])")
        values = [number(v) for v in parts]
        if any(v is None for v in values):
            raise ValueError(f"point {raw!r}: x, y and size are numbers")
        return values  # type: ignore[return-value]

    def read(self, msg: dict[str, Any]) -> None:
        payload, name = msg.get("payload"), series_name(msg)
        if name not in self.series and len(self.series) >= MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")
        if isinstance(payload, list):
            points = [self._point(p) for p in payload]
            self.series[name] = points[-self.opts.keep :]
            return
        point = self._point(payload)
        points = self.series.setdefault(name, [])
        points.append(point)
        del points[: -self.opts.keep]

    def reset(self) -> None:
        self.series = {}

    def snapshot(self) -> dict[str, Any]:
        return {"series": self.series}

    def from_disk(self, data: dict[str, Any]) -> None:
        series = data.get("series")
        if not isinstance(series, dict):
            raise ValueError("no series")
        if len(series) > MAX_SERIES:
            raise ValueError(f"{MAX_SERIES} series at most")
        self.series = {str(k): [self._point(p) for p in v][-self.opts.keep :] for k, v in series.items() if isinstance(v, list)}


# ------------------------------------------------------------------ grid


class GridShape(Shape):
    """A value per cell, for heatmaps: `{x, y, value}` sets one, a list of them replaces all."""

    name = "grid"

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.cells: dict[tuple[str, str], float] = {}

    @staticmethod
    def _cell(raw: Any) -> tuple[str, str, float]:
        if not isinstance(raw, dict) or raw.get("x") is None or raw.get("y") is None:
            raise ValueError('a cell is {"x": ..., "y": ..., "value": number}')
        v = number(raw.get("value"))
        if v is None:
            raise ValueError(f"cell {raw!r}: value is a number")
        return str(raw["x"]), str(raw["y"]), v

    def read(self, msg: dict[str, Any]) -> None:
        payload = msg.get("payload")
        if isinstance(payload, list):
            cells = {(x, y): v for x, y, v in (self._cell(c) for c in payload)}
            if len(cells) > MAX_CELLS:
                raise ValueError(f"{MAX_CELLS} cells at most")
            self.cells = cells
            return
        x, y, v = self._cell(payload)
        if (x, y) not in self.cells and len(self.cells) >= MAX_CELLS:
            raise ValueError(f"{MAX_CELLS} cells at most")
        self.cells[(x, y)] = v

    def reset(self) -> None:
        self.cells = {}

    def snapshot(self) -> dict[str, Any]:
        return {
            "cells": [[x, y, v] for (x, y), v in self.cells.items()],
            "xs": list(dict.fromkeys(x for x, _ in self.cells)),
            "ys": list(dict.fromkeys(y for _, y in self.cells)),
        }

    def from_disk(self, data: dict[str, Any]) -> None:
        cells = data.get("cells")
        if not isinstance(cells, list):
            raise ValueError("no cells")
        if not all(isinstance(c, list) and len(c) == 3 for c in cells):
            raise ValueError("a saved cell is [x, y, value]")
        if len(cells) > MAX_CELLS:
            raise ValueError(f"{MAX_CELLS} cells at most")
        self.cells = {(x, y): v for x, y, v in (self._cell({"x": c[0], "y": c[1], "value": c[2]}) for c in cells)}


# ------------------------------------------------------------------ calendar


def _date(key: Any) -> str:
    if not isinstance(key, str):
        raise ValueError(f"date {key!r}: write it YYYY-MM-DD, such as 2026-11-26")
    try:
        datetime.date.fromisoformat(key)
    except ValueError:
        raise ValueError(f"date {key!r}: write it YYYY-MM-DD, such as 2026-11-26") from None
    if len(key) != 10:
        raise ValueError(f"date {key!r}: write it YYYY-MM-DD, such as 2026-11-26")
    return key


class CalendarShape(Shape):
    """A number per day: `{"2026-11-26": 12.4, ...}` merges days; `topic` a date and a number sets one."""

    name = "calendar"

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.days: dict[str, float] = {}

    @staticmethod
    def _value(day: str, raw: Any) -> float:
        v = number(raw)
        if v is None:
            raise ValueError(f"{day}: {raw!r} is not a number")
        return v

    def read(self, msg: dict[str, Any]) -> None:
        payload, topic = msg.get("payload"), msg.get("topic")
        if isinstance(payload, dict):
            new = {_date(k): self._value(k, v) for k, v in payload.items()}
        elif isinstance(topic, str) and topic:
            day = _date(topic)
            new = {day: self._value(day, payload)}
        else:
            raise ValueError('payload: {"2026-11-26": number, ...}, or topic a date and payload a number')
        days = {**self.days, **new}
        self.days = dict(sorted(days.items())[-MAX_DAYS:])

    def reset(self) -> None:
        self.days = {}

    def snapshot(self) -> dict[str, Any]:
        return {"days": self.days}

    def from_disk(self, data: dict[str, Any]) -> None:
        days = data.get("days")
        if not isinstance(days, dict):
            raise ValueError("no days")
        self.days = {}
        self.read({"payload": days})


# ------------------------------------------------------------------ links


class LinkShape(Shape):
    """Flows between nodes, for sankey charts: `[{from, to, value}, ...]` replaces them all, one
    `{from, to, value}` sets the link of that pair."""

    name = "links"

    def __init__(self, opts: ChartOpts) -> None:
        super().__init__(opts)
        self.links: dict[tuple[str, str], float] = {}

    @staticmethod
    def _link(raw: Any) -> tuple[str, str, float]:
        if not isinstance(raw, dict):
            raise ValueError('a link is {"from": "Solar", "to": "House", "value": 3}')
        src, dst, v = raw.get("from"), raw.get("to"), number(raw.get("value"))
        if not isinstance(src, str) or not isinstance(dst, str) or not src or not dst:
            raise ValueError(f"link {raw!r}: from and to are names")
        if src == dst:
            raise ValueError(f"link {raw!r}: a link from {src!r} to itself")
        if v is None or v < 0:
            raise ValueError(f"link {raw!r}: value is a number, 0 or more")
        return src, dst, v

    def read(self, msg: dict[str, Any]) -> None:
        payload = msg.get("payload")
        if isinstance(payload, list):
            links = {(a, b): v for a, b, v in (self._link(x) for x in payload)}
            if len(links) > MAX_LINKS:
                raise ValueError(f"{MAX_LINKS} links at most")
        else:
            a, b, v = self._link(payload)
            if (a, b) not in self.links and len(self.links) >= MAX_LINKS:
                raise ValueError(f"{MAX_LINKS} links at most")
            links = {**self.links, (a, b): v}
        self._no_cycle(links)
        self.links = links

    @staticmethod
    def _no_cycle(links: dict[tuple[str, str], float]) -> None:
        """A sankey flows one way: a path that comes back (House → Grid → House) cannot be drawn."""
        out: dict[str, list[str]] = {}
        for a, b in links:
            out.setdefault(a, []).append(b)
        state: dict[str, int] = {}  # 1 on the current path, 2 done

        def visit(n: str) -> None:
            state[n] = 1
            for m in out.get(n, []):
                if state.get(m) == 1:
                    raise ValueError(f"links make a cycle through {m!r} → {n!r}: a sankey flows one way")
                if m not in state:
                    visit(m)
            state[n] = 2

        for n in list(out):
            if n not in state:
                visit(n)

    def reset(self) -> None:
        self.links = {}

    def snapshot(self) -> dict[str, Any]:
        return {"links": [{"from": a, "to": b, "value": v} for (a, b), v in self.links.items()]}

    def from_disk(self, data: dict[str, Any]) -> None:
        links = data.get("links")
        if not isinstance(links, list):
            raise ValueError("no links")
        self.links = {}
        self.read({"payload": links})


SHAPES: dict[str, type[Shape]] = {s.name: s for s in (TimeShape, CategoryShape, XYShape, GridShape, CalendarShape, LinkShape)}
