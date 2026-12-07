"""Tests for the HTML parser node (CSS selectors)."""

import pytest

from wirefly.nodes.html import Html
from wirefly.testing import NodeHarness

PAGE = '<ul><li class="a b" id="1">One <b>1</b></li><li>Two</li></ul>'


async def run(cls, config: dict, msg: dict) -> dict:
    """Feed one message; return the one message sent."""
    h = NodeHarness(cls, config)
    await h.start()
    await h.input(msg)
    [(out, sent)] = h.sent
    assert out == 0
    return sent


async def run_all(cls, config: dict, msg: dict) -> list[dict]:
    """Feed one message; return every message sent, in order."""
    h = NodeHarness(cls, config)
    await h.start()
    await h.input(msg)
    assert all(out == 0 for out, _ in h.sent)
    return [sent for _, sent in h.sent]


async def fails(cls, config: dict, msg: dict, exc=ValueError) -> None:
    h = NodeHarness(cls, config)
    await h.start()
    with pytest.raises(exc):
        await h.input(msg)
    assert h.sent == []


async def test_html_inner_html_array():
    sent = await run(Html, {"selector": "li"}, {"payload": PAGE})
    assert sent["payload"] == ["One <b>1</b>", "Two"]


async def test_html_text():
    sent = await run(Html, {"selector": "li", "output": "text"}, {"payload": PAGE})
    assert sent["payload"] == ["One 1", "Two"]


async def test_html_attributes():
    sent = await run(Html, {"selector": "li", "output": "attributes"}, {"payload": PAGE})
    assert sent["payload"] == [{"class": "a b", "id": "1"}, {}]


async def test_html_one_message_per_element():
    sent = await run_all(Html, {"selector": "li", "send": "one message per element"}, {"payload": PAGE})
    assert [m["payload"] for m in sent] == ["One <b>1</b>", "Two"]
    assert [m["parts"]["index"] for m in sent] == [0, 1]
    assert all(m["parts"]["count"] == 2 for m in sent)
    assert all(m["parts"]["type"] == "array" for m in sent)
    assert sent[0]["parts"]["id"] == sent[1]["parts"]["id"]


async def test_html_no_match():
    sent = await run(Html, {"selector": "p"}, {"payload": PAGE})
    assert sent["payload"] == []
    assert await run_all(Html, {"selector": "p", "send": "one message per element"}, {"payload": PAGE}) == []


async def test_html_reads_property_writes_payload():
    sent = await run(Html, {"selector": "li", "property": "msg.page"}, {"page": PAGE})
    assert sent["payload"] == ["One <b>1</b>", "Two"]
    assert sent["page"] == PAGE


async def test_html_errors():
    await fails(Html, {"selector": ""}, {"payload": PAGE})
    await fails(Html, {"selector": "li["}, {"payload": PAGE})
    await fails(Html, {"selector": "li"}, {"payload": 42})
