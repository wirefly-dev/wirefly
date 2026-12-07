"""Tests for the CSV parser node."""

import pytest

from wirefly.nodes.csvparse import Csv
from wirefly.testing import NodeHarness


async def run(cls, config: dict, msg: dict) -> dict:
    """Feed one message; return the one message sent."""
    h = NodeHarness(cls, config)
    await h.start()
    await h.input(msg)
    [(out, sent)] = h.sent
    assert out == 0
    return sent


async def fails(cls, config: dict, msg: dict, exc=ValueError) -> None:
    h = NodeHarness(cls, config)
    await h.start()
    with pytest.raises(exc):
        await h.input(msg)
    assert h.sent == []


async def test_csv_header_row_single_array():
    sent = await run(Csv, {"output": "a single array"}, {"payload": "a,b\n1,x\n2,y\n"})
    assert sent["payload"] == [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]
    assert sent["columns"] == "a,b"


async def test_csv_one_message_per_row():
    h = NodeHarness(Csv, {})
    await h.start()
    await h.input({"payload": "a,b\n1,x\n2,y\n"})
    assert len(h.sent) == 2
    parts = [msg["parts"] for _, msg in h.sent]
    assert [p["index"] for p in parts] == [0, 1]
    assert all(p["count"] == 2 and p["id"] == parts[0]["id"] and p["type"] == "array" for p in parts)
    assert [msg["payload"] for _, msg in h.sent] == [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]


async def test_csv_columns_and_no_header():
    sent = await run(
        Csv, {"output": "a single array", "columns": "x,y", "header_in": True}, {"payload": "1,2\n"}
    )
    assert sent["payload"] == [{"x": 1, "y": 2}]


async def test_csv_extra_fields_named_colN():
    sent = await run(Csv, {"output": "a single array", "header_in": False}, {"payload": "1,2\n"})
    assert sent["payload"] == [{"col1": 1, "col2": 2}]


async def test_csv_separator_and_quotes():
    sent = await run(
        Csv,
        {"output": "a single array", "separator": ";"},
        {"payload": 'a;b\n"x;y";"he said ""hi"""\n'},
    )
    assert sent["payload"] == [{"a": "x;y", "b": 'he said "hi"'}]


async def test_csv_tab_separator():
    sent = await run(Csv, {"output": "a single array", "separator": r"\t"}, {"payload": "a\tb\n1\t2\n"})
    assert sent["payload"] == [{"a": 1, "b": 2}]


async def test_csv_skip_lines():
    sent = await run(Csv, {"output": "a single array", "skip": 1}, {"payload": "junk\na,b\n1,2\n"})
    assert sent["payload"] == [{"a": 1, "b": 2}]


async def test_csv_no_number_parsing():
    sent = await run(Csv, {"output": "a single array", "parse_numbers": False}, {"payload": "a\n007\n"})
    assert sent["payload"] == [{"a": "007"}]
    sent = await run(Csv, {"output": "a single array"}, {"payload": "a\n007\n"})
    assert sent["payload"] == [{"a": 7}]


async def test_csv_empty_values():
    sent = await run(Csv, {"output": "a single array"}, {"payload": "a,b\n1,\n"})
    assert sent["payload"] == [{"a": 1}]
    sent = await run(Csv, {"output": "a single array", "keep_empty": True}, {"payload": "a,b\n1,\n"})
    assert sent["payload"] == [{"a": 1, "b": ""}]


async def test_csv_crlf_lines():
    sent = await run(Csv, {"output": "a single array"}, {"payload": "a,b\r\n1,2\r\n"})
    assert sent["payload"] == [{"a": 1, "b": 2}]


async def test_csv_bytes_are_text():
    sent = await run(Csv, {"output": "a single array"}, {"payload": b"a\n1\n"})
    assert sent["payload"] == [{"a": 1}]


async def test_csv_rows_to_text():
    sent = await run(Csv, {}, {"payload": [{"a": 1, "b": "x,y"}]})
    assert sent["payload"] == '1,"x,y"\n'
    sent = await run(Csv, {"header_out": "always"}, {"payload": [{"a": 1, "b": "x,y"}]})
    assert sent["payload"] == 'a,b\n1,"x,y"\n'
    sent = await run(Csv, {}, {"payload": {"a": 1, "b": "x,y"}})
    assert sent["payload"] == '1,"x,y"\n'


async def test_csv_header_first_message_only():
    h = NodeHarness(Csv, {"header_out": "first message only"})
    await h.start()
    await h.input({"payload": [{"a": 1}]})
    await h.input({"payload": [{"a": 2}]})
    await h.input({"payload": [{"a": 3}], "reset": True})
    assert [msg["payload"] for _, msg in h.sent] == ["a\n1\n", "2\n", "a\n3\n"]


async def test_csv_bad_separator_raises():
    await fails(Csv, {"separator": ";;"}, {"payload": "a\n1\n"})
