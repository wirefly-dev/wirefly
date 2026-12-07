"""Tests for the Sort node: a list in a message, or a sequence of messages (Node-RED's msg.parts)."""

import pytest

from wirefly.nodes._seq import new_parts
from wirefly.nodes.sequence import MAX_WAITING, Join, Split
from wirefly.nodes.sort import Sort
from wirefly.testing import NodeHarness

SEQUENCE = {"target": "a sequence of messages"}


async def collect(cls, config: dict, msgs: list[dict]) -> list[dict]:
    """Feed the messages to one node, in order; return what it sent."""
    h = NodeHarness(cls, config)
    await h.start()
    for msg in msgs:
        await h.input(msg)
    assert all(out == 0 for out, _ in h.sent)
    return [msg for _, msg in h.sent]


async def fails(cls, config: dict, msg: dict, exc=ValueError) -> None:
    h = NodeHarness(cls, config)
    await h.start()
    with pytest.raises(exc):
        await h.input(msg)
    assert h.sent == []


async def split(config: dict, value) -> list[dict]:
    return await collect(Split, config, [{"payload": value}])


def ids(msgs: list[dict]) -> set[str]:
    return {m["parts"]["id"] for m in msgs}


# ---------------------------------------------------------------- list in the message


async def test_sort_list_ascending_descending():
    asc = await collect(Sort, {}, [{"payload": [3, 1, 2]}])
    assert [m["payload"] for m in asc] == [[1, 2, 3]]
    desc = await collect(Sort, {"order": "descending"}, [{"payload": [3, 1, 2]}])
    assert [m["payload"] for m in desc] == [[3, 2, 1]]


async def test_sort_list_by_key():
    out = await collect(Sort, {"key": "t"}, [{"payload": [{"t": 3}, {"t": 1}]}])
    assert [m["payload"] for m in out] == [[{"t": 1}, {"t": 3}]]


async def test_sort_as_numbers():
    msgs = [{"payload": ["10", "9", "1"]}]
    numeric = await collect(Sort, {"as_numbers": True}, msgs)
    assert numeric[0]["payload"] == ["1", "9", "10"]
    text = await collect(Sort, {}, msgs)
    assert text[0]["payload"] == ["1", "10", "9"]


async def test_sort_missing_key_last():
    msgs = [{"payload": [{"t": 2}, {"x": 1}, {"t": 1}]}]
    asc = await collect(Sort, {"key": "t"}, msgs)
    assert asc[0]["payload"] == [{"t": 1}, {"t": 2}, {"x": 1}]
    desc = await collect(Sort, {"key": "t", "order": "descending"}, msgs)
    assert desc[0]["payload"] == [{"t": 2}, {"t": 1}, {"x": 1}]


async def test_sort_mixed_types_never_raise():
    values = [3, "a", None, 1.5, {"x": 1}]
    for config in ({}, {"as_numbers": True}, {"order": "descending"}, {"as_numbers": True, "order": "descending"}):
        [out] = await collect(Sort, config, [{"payload": values}])
        assert len(out["payload"]) == len(values)
    [out] = await collect(Sort, {}, [{"payload": values}])
    assert out["payload"] == [1.5, 3, "a", None, {"x": 1}]

    keyed = [{"t": 3}, {"t": "a"}, {"x": 1}, {"t": None}, {"t": 1.5}]
    [by_key] = await collect(Sort, {"key": "t"}, [{"payload": keyed}])
    assert by_key["payload"] == [{"t": 1.5}, {"t": 3}, {"t": "a"}, {"t": None}, {"x": 1}]


async def test_sort_property_not_a_list_raises():
    await fails(Sort, {}, {"payload": "abc"})
    await fails(Sort, {}, {})


# ---------------------------------------------------------------- sequence of messages


async def test_sort_sequence():
    parts = await split({}, [3, 1, 2])
    out = await collect(Sort, SEQUENCE, parts)
    assert [m["payload"] for m in out] == [1, 2, 3]
    assert [m["parts"]["index"] for m in out] == [0, 1, 2]
    assert ids(out) == ids(parts)
    assert {m["parts"]["count"] for m in out} == {3}


async def test_sort_sequence_by_key():
    msgs = [
        {"payload": 1, "topic": "b", "parts": new_parts("s", 0, 3, "array", len=1)},
        {"payload": 2, "topic": "a", "parts": new_parts("s", 1, 3, "array", len=1)},
        {"payload": 3, "topic": "c", "parts": new_parts("s", 2, 3, "array", len=1)},
    ]
    out = await collect(Sort, {**SEQUENCE, "key": "msg.topic"}, msgs)
    assert [m["payload"] for m in out] == [2, 1, 3]


async def test_sort_sequence_duplicate_index():
    def part(index: int, payload: int) -> dict:
        return {"payload": payload, "parts": new_parts("s", index, 3, "array", len=1)}

    h = NodeHarness(Sort, SEQUENCE)
    await h.start()
    await h.input(part(0, 3))
    await h.input(part(0, 2))  # same index: replaces the earlier message, counted once
    assert h.sent == []
    await h.input(part(1, 1))
    assert h.sent == []
    await h.input(part(2, 0))
    assert [m["payload"] for _, m in h.sent] == [0, 1, 2]
    assert [m["parts"]["index"] for _, m in h.sent] == [0, 1, 2]


async def test_sort_sequence_without_parts_raises():
    await fails(Sort, SEQUENCE, {"payload": 1})


async def test_sort_reset_drops():
    h = NodeHarness(Sort, SEQUENCE)
    await h.start()
    await h.input({"payload": "a", "parts": new_parts("s", 0, 2, "array", len=1)})
    await h.input({"reset": True})
    assert h.sent == []
    assert h.status is None
    await h.input({"payload": "b", "parts": new_parts("s", 1, 2, "array", len=1)})
    assert h.sent == []  # index 0 was dropped: the sequence still waits
    await h.input({"payload": "c", "parts": new_parts("s", 0, 2, "array", len=1)})
    assert len(h.sent) == 2


async def test_sort_bound_raises_overflow():
    h = NodeHarness(Sort, SEQUENCE)
    await h.start()
    for i in range(MAX_WAITING):
        await h.input({"payload": i, "parts": new_parts(f"s{i}", 0, 2, "array", len=1)})
    with pytest.raises(OverflowError):
        await h.input({"payload": "one too many", "parts": new_parts("late", 0, 2, "array", len=1)})
    assert h.sent == []


async def test_split_sort_join_round_trip():
    parts = await split({}, [3, 1, 2])
    sorted_parts = await collect(Sort, SEQUENCE, parts)
    [done] = await collect(Join, {}, sorted_parts)
    assert done["payload"] == [1, 2, 3]
    assert "parts" not in done
