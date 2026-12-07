"""The links shape: flows between nodes, for sankey charts."""

from __future__ import annotations

import pytest

from wirefly.charts import shapes
from wirefly.charts.shapes import LinkShape


def test_a_list_replaces_and_one_link_sets_its_pair(opts) -> None:  # noqa: ANN001
    s = LinkShape(opts())
    s.read({"payload": [{"from": "Solar", "to": "House", "value": 3}, {"from": "Solar", "to": "Battery", "value": "1.5"}]})
    s.read({"payload": {"from": "Solar", "to": "House", "value": 4}})
    s.read({"payload": {"from": "Grid", "to": "House", "value": 2}})
    assert s.snapshot() == {"links": [{"from": "Solar", "to": "House", "value": 4.0}, {"from": "Solar", "to": "Battery", "value": 1.5}, {"from": "Grid", "to": "House", "value": 2.0}]}


@pytest.mark.parametrize(
    "payload",
    [3, {"from": "a", "to": "b"}, {"from": "a", "to": "a", "value": 1}, {"from": "a", "to": "b", "value": -1}, {"from": "", "to": "b", "value": 1}, {"from": "a", "to": "b", "value": "x"}, [{"from": "a"}], None],
)
def test_bad_links(opts, payload) -> None:  # noqa: ANN001
    s = LinkShape(opts())
    s.read({"payload": {"from": "a", "to": "b", "value": 1}})
    with pytest.raises(ValueError):
        s.read({"payload": payload})
    assert s.snapshot()["links"] == [{"from": "a", "to": "b", "value": 1.0}]


def test_link_limit(opts, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(shapes, "MAX_LINKS", 2)
    s = LinkShape(opts())
    with pytest.raises(ValueError, match="2 links"):
        s.read({"payload": [{"from": "a", "to": f"b{i}", "value": 1} for i in range(3)]})


def test_reset_and_disk(opts) -> None:  # noqa: ANN001
    a = LinkShape(opts())
    a.read({"payload": {"from": "a", "to": "b", "value": 1}})
    b = LinkShape(opts())
    b.from_disk(a.to_disk())
    assert b.snapshot() == a.snapshot()
    a.reset()
    assert a.snapshot() == {"links": []}


@pytest.mark.parametrize(
    "links",
    [
        [{"from": "House", "to": "Grid", "value": 2}, {"from": "Grid", "to": "House", "value": 1}],
        [{"from": "a", "to": "b", "value": 1}, {"from": "b", "to": "c", "value": 1}, {"from": "c", "to": "a", "value": 1}],
    ],
)
def test_a_cycle_is_refused(opts, links) -> None:  # noqa: ANN001
    s = LinkShape(opts())
    with pytest.raises(ValueError, match="cycle"):
        s.read({"payload": links})
    s.read({"payload": links[:1]})
    with pytest.raises(ValueError, match="cycle"):
        for link in links[1:]:
            s.read({"payload": link})
