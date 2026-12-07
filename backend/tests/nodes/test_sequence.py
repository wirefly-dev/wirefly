"""Tests for the Split and Join sequence nodes (Node-RED's msg.parts)."""

import pytest

from wirefly.nodes._seq import new_parts
from wirefly.nodes.sequence import MAX_WAITING, Join, Split
from wirefly.testing import NodeHarness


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


# ---------------------------------------------------------------- split


async def test_split_text_by_separator():
    out = await split({}, "a\nb\nc")
    assert [m["payload"] for m in out] == ["a", "b", "c"]
    [seq] = ids(out)
    assert [m["parts"] for m in out] == [
        {"id": seq, "index": i, "count": 3, "type": "string", "ch": "\n"} for i in range(3)
    ]


async def test_split_text_by_length():
    out = await split({"text_by": "length", "text_length": 2}, "abcde")
    assert [m["payload"] for m in out] == ["ab", "cd", "e"]
    assert all(m["parts"]["type"] == "string" and m["parts"]["ch"] == "" and m["parts"]["len"] == 2 for m in out)


async def test_split_array_chunks():
    assert [m["payload"] for m in await split({}, [1, 2, 3])] == [1, 2, 3]
    out = await split({"array_length": 2}, [1, 2, 3])
    assert [m["payload"] for m in out] == [[1, 2], [3]]
    assert {m["parts"]["type"] for m in out} == {"array"}


async def test_split_object_copies_key():
    out = await split({}, {"a": 1, "b": 2})
    assert [m["payload"] for m in out] == [1, 2]
    assert [m["topic"] for m in out] == ["a", "b"]
    assert [m["parts"]["key"] for m in out] == ["a", "b"]
    [no_topic] = await split({"key_to": ""}, {"a": 1})
    assert "topic" not in no_topic


async def test_split_bytes():
    out = await split({"bytes_length": 2}, b"abc")
    assert [m["payload"] for m in out] == [b"ab", b"c"]
    assert {m["parts"]["type"] for m in out} == {"buffer"}


async def test_split_other_value_passes():
    assert await split({}, 42) == [{"payload": 42}]
    assert await split({}, []) == []
    assert await split({}, {}) == []


async def test_split_empty_separator_raises():
    await fails(Split, {"separator": ""}, {"payload": "a"})


ROUND_TRIPS = [
    pytest.param({}, "a\nb\nc", id="text by separator"),
    pytest.param({"text_by": "length", "text_length": 2}, "abcde", id="text by length"),
    pytest.param({"array_length": 2}, [1, 2, 3], id="array chunks"),
    pytest.param({}, {"a": 1, "b": 2}, id="object"),
    pytest.param({"bytes_length": 2}, b"abc", id="bytes"),
]


@pytest.mark.parametrize(("split_config", "value"), ROUND_TRIPS)
async def test_split_join_round_trip(split_config, value):
    parts = await split(split_config, value)
    [done] = await collect(Join, {}, parts)
    assert done["payload"] == value
    assert "parts" not in done


async def test_split_join_nested_restores_outer_parts():
    outer = await collect(Split, {}, [{"payload": [["a", "b"], ["c"]]}])
    inner_parts = []
    for msg in outer:
        inner_parts += await collect(Split, {}, [msg])
    inner_done = await collect(Join, {}, inner_parts)
    [done] = await collect(Join, {}, inner_done)
    assert done["payload"] == [["a", "b"], ["c"]]
    assert "parts" not in done


# ---------------------------------------------------------------- join, automatic


async def test_join_auto_out_of_order():
    parts = await split({}, ["a", "b", "c"])
    [done] = await collect(Join, {}, [parts[2], parts[0], parts[1]])
    assert done["payload"] == ["a", "b", "c"]


async def test_join_auto_duplicate_index_counts_once():
    def part(index: int, text: str) -> dict:
        return {"payload": text, "parts": new_parts("x", index, 2, "string", ch="\n")}

    h = NodeHarness(Join, {})
    await h.start()
    await h.input(part(0, "a"))
    await h.input(part(0, "z"))
    assert h.sent == []
    await h.input(part(1, "b"))
    assert [m["payload"] for _, m in h.sent] == ["z\nb"]


async def test_join_auto_without_parts_raises():
    await fails(Join, {}, {"payload": "x"})


@pytest.mark.parametrize(
    "parts",
    [
        "text",
        {"id": "x", "index": 0, "type": "string", "ch": ""},
        {"id": "x", "index": 0, "count": "2", "type": "string", "ch": ""},
        {"id": "x", "count": 2, "type": "string", "ch": ""},
        {"id": "x", "index": 2, "count": 2, "type": "string", "ch": ""},
        {"id": "x", "index": 0, "count": 2, "type": "bogus", "ch": ""},
        {"id": "x", "index": 0, "count": 2, "type": "string"},
        {"id": "x", "index": 0, "count": 2, "type": "object"},
        {"id": ["x"], "index": 0, "count": 2, "type": "string", "ch": ""},
    ],
)
async def test_join_auto_malformed_parts_raises(parts):
    await fails(Join, {}, {"payload": "a", "parts": parts})


async def test_join_auto_wrong_piece_type_raises():
    await fails(Join, {}, {"payload": 3, "parts": new_parts("x", 0, 2, "string", ch="")})


# ---------------------------------------------------------------- join, manual


async def test_join_manual_count_array():
    h = NodeHarness(Join, {"mode": "manual", "count": 3})
    await h.start()
    for v in (1, 2, 3):
        await h.input({"payload": v})
    assert h.sent == [(0, {"payload": [1, 2, 3]})]
    assert h.status is None
    await h.input({"payload": 4})
    assert h.sent == [(0, {"payload": [1, 2, 3]})]
    assert h.status == {"color": "blue", "text": "waiting 1"}


async def test_join_manual_text_joiner():
    cfg = {"mode": "manual", "build": "a text", "joiner": ", ", "count": 2}
    [done] = await collect(Join, cfg, [{"payload": "a"}, {"payload": "b"}])
    assert done["payload"] == "a, b"


async def test_join_manual_object_by_topic():
    cfg = {"mode": "manual", "build": "an object", "count": 2}
    [done] = await collect(Join, cfg, [{"payload": 1, "topic": "a"}, {"payload": 2, "topic": "b"}])
    assert done["payload"] == {"a": 1, "b": 2}


async def test_join_manual_object_needs_topic():
    await fails(Join, {"mode": "manual", "build": "an object", "count": 2}, {"payload": 1})


async def test_join_manual_merged_object():
    cfg = {"mode": "manual", "build": "a merged object", "count": 2}
    [done] = await collect(Join, cfg, [{"payload": {"a": 1}}, {"payload": {"b": 2}}])
    assert done["payload"] == {"a": 1, "b": 2}
    await fails(Join, cfg, {"payload": 3})


async def test_join_manual_whole_message():
    cfg = {"mode": "manual", "property": "", "count": 2}
    [done] = await collect(
        Join,
        cfg,
        [{"payload": 1, "topic": "a"}, {"payload": 2, "parts": {"id": "x"}}],
    )
    assert done == {"payload": [{"payload": 1, "topic": "a"}, {"payload": 2}]}


async def test_join_manual_complete():
    msgs = [{"payload": 1}, {"payload": 2}, {"payload": 3, "complete": True}]
    [done] = await collect(Join, {"mode": "manual"}, msgs)
    assert done == {"payload": [1, 2, 3]}


async def test_join_manual_timeout():
    h = NodeHarness(Join, {"mode": "manual", "timeout": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"payload": 2})
    assert h.sent == []
    await h.wait(0.1)
    assert h.sent == [(0, {"payload": [1, 2]})]
    await h.stop()


async def test_join_reset_drops_group():
    h = NodeHarness(Join, {"mode": "manual", "count": 2})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"reset": True})
    assert h.status is None
    await h.input({"payload": 2})
    await h.input({"payload": 3})
    assert [m["payload"] for _, m in h.sent] == [[2, 3]]


async def test_join_bound_raises_overflow():
    h = NodeHarness(Join, {"mode": "manual"})
    await h.start()
    for i in range(MAX_WAITING):
        await h.input({"payload": i})
    with pytest.raises(OverflowError):
        await h.input({"payload": "one too many"})
    assert h.sent == []
