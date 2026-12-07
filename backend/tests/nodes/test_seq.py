"""Tests for the helpers shared by the sequence nodes (split, join, csv, html)."""

from wirefly.nodes._seq import new_parts, unescape


def test_unescape():
    assert unescape(r"a\nb\tc\\n") == "a\nb\tc\\n"
    assert unescape(r"\r\n") == "\r\n"
    assert unescape(",") == ","
    assert unescape(r"\x") == r"\x"  # an unknown escape is kept as typed


def test_new_parts():
    assert new_parts("x", 0, 2, "string", ch="\n") == {"id": "x", "index": 0, "count": 2, "type": "string", "ch": "\n"}
