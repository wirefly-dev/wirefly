"""Tests for the Template node (Jinja2 rendering into msg.payload).

Checklist items that do not apply:
- 3 (modes): the node has three formats, all covered below.
- 9 (timing): Template has no timers.
"""

from __future__ import annotations

import asyncio
import json

import jinja2
import pytest
import yaml
from pydantic import ValidationError

from wirefly.nodes.template import Template
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def debug_values(rt: Runtime) -> list[dict]:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug"]


def payloads(h: NodeHarness) -> list:
    return [msg["payload"] for _, msg in h.sent]


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


# ---------------------------------------------------------------- 1. metadata & schema


def test_describe_reports_type_category_ports_and_description():
    d = Template.describe()
    assert d["type"] == "template"
    assert d["label"] == "Template"
    assert d["category"] == "function"
    assert (d["inputs"], d["outputs"]) == (1, 1)
    assert d["description"] == "Renders a Jinja2 template into msg.payload."


def test_config_schema_has_title_and_default_for_every_field():
    props = Template.describe()["config"]["properties"]
    assert set(props) == {"name", "template", "format"}
    for field, prop in props.items():
        assert prop.get("title"), field
        assert "default" in prop, field
    assert props["format"]["enum"] == ["text", "json", "yaml"]
    assert props["format"]["default"] == "text"
    assert props["template"]["default"] == "Temperature is {{ payload }}°C"


def test_default_config_is_valid():
    cfg = Template.Config()
    assert cfg.format == "text"
    assert cfg.template == "Temperature is {{ payload }}°C"


# ---------------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("fmt", ["xml", "JSON", "", None, 1])
def test_unknown_output_format_is_rejected(fmt):
    with pytest.raises(ValidationError, match="format"):
        Template.Config.model_validate({"format": fmt})


@pytest.mark.parametrize("fmt", ["text", "json", "yaml"])
def test_every_output_format_is_accepted(fmt):
    assert Template.Config.model_validate({"format": fmt}).format == fmt


def test_template_must_be_a_string():
    with pytest.raises(ValidationError, match="template"):
        Template.Config.model_validate({"template": 5})


async def test_empty_template_is_accepted_and_renders_empty_string():
    h = NodeHarness(Template, {"template": ""})
    await h.start()
    await h.input({"payload": 1})
    assert payloads(h) == [""]


# ---------------------------------------------------------------- 3. happy path, every mode


async def test_text_format_renders_payload_into_default_template():
    h = NodeHarness(Template)
    await h.start()
    await h.input({"payload": 21})
    assert h.sent == [(0, {"payload": "Temperature is 21°C"})]


async def test_context_exposes_topic_and_nested_fields():
    h = NodeHarness(Template, {"template": "{{ topic }}/{{ payload.temp }}"})
    await h.start()
    await h.input({"topic": "home", "payload": {"temp": 3}})
    assert h.sent[0][1]["payload"] == "home/3"


async def test_text_format_does_not_escape_html():
    h = NodeHarness(Template, {"template": "{{ payload }}"})
    await h.start()
    await h.input({"payload": "<b>x</b>"})
    assert h.sent[0][1]["payload"] == "<b>x</b>"


async def test_json_format_parses_rendered_output():
    h = NodeHarness(Template, {"template": '{"t": {{ payload }}}', "format": "json"})
    await h.start()
    await h.input({"payload": 21})
    assert h.sent[0][1]["payload"] == {"t": 21}


async def test_yaml_format_parses_rendered_output():
    h = NodeHarness(Template, {"template": "temp: {{ payload.temp }}", "format": "yaml"})
    await h.start()
    await h.input({"payload": {"temp": 3}})
    assert h.sent[0][1]["payload"] == {"temp": 3}


async def test_json_format_with_tojson_filter_handles_any_payload():
    h = NodeHarness(Template, {"template": '{"data": {{ payload | tojson }}}', "format": "json"})
    values = ['say "hi"', {"a": [1, None, True]}, "line\nbreak", "<tag>", 2.5]
    await h.start()
    for value in values:
        await h.input({"payload": value})
    assert payloads(h) == [{"data": v} for v in values]


async def test_text_format_can_loop_over_a_list_payload():
    h = NodeHarness(Template, {"template": "{% for x in payload %}[{{ x }}]{% endfor %}"})
    await h.start()
    await h.input({"payload": [1, 2, 3]})
    assert payloads(h) == ["[1][2][3]"]


async def test_yaml_format_with_nested_structure():
    template = "sensor:\n  id: {{ payload.id }}\n  temps: [{{ payload.temps | join(', ') }}]"
    h = NodeHarness(Template, {"template": template, "format": "yaml"})
    await h.start()
    await h.input({"payload": {"id": "a1", "temps": [1, 2]}})
    assert payloads(h) == [{"sensor": {"id": "a1", "temps": [1, 2]}}]


# ---------------------------------------------------------------- 4. input edge cases


async def test_nested_access_renders_deep_value():
    h = NodeHarness(Template, {"template": "{{ payload.a.b }}"})
    await h.start()
    await h.input({"payload": {"a": {"b": "deep"}}})
    assert payloads(h) == ["deep"]


async def test_nested_access_through_none_renders_empty():
    h = NodeHarness(Template, {"template": "[{{ payload.a.b }}]"})
    await h.start()
    await h.input({"payload": {"a": None}})
    assert payloads(h) == ["[]"]


async def test_missing_variables_render_empty_in_text_format():
    h = NodeHarness(Template, {"template": "a={{ nope }}|b={{ payload.nope }}"})
    await h.start()
    await h.input({"payload": {}})
    assert payloads(h) == ["a=|b="]


async def test_missing_payload_key_renders_empty():
    h = NodeHarness(Template, {"template": "[{{ payload }}]"})
    await h.start()
    await h.input({"topic": "only-topic"})
    assert payloads(h) == ["[]"]


async def test_none_payload_renders_python_none_literal():
    # Jinja renders None as "None" (not empty): authors wanting "" use `{{ payload or '' }}`.
    h = NodeHarness(Template, {"template": "[{{ payload }}]"})
    await h.start()
    await h.input({"payload": None})
    assert payloads(h) == ["[None]"]


async def test_empty_string_payload_renders_empty():
    h = NodeHarness(Template, {"template": "[{{ payload }}]"})
    await h.start()
    await h.input({"payload": ""})
    assert payloads(h) == ["[]"]


async def test_bytes_payload_renders_python_bytes_repr_in_text_format():
    # Jinja uses str() on bytes; a template can decode with `{{ payload.decode() }}`.
    h = NodeHarness(Template, {"template": "{{ payload }}"})
    await h.start()
    await h.input({"payload": b"abc"})
    assert payloads(h) == ["b'abc'"]


async def test_tojson_filter_renders_nested_dict_as_json():
    h = NodeHarness(Template, {"template": "{{ payload | tojson }}", "format": "json"})
    await h.start()
    await h.input({"payload": {"a": {"b": [1, "two"]}}})
    assert payloads(h) == [{"a": {"b": [1, "two"]}}]


async def test_unicode_text_round_trips():
    h = NodeHarness(Template, {"template": "Zoë ✓ {{ payload }} 日本"})
    await h.start()
    await h.input({"payload": "é ☃"})
    assert payloads(h) == ["Zoë ✓ é ☃ 日本"]


async def test_unicode_survives_json_format():
    h = NodeHarness(Template, {"template": '{"city": "{{ payload }}"}', "format": "json"})
    await h.start()
    await h.input({"payload": "Zürich 🌧"})
    assert payloads(h) == [{"city": "Zürich 🌧"}]


async def test_nested_access_through_missing_key_renders_empty():
    h = NodeHarness(Template, {"template": "[{{ payload.a.b }}]"})
    await h.start()
    await h.input({"payload": {}})
    assert payloads(h) == ["[]"]


# ---------------------------------------------------------------- 5. message preservation


async def test_msg_keys_survive_and_only_payload_changes():
    h = NodeHarness(Template, {"template": "{{ payload }}"})
    await h.start()
    await h.input({"_msgid": "abc12345", "topic": "t/1", "payload": 1, "extra": {"k": True}})
    assert h.sent == [(0, {"_msgid": "abc12345", "topic": "t/1", "payload": "1", "extra": {"k": True}})]


async def test_exactly_one_message_per_input_on_output_zero():
    h = NodeHarness(Template, {"template": "{{ payload }}"})
    await h.start()
    for i in range(3):
        await h.input({"payload": i})
    assert [out for out, _ in h.sent] == [0, 0, 0]
    assert payloads(h) == ["0", "1", "2"]


async def test_failed_render_sends_nothing():
    h = NodeHarness(Template, {"template": "{{ payload }}", "format": "json"})
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": "not json"})
    assert h.sent == []


# ---------------------------------------------------------------- 6. errors


async def test_invalid_jinja_syntax_fails_at_start_with_clear_message():
    h = NodeHarness(Template, {"template": "{% if payload %}oops"})
    with pytest.raises(jinja2.TemplateSyntaxError, match="endif"):
        await h.start()


async def test_unknown_filter_fails_at_start():
    h = NodeHarness(Template, {"template": "{{ payload | nope }}"})
    with pytest.raises(jinja2.TemplateAssertionError, match="nope"):
        await h.start()


async def test_invalid_json_output_raises_with_position():
    h = NodeHarness(Template, {"template": '{"t": {{ payload }}', "format": "json"})
    await h.start()
    with pytest.raises(json.JSONDecodeError, match="line 1"):
        await h.input({"payload": 21})


async def test_python_literal_is_not_valid_json():
    # True renders as "True", which JSON rejects: authors should use |tojson (see above).
    h = NodeHarness(Template, {"template": '{"ok": {{ payload }}}', "format": "json"})
    await h.start()
    with pytest.raises(json.JSONDecodeError):
        await h.input({"payload": True})


async def test_missing_variable_in_json_output_is_a_parse_error():
    h = NodeHarness(Template, {"template": '{"x": {{ payload.nope }}}', "format": "json"})
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": {}})


async def test_empty_rendered_json_raises():
    h = NodeHarness(Template, {"template": "{{ payload.missing }}", "format": "json"})
    await h.start()
    with pytest.raises(json.JSONDecodeError):
        await h.input({"payload": {}})


async def test_invalid_yaml_output_raises():
    h = NodeHarness(Template, {"template": "a: [1, 2", "format": "yaml"})
    await h.start()
    with pytest.raises(yaml.YAMLError):
        await h.input({"payload": None})


async def test_empty_rendered_yaml_becomes_none():
    h = NodeHarness(Template, {"template": "{{ payload.missing }}", "format": "yaml"})
    await h.start()
    await h.input({"payload": {}})
    assert payloads(h) == [None]


# ---------------------------------------------------------------- 7. status


async def test_template_never_sets_a_status_even_on_errors():
    h = NodeHarness(Template, {"template": "{{ payload }}", "format": "json"})
    await h.start()
    await h.input({"payload": "1"})
    with pytest.raises(ValueError):
        await h.input({"payload": "not json"})
    assert h.status is None


# ---------------------------------------------------------------- 8. lifecycle
# Timing (9): N/A, Template has no timers.


async def test_start_stop_start_keeps_rendering():
    h = NodeHarness(Template, {"template": "{{ payload }}!"})
    await h.start()
    await h.input({"payload": "a"})
    await h.stop()
    await h.start()
    await h.input({"payload": "b"})
    assert payloads(h) == ["a!", "b!"]


async def test_stop_without_start_is_harmless():
    h = NodeHarness(Template)
    await h.stop()
    await h.start()
    await h.input({"payload": 1})
    assert payloads(h) == ["Temperature is 1°C"]


async def test_no_message_is_emitted_after_runtime_stop(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["tpl"]], payload='"x"'),
            nd("tpl", "template", [["dbg"]], template="{{ payload }}!"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    await rt.stop()
    assert rt.inject("inj") is False
    before = len(rt.debug_log)
    await settle()
    assert len(rt.debug_log) == before
    assert [v["payload"] for v in debug_values(rt)] == ["x!"]


# ---------------------------------------------------------------- 10. integration (real Runtime)


async def test_runtime_renders_injected_message_to_debug(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["tpl"]], payload='{"name": "Ada"}'),
            nd("tpl", "template", [["dbg"]], template="Hello {{ payload.name }}"),
            nd("dbg", "debug"),
        )
    )
    assert rt.inject("inj")
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["Hello Ada"]


async def test_runtime_json_format_end_to_end(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["tpl"]], payload="21"),
            nd("tpl", "template", [["dbg"]], template='{"t": {{ payload }}}', format="json"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == [{"t": 21}]


async def test_runtime_yaml_format_end_to_end(rt):
    await rt.deploy(
        flow(
            nd("tpl", "template", [["dbg"]], template="temp: {{ payload }}", format="yaml"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("tpl", {"_msgid": "aaaa1111", "topic": "", "payload": 3})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == [{"temp": 3}]


async def test_invalid_template_is_reported_at_deploy(rt):
    res = await rt.deploy(flow(nd("tpl", "template", template="{% if x %}")))
    assert "tpl" in res.errors
    assert "endif" in res.errors["tpl"]
    errs = [e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "error"]
    assert any(m.startswith("TemplateSyntaxError") for m in errs)


async def test_json_error_at_runtime_is_logged_and_node_keeps_working(rt):
    await rt.deploy(
        flow(
            nd("tpl", "template", [["dbg"]], template="{{ payload }}", format="json"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("tpl", {"_msgid": "aaaa1111", "topic": "", "payload": "not json"})
    rt.inject("tpl", {"_msgid": "bbbb2222", "topic": "", "payload": '{"ok": 1}'})
    await settle()
    errors = [e for e in rt.debug_log if e["kind"] == "error"]
    assert len(errors) == 1 and errors[0]["value"]["error"]["source"]["id"] == "tpl"
    assert [v["payload"] for v in debug_values(rt)] == [{"ok": 1}]


async def test_changing_the_template_restarts_the_node(rt):
    await rt.deploy(flow(nd("tpl", "template", [["dbg"]], template="A{{ payload }}"), nd("dbg", "debug")))
    rt.inject("tpl", {"_msgid": "aaaa1111", "topic": "", "payload": 1})
    await settle()
    await rt.deploy(flow(nd("tpl", "template", [["dbg"]], template="B{{ payload }}"), nd("dbg", "debug")))
    rt.inject("tpl", {"_msgid": "bbbb2222", "topic": "", "payload": 1})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["A1", "B1"]
