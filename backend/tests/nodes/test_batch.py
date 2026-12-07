"""Tests for the Batch sequence node (groups of messages by count or by time)."""

import pytest
from pydantic import ValidationError

from wirefly.fields import validate_config
from wirefly.nodes._seq import new_parts
from wirefly.nodes.batch import Batch
from wirefly.nodes.sequence import MAX_WAITING, Join
from wirefly.testing import NodeHarness


async def collect(cls, config: dict, msgs: list[dict]) -> list[dict]:
    """Feed the messages to one node, in order; return what it sent."""
    h = NodeHarness(cls, config)
    await h.start()
    for msg in msgs:
        await h.input(msg)
    assert all(out == 0 for out, _ in h.sent)
    return [msg for _, msg in h.sent]


# ---------------------------------------------------------------- count


async def test_batch_count():
    h = NodeHarness(Batch, {"count": 2})
    await h.start()
    for i in range(1, 6):
        await h.input({"payload": i})
    sent = [m for _, m in h.sent]
    assert [m["payload"] for m in sent] == [1, 2, 3, 4]
    first, second = sent[:2], sent[2:]
    assert first[0]["parts"]["id"] == first[1]["parts"]["id"]
    assert second[0]["parts"]["id"] == second[1]["parts"]["id"]
    assert first[0]["parts"]["id"] != second[0]["parts"]["id"]
    assert [m["parts"]["index"] for m in first] == [0, 1]
    assert {m["parts"]["count"] for m in sent} == {2}
    assert {m["parts"]["type"] for m in sent} == {"array"}
    assert h.status == {"color": "blue", "text": "waiting 1"}
    await h.stop()


async def test_batch_overlap():
    h = NodeHarness(Batch, {"count": 3, "overlap": 1})
    await h.start()
    for i in range(1, 6):
        await h.input({"payload": i})
    sent = [m for _, m in h.sent]
    assert [m["payload"] for m in sent] == [1, 2, 3, 3, 4, 5]
    assert sent[0]["parts"]["id"] == sent[2]["parts"]["id"]
    assert sent[3]["parts"]["id"] == sent[5]["parts"]["id"]
    assert sent[2]["parts"]["id"] != sent[3]["parts"]["id"]
    await h.stop()


def test_batch_overlap_must_be_smaller():
    with pytest.raises(ValidationError):
        Batch.Config.model_validate({"count": 3, "overlap": 3})
    errors = validate_config(Batch, {"count": 3, "overlap": 3})
    assert [e["field"] for e in errors] == [""]
    assert validate_config(Batch, {"count": 3, "overlap": 2}) == []


async def test_batch_parts_replaced():
    msg = {"payload": 1, "topic": "t", "parts": new_parts("old", 0, 5, "string", ch="\n")}
    [sent] = await collect(Batch, {"count": 1}, [msg])
    assert sent["payload"] == 1
    assert sent["topic"] == "t"
    assert sent["parts"]["id"] != "old"
    assert sent["parts"] == {"id": sent["parts"]["id"], "index": 0, "count": 1, "type": "array"}


# ---------------------------------------------------------------- interval


async def test_batch_interval():
    h = NodeHarness(Batch, {"mode": "interval", "interval": 0.05})
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    assert h.sent == []
    await h.wait(0.15)
    sent = [m for _, m in h.sent]
    assert [m["payload"] for m in sent] == [0, 1, 2]
    assert len({m["parts"]["id"] for m in sent}) == 1
    assert [m["parts"]["index"] for m in sent] == [0, 1, 2]
    assert {m["parts"]["count"] for m in sent} == {3}
    assert h.status is None
    await h.stop()


async def test_batch_interval_quiet_sends_nothing():
    h = NodeHarness(Batch, {"mode": "interval", "interval": 0.05})
    await h.start()
    await h.wait(0.12)
    assert h.sent == []
    await h.input({"payload": "a"})
    await h.wait(0.15)
    assert [m["payload"] for _, m in h.sent] == ["a"]
    await h.input({"payload": "b"})
    await h.wait(0.15)
    sent = [m for _, m in h.sent]
    assert [m["payload"] for m in sent] == ["a", "b"]
    assert sent[0]["parts"]["id"] != sent[1]["parts"]["id"]
    await h.stop()


async def test_batch_reset_drops():
    h = NodeHarness(Batch, {"count": 3})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"reset": True})
    assert h.status is None
    assert h.sent == []
    for i in (2, 3, 4):
        await h.input({"payload": i})
    assert [m["payload"] for _, m in h.sent] == [2, 3, 4]
    await h.stop()

    h = NodeHarness(Batch, {"mode": "interval", "interval": 0.05})
    await h.start()
    await h.input({"payload": 1})
    await h.input({"reset": True})
    await h.wait(0.15)
    assert h.sent == []
    await h.stop()


async def test_batch_bound_raises_overflow():
    h = NodeHarness(Batch, {"mode": "interval", "interval": 60})
    await h.start()
    for i in range(MAX_WAITING):
        await h.input({"payload": i})
    with pytest.raises(OverflowError):
        await h.input({"payload": "one too many"})
    assert h.sent == []
    await h.stop()


# ---------------------------------------------------------------- with Join


async def test_batch_join_round_trip():
    batched = await collect(Batch, {"count": 3}, [{"payload": "a"}, {"payload": "b"}, {"payload": "c"}])
    [done] = await collect(Join, {}, batched)
    assert done["payload"] == ["a", "b", "c"]
    assert "parts" not in done


def test_batch_overlap_only_checked_in_count_mode() -> None:
    """Overlap is hidden in interval mode: a value left from count mode must not block the node."""
    assert validate_config(Batch, {"mode": "interval", "count": 3, "overlap": 5}) == []


def test_batch_count_is_bounded_by_the_waiting_limit() -> None:
    Batch.Config.model_validate({"count": MAX_WAITING})
    with pytest.raises(ValidationError):
        Batch.Config.model_validate({"count": MAX_WAITING + 1})
