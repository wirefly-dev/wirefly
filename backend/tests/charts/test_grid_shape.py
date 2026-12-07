"""The grid shape: a value per cell (x, y), for heatmaps."""

from __future__ import annotations

import pytest

from wirefly.charts import shapes
from wirefly.charts.shapes import GridShape


def test_cells_set_and_labels_in_order(opts) -> None:  # noqa: ANN001
    s = GridShape(opts())
    s.read({"payload": {"x": "08:00", "y": "Mon", "value": 3}})
    s.read({"payload": {"x": "09:00", "y": "Mon", "value": "4"}})
    s.read({"payload": {"x": "08:00", "y": "Mon", "value": 5}})
    s.read({"payload": {"x": 10, "y": "Tue", "value": 1}})
    assert s.snapshot() == {"cells": [["08:00", "Mon", 5.0], ["09:00", "Mon", 4.0], ["10", "Tue", 1.0]], "xs": ["08:00", "09:00", "10"], "ys": ["Mon", "Tue"]}


def test_a_list_replaces_all(opts) -> None:  # noqa: ANN001
    s = GridShape(opts())
    s.read({"payload": {"x": "a", "y": "b", "value": 1}})
    s.read({"payload": [{"x": "c", "y": "d", "value": 2}]})
    assert s.snapshot() == {"cells": [["c", "d", 2.0]], "xs": ["c"], "ys": ["d"]}


@pytest.mark.parametrize("payload", [3, {"x": 1, "y": 2}, {"x": 1, "y": 2, "value": "hot"}, {"x": None, "y": 2, "value": 1}, [3], None])
def test_bad_cells(opts, payload) -> None:  # noqa: ANN001
    with pytest.raises(ValueError):
        GridShape(opts()).read({"payload": payload})


def test_cell_limit(opts, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(shapes, "MAX_CELLS", 3)
    s = GridShape(opts())
    with pytest.raises(ValueError, match="3 cells"):
        s.read({"payload": [{"x": i, "y": 0, "value": 1} for i in range(4)]})
    for i in range(3):
        s.read({"payload": {"x": i, "y": 0, "value": 1}})
    with pytest.raises(ValueError, match="3 cells"):
        s.read({"payload": {"x": 9, "y": 0, "value": 1}})


def test_reset_and_disk(opts) -> None:  # noqa: ANN001
    a = GridShape(opts())
    a.read({"payload": {"x": "a", "y": "b", "value": 1}})
    b = GridShape(opts())
    b.from_disk(a.to_disk())
    assert b.snapshot() == a.snapshot()
    a.reset()
    assert a.snapshot() == {"cells": [], "xs": [], "ys": []}


def test_a_saved_file_over_the_limit_or_malformed_is_refused(opts, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(shapes, "MAX_CELLS", 1)
    with pytest.raises(ValueError, match="1 cells"):
        GridShape(opts()).from_disk({"cells": [["a", "b", 1], ["c", "d", 2]]})
    with pytest.raises(ValueError):
        GridShape(opts()).from_disk({"cells": [["a", "b"]]})
