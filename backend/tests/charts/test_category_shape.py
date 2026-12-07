"""The categories shape: values by label, in one or several series, replaced by each message."""

from __future__ import annotations

import pytest

from wirefly.charts.shapes import CategoryShape


def test_one_series(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": {"Salon": 21, "Cuisine": "19.5"}})
    assert s.snapshot() == {"series": {"": {"Salon": 21.0, "Cuisine": 19.5}}, "labels": ["Salon", "Cuisine"]}


def test_several_series_keep_the_labels_in_order(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": {"2025": {"Jan": 1, "Feb": 2}, "2026": {"Feb": 3, "Mar": 4}}})
    assert s.snapshot()["labels"] == ["Jan", "Feb", "Mar"]
    assert s.snapshot()["series"]["2026"] == {"Feb": 3.0, "Mar": 4.0}


def test_each_message_replaces(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": {"a": 1}})
    s.read({"payload": {"b": 2}})
    assert s.snapshot() == {"series": {"": {"b": 2.0}}, "labels": ["b"]}


def test_node_red_form(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": [{"series": ["A", "B"], "data": [[1, 2], [3, 4]], "labels": ["x", "y"]}]})
    assert s.snapshot() == {"series": {"A": {"x": 1.0, "y": 2.0}, "B": {"x": 3.0, "y": 4.0}}, "labels": ["x", "y"]}


@pytest.mark.parametrize(
    "payload",
    [None, "text", [], {"a": "hot"}, {"a": True}, {"a": float("nan")}, {"s": {"a": "x"}}, {"a": 1, "s": {"b": 2}},
     [{"series": ["A"], "data": [[1, 2]], "labels": ["x"]}]],
)
def test_bad_payloads(opts, payload) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": {"keep": 1}})
    with pytest.raises(ValueError):
        s.read({"payload": payload})
    assert s.snapshot()["series"] == {"": {"keep": 1.0}}  # unchanged


def test_limits(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    with pytest.raises(ValueError, match="500"):
        s.read({"payload": {f"l{i}": i for i in range(501)}})
    with pytest.raises(ValueError, match="20 series"):
        s.read({"payload": {f"s{i}": {"a": 1} for i in range(21)}})


def test_reset_and_disk(opts) -> None:  # noqa: ANN001
    a = CategoryShape(opts())
    a.read({"payload": {"a": 1}})
    b = CategoryShape(opts())
    b.from_disk(a.to_disk())
    assert b.snapshot() == a.snapshot()
    a.reset()
    assert a.snapshot() == {"series": {}, "labels": []}


def test_a_number_with_a_topic_sets_that_label(opts) -> None:  # noqa: ANN001
    s = CategoryShape(opts())
    s.read({"payload": {"a": 1}})
    s.read({"topic": "b", "payload": "2"})
    s.read({"topic": "a", "payload": 5})
    assert s.snapshot() == {"series": {"": {"a": 5.0, "b": 2.0}}, "labels": ["a", "b"]}


def test_a_number_without_a_topic_is_an_error(opts) -> None:  # noqa: ANN001
    with pytest.raises(ValueError, match="topic"):
        CategoryShape(opts()).read({"payload": 3})
