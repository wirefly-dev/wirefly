"""Parser nodes: JSON, YAML and XML, between text and objects."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any, Literal

import yaml
from pydantic import Field

from ..node import Msg, Node, SendFn
from ._props import get_prop, set_prop

Action = Literal["auto", "to object", "to text"]


def as_text(value: Any) -> str | None:
    """`value` as text: a str as is, bytes decoded as UTF-8; None for anything else."""
    if isinstance(value, str):
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8")
    return None


class _Converter(Node):
    """Base of the parsers: reads Property, converts it one way or the other, writes it back."""

    inputs = 1
    outputs = 1
    category = "parser"

    def parse(self, text: str) -> Any:
        raise NotImplementedError

    def format(self, value: Any) -> str:
        raise NotImplementedError

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        prop, action = self.config.property, self.config.action
        value = get_prop(msg, prop)
        text = as_text(value)
        if text is not None and action != "to text":
            set_prop(msg, prop, self.parse(text))
        elif text is None and action != "to object":
            set_prop(msg, prop, self.format(value))
        await send(msg)


class Json(_Converter):
    """Converts between JSON text and an object, in either direction.

    Turns the JSON text received from an HTTP request, an MQTT topic or a file into an object whose
    properties the next nodes can read, and an object back into JSON text to send or save.

    ### Inputs
    - `payload` (or **Property**) — JSON text (or bytes) to parse, or a value to turn into JSON text.

    ### Outputs
    - **Output** — the same message, with **Property** converted.

    ### Configuration
    - **Property** — the property to convert: `msg.payload` (default) or a nested path such as `msg.data.raw`.
    - **Action** — `auto` (default): text becomes an object, anything else becomes text. `to object`: only
      parses; a value that is not text is passed on unchanged. `to text`: only formats; text is passed on
      unchanged.
    - **Pretty** — formats the JSON text on several lines, indented by 2 spaces. Off by default: one line.

    ### Details
    - Invalid JSON text, or a value JSON cannot represent (bytes, a set…), is an error: the message is
      dropped and a Catch node gets the error.
    - Accented letters and other non-ASCII characters are written as they are, not as `\\u` escapes.
    - Example: the payload `{"temp": 21.5}` (text) becomes an object, and `msg.payload.temp` is `21.5`.
    """

    type = "json"
    label = "JSON"
    icon = "braces"
    description = "Converts between JSON text and an object."

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        action: Action = Field(default="auto", title="Action")
        pretty: bool = Field(default=False, title="Pretty")

    def parse(self, text: str) -> Any:
        return json.loads(text)

    def format(self, value: Any) -> str:
        try:
            return json.dumps(value, ensure_ascii=False, indent=2 if self.config.pretty else None)
        except (TypeError, ValueError) as exc:  # bytes, a set, a circular reference…
            raise ValueError(f"cannot write this value as JSON: {exc}") from exc


class Yaml(_Converter):
    """Converts between YAML text and an object, in either direction.

    Reads configuration files and other YAML documents into objects, and writes objects back as YAML.

    ### Inputs
    - `payload` (or **Property**) — YAML text (or bytes) to parse, or a value to turn into YAML text.

    ### Outputs
    - **Output** — the same message, with **Property** converted.

    ### Configuration
    - **Property** — the property to convert: `msg.payload` (default) or a nested path such as `msg.data.raw`.
    - **Action** — `auto` (default): text becomes an object, anything else becomes text. `to object`: only
      parses; a value that is not text is passed on unchanged. `to text`: only formats; text is passed on
      unchanged.

    ### Details
    - Only plain YAML is read (numbers, text, lists, mappings…): tags that would create Python objects are
      refused. Invalid YAML is an error: the message is dropped and a Catch node gets the error.
    - The text keeps the order of the keys and writes accented letters as they are.
    - Example: the text `temp: 21.5` becomes `{"temp": 21.5}`.
    """

    type = "yaml"
    label = "YAML"
    icon = "file-text"
    description = "Converts between YAML text and an object."

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        action: Action = Field(default="auto", title="Action")

    def parse(self, text: str) -> Any:
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ValueError(f"invalid YAML: {exc}") from exc

    def format(self, value: Any) -> str:
        try:
            return yaml.safe_dump(value, allow_unicode=True, sort_keys=False)
        except yaml.YAMLError as exc:
            raise ValueError(f"cannot write this value as YAML: {exc}") from exc


class Xml(_Converter):
    """Converts between XML text and an object, in either direction.

    Reads XML documents (feeds, device APIs, configuration files) into objects, and writes objects back
    as XML. The object has the same shape as in Node-RED, so imported flows read the same paths.

    ### Inputs
    - `payload` (or **Property**) — XML text (or bytes) to parse, or an object to turn into XML text.

    ### Outputs
    - **Output** — the same message, with **Property** converted.

    ### Configuration
    - **Property** — the property to convert: `msg.payload` (default) or a nested path such as `msg.data.raw`.
    - **Action** — `auto` (default): text becomes an object, anything else becomes text. `to object`: only
      parses; a value that is not text is passed on unchanged. `to text`: only formats; text is passed on
      unchanged.
    - **Attribute key** — the key that holds an element's attributes. Default `$`.
    - **Text key** — the key that holds an element's text when it also has attributes or children.
      Default `_`.

    ### Details
    - The object has one key, the root element. Child elements are always in a list, even when there is
      only one; an element with only text is that text; attributes are under **Attribute key** and the
      text, then, under **Text key**.
    - Example: `<a x="1"><b>hi</b><b>yo</b></a>` becomes `{"a": {"$": {"x": "1"}, "b": ["hi", "yo"]}}`,
      and `msg.payload.a.b[0]` is `"hi"`.
    - The text written has no `<?xml …?>` declaration. True and false are written `true` and `false`.
    - Invalid XML, or an object without exactly one root key, is an error: the message is dropped and a
      Catch node gets the error.
    """

    type = "xml"
    label = "XML"
    icon = "file-code"
    description = "Converts between XML text and an object."

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        action: Action = Field(default="auto", title="Action")
        attr_key: str = Field(default="$", title="Attribute key")
        text_key: str = Field(default="_", title="Text key")

    def parse(self, text: str) -> Any:
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise ValueError(f"invalid XML: {exc}") from exc
        return {root.tag: self._to_value(root)}

    def _to_value(self, el: ET.Element) -> Any:
        text = (el.text or "") + "".join(child.tail or "" for child in el)
        if not el.attrib and not len(el):
            return text
        out: dict[str, Any] = {}
        if el.attrib:
            out[self.config.attr_key] = dict(el.attrib)
        if text.strip():
            out[self.config.text_key] = text
        for child in el:
            out.setdefault(child.tag, []).append(self._to_value(child))
        return out

    def format(self, value: Any) -> str:
        if not isinstance(value, dict) or len(value) != 1:
            raise ValueError("XML needs an object with exactly one key, the root element")
        [(tag, content)] = value.items()
        if isinstance(content, list):
            if len(content) != 1:
                raise ValueError("XML has one root element: its value cannot be a list")
            content = content[0]
        return ET.tostring(self._to_element(str(tag), content), encoding="unicode")

    def _to_element(self, tag: str, value: Any) -> ET.Element:
        el = ET.Element(tag)
        if isinstance(value, dict):
            attrs = value.get(self.config.attr_key)
            if isinstance(attrs, dict):
                el.attrib.update({str(k): _scalar(v) for k, v in attrs.items()})
            if self.config.text_key in value:
                el.text = _scalar(value[self.config.text_key])
            for key, child in value.items():
                if key in (self.config.attr_key, self.config.text_key):
                    continue
                for item in child if isinstance(child, list) else [child]:
                    el.append(self._to_element(str(key), item))
        else:
            el.text = _scalar(value)
        return el


def _scalar(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


NODES = [Json, Yaml, Xml]
