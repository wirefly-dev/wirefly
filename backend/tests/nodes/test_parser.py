"""Tests for the JSON, YAML and XML parser nodes."""

import pytest

from wirefly.nodes.parser import Json, Xml, Yaml, as_text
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


def test_as_text():
    assert as_text("é") == "é"
    assert as_text("é".encode()) == "é"
    assert as_text(bytearray(b"a")) == "a"
    assert as_text(1) is None


# ---------------------------------------------------------------- json


async def test_json_auto_both_ways():
    assert (await run(Json, {}, {"payload": '{"a": [1, 2]}'}))["payload"] == {"a": [1, 2]}
    assert (await run(Json, {}, {"payload": {"a": 1}}))["payload"] == '{"a": 1}'


async def test_json_pretty():
    assert (await run(Json, {"pretty": True}, {"payload": {"a": 1}}))["payload"] == '{\n  "a": 1\n}'


async def test_json_keeps_unicode():
    assert (await run(Json, {}, {"payload": {"t": "é"}}))["payload"] == '{"t": "é"}'


async def test_json_actions_leave_the_right_kind_alone():
    assert (await run(Json, {"action": "to object"}, {"payload": {"a": 1}}))["payload"] == {"a": 1}
    assert (await run(Json, {"action": "to text"}, {"payload": "x"}))["payload"] == "x"
    assert (await run(Json, {"action": "to object"}, {"payload": "[1]"}))["payload"] == [1]
    assert (await run(Json, {"action": "to text"}, {"payload": [1]}))["payload"] == "[1]"


async def test_json_auto_number_becomes_text():
    assert (await run(Json, {}, {"payload": 42}))["payload"] == "42"


async def test_json_nested_property():
    sent = await run(Json, {"property": "msg.data.raw"}, {"data": {"raw": "[1]", "k": 2}, "topic": "t"})
    assert sent["data"] == {"raw": [1], "k": 2} and sent["topic"] == "t"
    assert (await run(Json, {"property": "data"}, {"data": "{}"}))["data"] == {}


async def test_json_bytes_are_text():
    assert (await run(Json, {}, {"payload": b'{"a": 1}'}))["payload"] == {"a": 1}


async def test_json_invalid_raises():
    await fails(Json, {}, {"payload": "{oops"})


async def test_json_unencodable_raises():
    await fails(Json, {"action": "to text"}, {"payload": {"a": {1, 2}}})


# ---------------------------------------------------------------- yaml


async def test_yaml_auto_both_ways():
    assert (await run(Yaml, {}, {"payload": "a: 1\nb: [x, y]\n"}))["payload"] == {"a": 1, "b": ["x", "y"]}
    assert (await run(Yaml, {}, {"payload": {"b": 1, "a": "é"}}))["payload"] == "b: 1\na: é\n"


async def test_yaml_actions_and_bytes():
    assert (await run(Yaml, {"action": "to object"}, {"payload": b"- 1\n"}))["payload"] == [1]
    assert (await run(Yaml, {"action": "to text"}, {"payload": "x"}))["payload"] == "x"


async def test_yaml_invalid_raises():
    await fails(Yaml, {}, {"payload": "a: [1"})


async def test_yaml_unencodable_raises():
    await fails(Yaml, {"action": "to text"}, {"payload": {"a": object()}})


# ---------------------------------------------------------------- xml

DOC = '<a x="1"><b>hi</b><b>yo</b><c/></a>'
OBJ = {"a": {"$": {"x": "1"}, "b": ["hi", "yo"], "c": [""]}}


async def test_xml_to_object_xml2js_shape():
    assert (await run(Xml, {}, {"payload": DOC}))["payload"] == OBJ


async def test_xml_text_with_attributes():
    assert (await run(Xml, {}, {"payload": '<a x="1">t</a>'}))["payload"] == {"a": {"$": {"x": "1"}, "_": "t"}}
    assert (await run(Xml, {}, {"payload": "<a>t</a>"}))["payload"] == {"a": "t"}
    assert (await run(Xml, {}, {"payload": "<a/>"}))["payload"] == {"a": ""}


async def test_xml_text_and_children():
    got = (await run(Xml, {}, {"payload": "<a>t<b>u</b></a>"}))["payload"]
    assert got == {"a": {"_": "t", "b": ["u"]}}


async def test_xml_custom_keys():
    got = (await run(Xml, {"attr_key": "@", "text_key": "#"}, {"payload": '<a x="1">t</a>'}))["payload"]
    assert got == {"a": {"@": {"x": "1"}, "#": "t"}}


async def test_xml_round_trip():
    text = (await run(Xml, {}, {"payload": OBJ}))["payload"]
    assert isinstance(text, str) and not text.startswith("<?xml")
    assert (await run(Xml, {}, {"payload": text}))["payload"] == OBJ


async def test_xml_to_text_scalars_and_escaping():
    text = (await run(Xml, {}, {"payload": {"r": {"n": [1, True], "s": "a<b"}}}))["payload"]
    assert text == "<r><n>1</n><n>true</n><s>a&lt;b</s></r>"


async def test_xml_object_needs_one_root():
    await fails(Xml, {"action": "to text"}, {"payload": {"a": 1, "b": 2}})
    await fails(Xml, {"action": "to text"}, {"payload": [1]})


async def test_xml_invalid_raises():
    await fails(Xml, {}, {"payload": "<a>"})
