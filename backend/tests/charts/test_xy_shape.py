"""The xy shape: points (x, y), and a size for bubbles, in series named by msg.topic."""

from __future__ import annotations

import pytest

from wirefly.charts.shapes import XYShape


def test_points_append_per_series(opts) -> None:  # noqa: ANN001
    s = XYShape(opts(keep=2))
    for x in (1, 2, 3):
        s.read({"payload": {"x": x, "y": x * 10}})
    s.read({"topic": "b", "payload": {"x": "1.5", "y": 2, "size": 4}})
    assert s.snapshot() == {"series": {"": [[2.0, 20.0], [3.0, 30.0]], "b": [[1.5, 2.0, 4.0]]}}


def test_a_list_replaces_the_series(opts) -> None:  # noqa: ANN001
    s = XYShape(opts())
    s.read({"payload": {"x": 1, "y": 1}})
    s.read({"payload": [[5, 6], [7, 8, 2]]})
    assert s.snapshot()["series"][""] == [[5.0, 6.0], [7.0, 8.0, 2.0]]


@pytest.mark.parametrize("payload", [3, "x", {"x": 1}, {"x": "a", "y": 1}, {"x": 1, "y": 2, "size": "big"}, [[1]], [["a", 1]], None])
def test_bad_points(opts, payload) -> None:  # noqa: ANN001
    s = XYShape(opts())
    s.read({"payload": {"x": 0, "y": 0}})
    with pytest.raises(ValueError):
        s.read({"payload": payload})
    assert s.snapshot()["series"][""] == [[0.0, 0.0]]


def test_twenty_series_at_most(opts) -> None:  # noqa: ANN001
    s = XYShape(opts())
    for i in range(20):
        s.read({"topic": f"s{i}", "payload": {"x": 1, "y": 1}})
    with pytest.raises(ValueError, match="20 series"):
        s.read({"topic": "more", "payload": {"x": 1, "y": 1}})


def test_reset_and_disk(opts) -> None:  # noqa: ANN001
    a = XYShape(opts())
    a.read({"payload": {"x": 1, "y": 2}})
    b = XYShape(opts())
    b.from_disk(a.to_disk())
    assert b.snapshot() == a.snapshot()
    a.reset()
    assert a.snapshot() == {"series": {}}


def test_a_saved_file_with_too_many_series_is_refused(opts) -> None:  # noqa: ANN001
    with pytest.raises(ValueError, match="20 series"):
        XYShape(opts()).from_disk({"series": {f"s{i}": [[1, 1]] for i in range(21)}})
