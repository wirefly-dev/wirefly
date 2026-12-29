"""Tests for the Node-RED importer (`wirefly.importers.nodered`) and `POST /api/import/node-red`.

Covered:
- the realistic export `fixtures/home.json`, end to end (tabs, subflow, links, junctions, disabled
  tab and nodes, deployability through `ApiFlows`);
- ids: sanitizing, uniqueness, the editor's `taken` ids;
- one group of tests per handler, with minimal inline Node-RED nodes; every converted config must
  pass the schema of its Wirefly node class, and every generated Python function must compile;
- generated Python run for real: a multi-rule switch and a multi-rule change in a `Runtime`, a JSON
  node by direct execution;
- subflow conversion: ports, wires through ports, parameters, instance overrides;
- robustness: refusals of non-exports, selections without their tab, garbage settings;
- the HTTP endpoint.

Regressions: the "known bugs" section holds the cases found while writing these tests (all fixed).
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from wirefly.importers.nodered import HANDLERS, convert
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import ApiFlows, create_app

FIXTURE = Path(__file__).parent / "fixtures" / "home.json"
REGISTRY = default_registry()
TAB = {"id": "t1", "type": "tab", "label": "Test"}
DASHBOARD = [
    {"id": "page", "type": "ui_tab", "name": "Living room"},
    {"id": "group", "type": "ui_group", "name": "Climate", "tab": "page"},
]


# ------------------------------------------------------------------ helpers


def fixture() -> list[dict[str, Any]]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def N(type_: str, id_: str = "n1", **fields: Any) -> dict[str, Any]:
    """A Node-RED node in the test tab (`t1`), wired to nothing unless `wires` is given."""
    return {"id": id_, "type": type_, "z": "t1", "x": 100, "y": 50, "wires": [[]], **fields}


def convert_nodes(*nodes: dict[str, Any], taken: set[str] | None = None) -> dict[str, Any]:
    return convert([TAB, *nodes], taken)


def tab_of(result: dict[str, Any], label: str) -> dict[str, Any]:
    [found] = [t for t in result["tabs"] if t["label"] == label]
    return found


def warnings(result: dict[str, Any]) -> list[str]:
    return [i["message"] for i in result["report"] if i["level"] == "warning"]


SERVER_TYPES = ("mqtt-broker", "server-ref")  # nodes the import adds next to the MQTT nodes that use them


def service_wires(tab: dict[str, Any]) -> list[tuple[str, str]]:
    """(source, target) of the service wires of a converted tab, sorted."""
    return sorted((e["source"], e["target"]) for e in tab["edges"] if e.get("service") == "broker")


def targets(tab: dict[str, Any], source: str, output: int = 0) -> list[str]:
    return sorted(e["target"] for e in tab["edges"] if e["source"] == source and e["output"] == output)


def valid(node: dict[str, Any]) -> None:
    """The converted node passes what Wirefly checks at deploy: the schema of its class, Python syntax."""
    if node["type"].startswith("subflow:"):  # instances are checked through their definition
        return
    cls = REGISTRY.get(node["type"])
    assert cls is not None, f"unknown Wirefly type {node['type']!r}"
    cls.Config.model_validate(node["config"])
    if node["type"] == "function":
        compile(node["config"]["code"], "converted", "exec")


def one(n: dict[str, Any], *others: dict[str, Any]) -> dict[str, Any]:
    """The converted node of one Node-RED node in the test tab; `others` are configuration nodes it refers to.

    The server nodes the import adds for it (an MQTT broker, a shortcut) are checked but not returned.
    """
    nodes = convert_nodes(*others, n)["tabs"][0]["nodes"]
    for converted in nodes:
        valid(converted)
    [converted] = [x for x in nodes if x["type"] not in SERVER_TYPES]
    return converted


def switch(rules: list[dict[str, Any]], **fields: Any) -> dict[str, Any]:
    return N("switch", property="payload", propertyType="msg", rules=rules, **fields)


def call(node: dict[str, Any], msg: dict[str, Any]) -> Any:
    """Run a converted Function node's code on one message, without a runtime."""
    ns: dict[str, Any] = {}
    exec(compile(node["config"]["code"], "converted", "exec"), ns)  # noqa: S102 - the code under test
    return ns["on_message"](msg, lambda *args: None)


async def deployed(conv: dict[str, Any], outputs: int, feed: tuple[Any, ...] = ()) -> Runtime:
    """inject nodes (one per `feed` value) → the converted node → one debug node per output."""
    nodes = [NodeDef(f"in{i}", "inject", "f1", {"payload": json.dumps(v)}, wires=[[conv["id"]]]) for i, v in enumerate(feed)]
    nodes.append(NodeDef(conv["id"], "function", "f1", conv["config"], wires=[[f"dbg{k}"] for k in range(outputs)]))
    nodes += [NodeDef(f"dbg{k}", "debug", "f1", {"output": "msg"}) for k in range(outputs)]
    rt = Runtime(default_registry())
    res = await rt.deploy([FlowDef("f1", "Flow", nodes)])
    assert not res.errors, res.errors
    return rt


async def fire(rt: Runtime, ids: list[str], wait: float = 0.05) -> None:
    for node_id in ids:
        assert rt.inject(node_id)
    await asyncio.sleep(wait)


def received(rt: Runtime, node_id: str) -> list[dict[str, Any]]:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug" and e["nodeId"] == node_id]


def payloads(rt: Runtime, node_id: str) -> list[Any]:
    """Numeric payloads a debug node got, sorted: messages from several injects may arrive in any order."""
    return sorted(m["payload"] for m in received(rt, node_id))


# ------------------------------------------------------------------ fixture, end to end


def test_fixture_imports_the_disabled_tab_as_disabled():
    r = convert(fixture())
    assert [(t["label"], t.get("disabled", False)) for t in r["tabs"]] == [
        ("Climate", False),
        ("Lights", False),
        ("Old stuff", True),
    ]
    assert [s["label"] for s in r["subflows"]] == ["Smooth"]
    # 24 converted nodes + the link out and link in + the MQTT broker node (first tab) + its shortcut (second
    # tab) + the inject of the disabled tab
    assert r["stats"] == {"tabs": 3, "subflows": 1, "nodes": 29, "warnings": 3}


def test_fixture_node_types_per_tab():
    r = convert(fixture())
    climate = sorted(n["type"] for n in tab_of(r, "Climate")["nodes"])
    lights = sorted(n["type"] for n in tab_of(r, "Lights")["nodes"])
    assert climate == [
        "catch",
        "change",
        "debug",
        "function",
        "http-request",
        "inject",
        "link-out",  # "to lights": kept, targets the link in of the Lights tab
        "mqtt-broker",  # the Home broker of the export: first used in this tab
        "mqtt-in",
        "mqtt-out",
        "subflow:aa11bb22cc33dd44",
        "switch",
        "ui-gauge",
    ]
    assert lights == [
        "comment",
        "debug",
        "delay",
        "exec",
        "filter",
        "link-in",  # "from climate"
        "mqtt-out",
        "server-ref",  # a shortcut to the broker of the Climate tab
        "template",
        "ui-switch",
        "ui-text",
    ]


def test_fixture_mqtt_nodes_use_the_broker_through_service_wires():
    r = convert(fixture())
    climate, lights = tab_of(r, "Climate"), tab_of(r, "Lights")
    [broker] = [n for n in climate["nodes"] if n["type"] == "mqtt-broker"]
    [ref] = [n for n in lights["nodes"] if n["type"] == "server-ref"]
    assert broker["config"]["address"] == "192.168.1.10:1883"
    assert ref["config"]["server"] == broker["id"]
    assert service_wires(climate) == sorted((broker["id"], n["id"]) for n in climate["nodes"] if n["type"] in ("mqtt-in", "mqtt-out"))
    assert service_wires(lights) == [(ref["id"], "e3e3e3e3e3e3e3e3")]


def test_fixture_link_between_tabs_is_kept_as_link_nodes():
    r = convert(fixture())
    climate, lights = tab_of(r, "Climate"), tab_of(r, "Lights")
    [out] = [n for n in climate["nodes"] if n["type"] == "link-out"]
    [inn] = [n for n in lights["nodes"] if n["type"] == "link-in"]
    assert out["id"] == "c3c3c3c3c3c3c3c3" and inn["id"] == "d1d1d1d1d1d1d1d1"
    assert out["config"]["channel"] == inn["config"]["channel"] == "from climate"
    assert {"source": "c2c2c2c2c2c2c2c2", "output": 0, "target": "c3c3c3c3c3c3c3c3"} in climate["edges"]  # the wire into the link out
    assert targets(lights, "d1d1d1d1d1d1d1d1") == ["d2d2d2d2d2d2d2d2"]  # what the link in is wired to
    assert not any("another flow tab" in w for w in warnings(r))


def test_fixture_junction_disappears_and_its_targets_are_wired_directly():
    lights = tab_of(convert(fixture()), "Lights")
    assert "e2e2e2e2e2e2e2e2" not in {n["id"] for n in lights["nodes"]}
    assert targets(lights, "e1e1e1e1e1e1e1e1") == ["e3e3e3e3e3e3e3e3", "e4e4e4e4e4e4e4e4"]


def test_fixture_nodes_of_the_disabled_tab_are_converted():
    r = convert(fixture())
    assert [n["id"] for n in tab_of(r, "Old stuff")["nodes"]] == ["ffff000000000001"]


def test_fixture_result_is_accepted_by_the_api_model_and_every_config_is_valid():
    r = convert(fixture())
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})
    for container in [*r["tabs"], *r["subflows"]]:
        for n in container["nodes"]:
            valid(n)


# ------------------------------------------------------------------ ids


def test_dotted_ids_are_sanitized_and_stay_unique():
    r = convert([TAB, N("debug", "a1.b2"), N("inject", "a1-b2", payloadType="str", payload="x", wires=[["a1.b2"]])])
    nodes = tab_of(r, "Test")["nodes"]
    assert [n["id"] for n in nodes] == ["a1-b2", "a1-b2-2"]  # "a1.b2" → "a1-b2", the editor's "a1-b2" moves aside
    assert tab_of(r, "Test")["edges"] == [{"source": "a1-b2-2", "output": 0, "target": "a1-b2"}]
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


def test_taken_ids_are_renamed_and_references_follow_them():
    taken = {"1111111111111111", "c2c2c2c2c2c2c2c2", "f1a2b3c4d5e6f708"}
    r = convert(fixture(), taken)
    climate = tab_of(r, "Climate")
    ids = [n["id"] for t in r["tabs"] for n in t["nodes"]] + [n["id"] for s in r["subflows"] for n in s["nodes"]]
    assert "1111111111111111" not in ids and "c2c2c2c2c2c2c2c2" not in ids
    assert "1111111111111111-2" in ids and "c2c2c2c2c2c2c2c2-2" in ids
    assert climate["id"] == "f1a2b3c4d5e6f708-2"
    assert len(ids) == len(set(ids))
    # edges follow the renamed node
    assert targets(climate, "1111111111111111-2") == ["2222222222222222"]
    assert targets(climate, "c1c1c1c1c1c1c1c1") == ["c2c2c2c2c2c2c2c2-2"]
    # the catch node's selection follows it too
    [catch] = [n for n in climate["nodes"] if n["type"] == "catch"]
    assert catch["config"] == {"scope": "selected nodes", "nodes": ["c2c2c2c2c2c2c2c2-2"]}
    # the ids that were not taken are kept
    assert "2222222222222222" in ids
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


# ------------------------------------------------------------------ handlers: inject, debug, comment, catch, status


@pytest.mark.parametrize(
    "fields, config",
    [
        ({"payloadType": "date"}, {"payload": "timestamp", "topic": ""}),
        ({"payloadType": "num", "payload": 42}, {"payload": "42", "topic": ""}),
        ({"payloadType": "str", "payload": "42"}, {"payload": '"42"', "topic": ""}),  # text that looks like JSON stays text
        ({"payloadType": "str", "payload": "hello"}, {"payload": "hello", "topic": ""}),
        ({"payloadType": "json", "payload": '{"a": 1}'}, {"payload": '{"a": 1}', "topic": ""}),
        ({"payloadType": "bool", "payload": "true"}, {"payload": "true", "topic": ""}),
        ({"payloadType": "str", "payload": "x", "topic": "t"}, {"payload": "x", "topic": "t"}),
        ({"payloadType": "str", "payload": "x", "repeat": "5"}, {"payload": "x", "topic": "", "repeat": "interval", "interval": 5.0}),
        ({"payloadType": "str", "payload": "x", "repeat": "0.05"}, {"payload": "x", "topic": "", "repeat": "interval", "interval": 0.1}),
        ({"payloadType": "str", "payload": "x", "once": True}, {"payload": "x", "topic": "", "once": True}),
    ],
    ids=["date", "num", "str-json-looking", "str", "json", "bool", "topic", "repeat", "repeat-min", "once"],
)
def test_inject_payload_repeat_and_once(fields, config):
    n = one(N("inject", **fields))
    assert (n["type"], n["config"]) == ("inject", config)  # repeat below 0.1 s is raised to 0.1 s


@pytest.mark.parametrize(
    ("crontab", "cron"),
    [
        ("0 * * * *", "0 * * * *"),
        # what Node-RED's editor writes: at a time on some days, every N minutes between hours
        ("00 08 * * 1,2,3,4,5", "00 08 * * 1,2,3,4,5"),
        ("*/5 8-17 * * *", "*/5 8-17 * * *"),
    ],
)
def test_inject_crontab_becomes_cron(crontab, cron):
    r = convert_nodes(N("inject", payloadType="date", crontab=crontab))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"payload": "timestamp", "topic": "", "repeat": "cron", "cron": cron}
    assert not any("cron" in w for w in warnings(r))


@pytest.mark.parametrize("crontab", ["0 0 * * * *", "nope", "0 0 30 2 *"])
def test_inject_unreadable_crontab_is_dropped_with_a_warning(crontab):
    r = convert_nodes(N("inject", payloadType="date", crontab=crontab))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"payload": "timestamp", "topic": ""}
    assert any(f"cron schedule {crontab!r} cannot be read" in w for w in warnings(r))


@pytest.mark.parametrize("complete, output", [("true", "msg"), ("payload", "msg.payload"), ("error", "msg.error"), ("topic", "msg.topic")])
def test_debug_complete_selects_the_output(complete, output):
    assert one(N("debug", complete=complete, active=True, console=False))["config"] == {"output": output, "active": True, "console": False}


def test_debug_inactive_and_console_flags():
    cfg = one(N("debug", complete="payload", active=False, console="true"))["config"]
    assert cfg == {"output": "msg.payload", "active": False, "console": True}


def test_comment_info_becomes_text():
    assert one(N("comment", info="Ceiling light and **status**"))["config"] == {"text": "Ceiling light and **status**"}


@pytest.mark.parametrize("type_", ["catch", "status"])
def test_catch_and_status_scope_list_selects_the_mapped_nodes(type_):
    r = convert_nodes(N("inject", "a", wires=[["s"]]), N(type_, "s", scope=["a", "gone"]))
    [sel] = [n for n in tab_of(r, "Test")["nodes"] if n["type"] == type_]
    assert sel["config"] == {"scope": "selected nodes", "nodes": ["a"]}


@pytest.mark.parametrize("type_", ["catch", "status"])
def test_catch_and_status_null_scope_means_all_nodes(type_):
    assert one(N(type_, scope=None))["config"] == {}


def test_catch_uncaught_option_is_reported():
    r = convert_nodes(N("catch", scope=None, uncaught=True))
    assert any("ignore errors handled by other Catch nodes" in w for w in warnings(r))


# ------------------------------------------------------------------ handlers: function, template


def test_function_keeps_javascript_as_comments_and_keeps_outputs():
    r = convert_nodes(N("function", name="average", func="msg.payload = 1;\nreturn msg;", initialize="var a = [];", outputs=2, wires=[[], []]))
    node = tab_of(r, "Test")["nodes"][0]
    code = node["config"]["code"]
    assert node["type"] == "function" and node["config"]["outputs"] == 2
    assert "#     msg.payload = 1;" in code and "#     return msg;" in code and "#     var a = [];" in code
    assert 'node.status("yellow", "to port from JavaScript")' in code
    assert "def on_message(msg, send):\n    return None" in code
    assert any("JavaScript function" in w for w in warnings(r))
    valid(node)


@pytest.mark.parametrize(
    "template, expected",
    [
        ("Hi {{x}}", "Hi {{ x }}"),
        ("Triple {{{x}}}", "Triple {{ x }}"),
        ("Already {{ x }}", "Already {{ x }}"),
        ("{{msg.payload}}", "{{ payload }}"),
        ("{{ msg.topic }}!", "{{ topic }}!"),
    ],
)
def test_template_mustache_becomes_jinja(template, expected):
    assert one(N("template", template=template))["config"] == {"template": expected, "format": "text"}


def test_template_mustache_sections_are_reported():
    r = convert_nodes(N("template", template="{{#items}}{{x}}{{/items}}"))
    assert any("Mustache sections" in w for w in warnings(r))


@pytest.mark.parametrize("output, fmt", [("json", "json"), ("yaml", "yaml"), ("str", "text")])
def test_template_output_becomes_format(output, fmt):
    assert one(N("template", template="x", output=output))["config"]["format"] == fmt


def test_template_output_to_another_property_is_reported():
    r = convert_nodes(N("template", template="x", field="topic"))
    assert any("'topic' not supported" in w for w in warnings(r))


# ------------------------------------------------------------------ handlers: switch


@pytest.mark.parametrize(
    "rules, expected",
    [
        ([{"t": "gt", "v": "24", "vt": "num"}, {"t": "else"}], (">", "24", True)),
        ([{"t": "lte", "v": "5", "vt": "num"}], ("<=", "5", False)),
        ([{"t": "cont", "v": "err", "vt": "str"}], ("contains", "err", False)),
        ([{"t": "regex", "v": "^a.*"}], ("regex", "^a.*", False)),
    ],
    ids=["gt-else", "lte-alone", "contains", "regex"],
)
def test_switch_single_simple_rule_is_a_native_switch(rules, expected):
    n = one(switch(rules, checkall="true"))
    operator, value, otherwise = expected
    assert n["type"] == "switch"
    assert n["config"] == {"property": "msg.payload", "operator": operator, "value": value, "otherwise": otherwise}


@pytest.mark.parametrize(
    "rules",
    [
        [{"t": "gt", "v": "20", "vt": "num"}, {"t": "btwn", "v": "0", "vt": "num", "v2": "20", "v2t": "num"}, {"t": "else"}],
        [{"t": "eq", "v": "ON", "vt": "str"}, {"t": "else"}],  # equality on text is not a native rule
        [{"t": "regex", "v": "abc", "case": True}],  # case-insensitive regex is not native either
    ],
    ids=["several-rules", "text-equality", "case-insensitive"],
)
def test_switch_several_rules_becomes_a_python_function(rules):
    r = convert_nodes(switch(rules, checkall="false", wires=[[]] * len(rules)))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["type"] == "function" and n["config"]["outputs"] == len(rules)
    assert any("Switch with several rules" in i["message"] for i in r["report"])
    valid(n)


def test_switch_several_rules_code_implements_the_comparisons():
    rules = [{"t": "gt", "v": "20", "vt": "num"}, {"t": "btwn", "v": "0", "vt": "num", "v2": "20", "v2t": "num"}, {"t": "else"}]
    code = one(switch(rules, checkall="false", wires=[[]] * 3))["config"]["code"]
    assert "_test(value, '>', 20)" in code
    assert "_test(value, '>=', 0) and _test(value, '<=', 20)" in code
    assert "not matched" in code


# ------------------------------------------------------------------ handlers: change


@pytest.mark.parametrize(
    "rule, config",
    [
        ({"t": "set", "p": "payload", "pt": "msg", "to": "OFF", "tot": "str"}, {"action": "set", "property": "msg.payload", "to": "OFF"}),
        ({"t": "set", "p": "payload", "pt": "msg", "to": "5", "tot": "num"}, {"action": "set", "property": "msg.payload", "to": "5"}),
        ({"t": "set", "p": "payload", "pt": "msg", "to": "42", "tot": "str"}, {"action": "set", "property": "msg.payload", "to": '"42"'}),
        ({"t": "delete", "p": "topic", "pt": "msg"}, {"action": "delete", "property": "msg.topic"}),
        ({"t": "move", "p": "payload", "pt": "msg", "to": "result", "tot": "msg"}, {"action": "move", "property": "msg.payload", "to": "msg.result"}),
        (
            {"t": "change", "p": "payload", "pt": "msg", "from": "a", "fromt": "str", "to": "b", "tot": "str"},
            {"action": "change", "property": "msg.payload", "search": "a", "to": "b"},
        ),
    ],
    ids=["set-str", "set-num", "set-str-json-looking", "delete", "move", "change"],
)
def test_change_single_rule_is_a_native_change(rule, config):
    n = one(N("change", rules=[rule]))
    assert (n["type"], n["config"]) == ("change", config)


def test_change_several_rules_becomes_a_python_function():
    rules = [{"t": "set", "p": "payload", "pt": "msg", "to": "ON", "tot": "str"}, {"t": "delete", "p": "topic", "pt": "msg"}]
    r = convert_nodes(N("change", rules=rules))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["type"] == "function" and n["config"]["outputs"] == 1
    assert any("Change node converted to a Function node" in i["message"] for i in r["report"])
    valid(n)


# ------------------------------------------------------------------ handlers: range, delay, trigger, rbe, json


def test_range_maps_fields_and_clamping_by_action():
    base = {"minin": "0", "maxin": "1023", "minout": "0", "maxout": "100", "round": False}
    cfg = one(N("range", action="scale", **base))["config"]
    assert cfg == {"from_min": 0.0, "from_max": 1023.0, "to_min": 0.0, "to_max": 100.0, "clamp": False, "round": False}
    assert one(N("range", action="clamp", **{**base, "round": True}))["config"] == {**cfg, "clamp": True, "round": True}


def test_range_wrap_mode_is_reported_and_clamps():
    r = convert_nodes(N("range", action="roll", minin="0", maxin="1", minout="0", maxout="1"))
    assert any("wrap" in w for w in warnings(r))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"]["clamp"] is True


def test_delay_fixed_time_in_minutes_becomes_seconds():
    cfg = one(N("delay", pauseType="delay", timeout="2", timeoutUnits="minutes"))["config"]
    assert cfg["mode"] == "delay" and cfg["seconds"] == pytest.approx(120.0)


def test_delay_rate_limit_two_per_minute_is_thirty_seconds():
    r = convert_nodes(N("delay", pauseType="rate", rate="2", nbRateUnits="1", rateUnits="minute", drop=True))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"mode": "rate limit", "seconds": 30.0}
    assert any("drops intermediate messages" in i["message"] for i in r["report"])


@pytest.mark.parametrize(
    "fields, after",
    [
        ({"duration": "250", "units": "ms"}, 0.25),
        ({"duration": "5", "units": "s"}, 5.0),
        ({"duration": "2", "units": "min"}, 120.0),
        ({"duration": "1", "units": "hr"}, 3600.0),
    ],
    ids=["ms", "s", "min", "hr"],
)
def test_trigger_units(fields, after):
    cfg = one(N("trigger", op1="1", op1type="str", op2="0", op2type="str", **fields))["config"]
    assert cfg["after"] == pytest.approx(after)
    assert cfg["first"] == '"1"' and cfg["then"] == '"0"'  # text values, as in Inject


def test_rbe_on_change_and_deadband_with_gap():
    assert one(N("rbe", func="rbe", gap="0"))["config"] == {"mode": "on change"}
    assert one(N("rbe", func="deadband", gap="0.5"))["config"] == {"mode": "deadband", "band": 0.5}


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"action": ""}, {"property": "data.x", "action": "auto", "pretty": False}),
        ({"action": "obj"}, {"property": "data.x", "action": "to object", "pretty": False}),
        ({"action": "str", "pretty": True}, {"property": "data.x", "action": "to text", "pretty": True}),
    ],
    ids=["auto", "to-object", "to-text-pretty"],
)
def test_json_node_converts(fields, expected):
    node = one(N("json", property="data.x", **fields))
    assert node["type"] == "json"
    assert node["config"] == expected


def test_json_node_property_drops_the_msg_prefix():
    assert one(N("json", property="msg.data.raw", action=""))["config"]["property"] == "data.raw"


# ------------------------------------------------------------------ handlers: yaml, xml, csv, html, split, join


def test_yaml_node_converts():
    node = one(N("yaml", property="msg.data.raw"))
    assert node["type"] == "yaml"
    assert node["config"] == {"property": "data.raw", "action": "auto"}


def test_xml_node_converts_and_keeps_its_attribute_and_text_keys():
    node = one(N("xml", property="payload", attr="", chr=""))
    assert node["type"] == "xml"
    assert node["config"] == {"property": "payload", "action": "auto", "attr_key": "$", "text_key": "_"}
    node = one(N("xml", property="payload", attr="@", chr="#text"))
    assert node["config"] == {"property": "payload", "action": "auto", "attr_key": "@", "text_key": "#text"}


def test_csv_node_converts():
    node = one(
        N(
            "csv", temp="a,b", sep=";", hdrin=True, hdrout="none", multi="mult", skip="2", strings=True,
            include_empty_strings=True, quo='"', ret="\n", include_null_values=False, strict=False,
        )
    )  # fmt: skip
    assert node["type"] == "csv"
    assert node["config"] == {
        "columns": "a,b", "separator": ";", "header_in": True, "skip": 2, "parse_numbers": True,
        "keep_empty": True, "output": "a single array", "header_out": "never",
    }  # fmt: skip


def test_csv_node_tab_separator_and_header_out_values():
    assert one(N("csv", sep="\t"))["config"]["separator"] == "\\t"
    assert one(N("csv", hdrout="all"))["config"]["header_out"] == "always"
    assert one(N("csv", hdrout="once"))["config"]["header_out"] == "first message only"
    assert one(N("csv", multi="one"))["config"]["output"] == "one message per row"


def test_html_node_converts():
    node = one(N("html", property="msg.data.html", tag="h1.title", ret="attr", outproperty="payload", **{"as": "multi"}))
    assert node["type"] == "html"
    assert node["config"] == {"property": "data.html", "selector": "h1.title", "output": "attributes", "send": "one message per element"}
    assert one(N("html", tag="p", ret="text", **{"as": "single"}))["config"] == {
        "property": "payload", "selector": "p", "output": "text", "send": "a single array",
    }  # fmt: skip


def test_split_node_converts_by_separator_and_by_length():
    node = one(N("split", splt="\\n", spltType="str", arraySplt=1, addname="topic", stream=False))
    assert node["type"] == "split"
    assert node["config"] == {"text_by": "separator", "separator": "\\n", "array_length": 1, "key_to": "topic"}
    node = one(N("split", splt="5", spltType="len", arraySplt=2, addname=""))
    assert node["config"] == {"text_by": "length", "text_length": 5, "array_length": 2, "key_to": ""}


def test_join_node_converts_automatic_and_manual_modes():
    assert one(N("join", mode="auto", build="array", propertyType="full", count=0, timeout=0))["config"] == {"mode": "automatic"}
    node = one(N("join", mode="custom", build="string", propertyType="msg", property="data.parts", joiner="\\n", count="3", timeout="2.5"))
    assert node["type"] == "join"
    assert node["config"] == {"mode": "manual", "property": "data.parts", "build": "a text", "joiner": "\\n", "count": 3, "timeout": 2.5}
    whole = one(N("join", mode="custom", build="object", propertyType="full", property="payload", count="", timeout=""))
    assert whole["config"] == {"mode": "manual", "property": "", "build": "an object", "count": 0, "timeout": 0}
    assert one(N("join", mode="custom", build="merged", propertyType="msg", property="payload"))["config"]["build"] == "a merged object"


@pytest.mark.parametrize(
    "node, word",
    [
        (N("json", property="payload", action="", schema='{"type": "object"}'), "schema"),
        (N("csv", quo="'"), "quote"),
        (N("csv", ret="\r\n"), "line ending"),
        (N("csv", include_null_values=True), "null"),
        (N("csv", strict=True), "strict"),
        (N("html", property="payload", tag="a", outproperty="out"), "outproperty"),
        (N("split", splt=",", spltType="str", stream=True), "stream"),
        (N("split", splt="10", spltType="bin"), "bin"),
        (N("join", mode="custom", build="buffer", propertyType="msg", property="payload"), "buffer"),
        (N("join", mode="auto", key="payload"), "key"),
        (N("join", mode="auto", accumulate=True), "accumulate"),
        (N("join", mode="reduce", propertyType="msg", property="payload"), "reduce"),
    ],
    ids=["json-schema", "csv-quo", "csv-ret", "csv-null", "csv-strict", "html-outproperty", "split-stream", "split-bin", "join-buffer", "join-key", "join-accumulate", "join-reduce"],
)  # fmt: skip
def test_parser_and_sequence_unsupported_options_are_reported(node, word):
    assert any(word in w for w in warnings(convert_nodes(node)))


def test_csv_node_as_node_red_exports_it_converts_without_warnings():
    """Node-RED keeps the separator and line ending escaped (backslash + letter) in its export."""
    n = N("csv", sep="\\t", quo='"', ret="\\n", temp="", skip="0", strings=True, hdrin="", hdrout="none", multi="one")
    result = convert_nodes(n)
    assert warnings(result) == []
    assert result["tabs"][0]["nodes"][0]["config"]["separator"] == "\\t"
    assert any("line ending" in w for w in warnings(convert_nodes(N("csv", ret="\\r\\n"))))


PARSER_JUNK = [
    pytest.param(N("json", property=None, action=7, pretty=None, schema=5), "json", id="json"),
    pytest.param(N("yaml", property=["x"]), "yaml", id="yaml"),
    pytest.param(N("xml", property=None, attr=None, chr=5), "xml", id="xml"),
    pytest.param(
        N("csv", temp=None, sep=None, hdrin="maybe", skip="abc", strings=None, multi="weird", hdrout=None, quo=None, ret=None, include_null_values=[1], strict={}),
        "csv", id="csv",
    ),  # fmt: skip
    pytest.param(N("csv", sep="ab", skip=-4), "csv", id="csv-multi-char-separator"),
    pytest.param(N("html", property=None, tag=None, ret=["a"], outproperty=5, **{"as": None}), "html", id="html"),
    pytest.param(N("split", splt=None, spltType=7, arraySplt="x", addname=5, stream=None), "split", id="split"),
    pytest.param(N("split", splt="", spltType="len", arraySplt=-3, addname=None), "split", id="split-empty-length"),
    pytest.param(N("split", splt="", spltType="str"), "split", id="split-empty-separator"),
    pytest.param(N("join", mode=None, build=["x"], propertyType=None, property=None, joiner=None, count="abc", timeout=[1], key=None), "join", id="join"),
    pytest.param(N("join", mode="custom", build=None, propertyType="msg", property=None, count=-4, timeout="-2"), "join", id="join-negative"),
]  # fmt: skip


@pytest.mark.parametrize("node, type_", PARSER_JUNK)
def test_parser_and_sequence_junk_values_convert_to_their_own_type(node, type_):
    # a conversion that raises would become a placeholder Function node: the type tells the two apart
    r = convert_nodes(node)
    [converted] = tab_of(r, "Test")["nodes"]
    assert converted["type"] == type_
    valid(converted)


# ------------------------------------------------------------------ handlers: sort and batch


@pytest.mark.parametrize(
    "node, config",
    [
        pytest.param(
            N("sort", target="payload", targetType="msg", msgKey="payload", msgKeyType="elem", seqKey="payload", seqKeyType="msg", order="ascending", as_num=False),
            {"target": "a list in the message", "property": "payload", "key": "", "order": "ascending", "as_numbers": False},
            id="list-elem",
        ),
        pytest.param(
            N("sort", target="payload", targetType="msg", msgKey="$.t", msgKeyType="jsonata", order="ascending", as_num=False),
            {"target": "a list in the message", "property": "payload", "key": "t", "order": "ascending", "as_numbers": False},
            id="list-jsonata-path",
        ),
        pytest.param(
            N("sort", target="payload", targetType="msg", msgKeyType="elem", order="descending", as_num=True),
            {"target": "a list in the message", "property": "payload", "key": "", "order": "descending", "as_numbers": True},
            id="list-elem-descending-as-numbers",
        ),
        pytest.param(
            N("sort", targetType="seq", seqKey="payload", seqKeyType="msg", order="ascending", as_num=False),
            {"target": "a sequence of messages", "key": "payload", "order": "ascending", "as_numbers": False},
            id="seq-msg",
        ),
        pytest.param(
            N("sort", targetType="seq", seqKey="$.topic", seqKeyType="jsonata", order="descending", as_num=True),
            {"target": "a sequence of messages", "key": "topic", "order": "descending", "as_numbers": True},
            id="seq-jsonata-path-descending-as-numbers",
        ),
    ],
)
def test_sort_node_converts(node, config):
    converted = one(node)
    assert converted["type"] == "sort"
    assert converted["config"] == config


@pytest.mark.parametrize(
    "node, config",
    [
        pytest.param(
            N("batch", mode="count", count="10", overlap="0", interval="10", allowEmptySequence=False, topics=[]),
            {"mode": "count", "count": 10, "overlap": 0},
            id="count",
        ),
        pytest.param(N("batch", mode="count", count=5, overlap="3"), {"mode": "count", "count": 5, "overlap": 3}, id="count-overlap"),
        pytest.param(
            N("batch", mode="interval", interval="2.5", count="10", overlap="0", allowEmptySequence=False, topics=[]),
            {"mode": "interval", "interval": 2.5},
            id="interval",
        ),
    ],
)
def test_batch_node_converts(node, config):
    converted = one(node)
    assert converted["type"] == "batch"
    assert converted["config"] == config


@pytest.mark.parametrize(
    "node, word",
    [
        (N("sort", targetType="msg", msgKeyType="jsonata", msgKey="$sum(items)"), "JSONata"),
        (N("sort", targetType="seq", seqKeyType="jsonata", seqKey="payload.a + 1"), "JSONata"),
        (N("sort", order="shuffle"), "order"),
        (N("batch", mode="count", count="3", overlap="3"), "overlap"),
        (N("batch", mode="count", count="5000", overlap="0"), "count"),
        (N("batch", mode="count", count="4", overlap="-2"), "overlap"),
        (N("batch", mode="interval", interval="0"), "interval"),
        (N("batch", mode="interval", interval="5", allowEmptySequence=True), "empty"),
        (N("batch", mode="concat", count="4", overlap="0"), "concat"),
    ],
    ids=["sort-list-jsonata", "sort-seq-jsonata", "sort-shuffle", "batch-overlap", "batch-count", "batch-overlap-negative", "batch-interval", "batch-allow-empty", "batch-concat"],
)  # fmt: skip
def test_sort_and_batch_unsupported_options_are_reported(node, word):
    r = convert_nodes(node)
    assert any(word in w for w in warnings(r))
    for n in tab_of(r, "Test")["nodes"]:
        valid(n)


def test_sort_jsonata_expression_that_is_not_a_path_becomes_the_item_itself():
    assert one(N("sort", targetType="msg", msgKeyType="jsonata", msgKey="$sum(items)"))["config"]["key"] == ""
    assert one(N("sort", targetType="seq", seqKeyType="jsonata", seqKey="$"))["config"]["key"] == ""


def test_batch_values_are_clamped_with_their_warnings():
    assert one(N("batch", mode="count", count="3", overlap="3"))["config"] == {"mode": "count", "count": 3, "overlap": 2}
    assert one(N("batch", mode="count", count="5000", overlap="0"))["config"] == {"mode": "count", "count": 1000, "overlap": 0}
    assert one(N("batch", mode="interval", interval="0"))["config"] == {"mode": "interval", "interval": 10.0}
    assert one(N("batch", mode="concat", count="4", overlap="1"))["config"] == {"mode": "count", "count": 4, "overlap": 1}


SORT_BATCH_JUNK = [
    pytest.param(
        N("sort", target=None, targetType=None, msgKey=None, msgKeyType=None, seqKey=None, seqKeyType=None, order=None, as_num=None),
        "sort", id="sort",
    ),  # fmt: skip
    pytest.param(
        N("sort", target=["x"], targetType=7, msgKey=5, msgKeyType=["jsonata"], seqKey=[None], seqKeyType={}, order={}, as_num="maybe"),
        "sort", id="sort-wrong-types",
    ),  # fmt: skip
    pytest.param(N("sort", targetType="seq", seqKey=None, seqKeyType="jsonata"), "sort", id="sort-seq-jsonata-missing"),
    pytest.param(N("sort", targetType="msg", msgKey=float("nan"), msgKeyType="jsonata"), "sort", id="sort-jsonata-nan"),
    pytest.param(
        N("batch", mode=None, count=None, overlap=None, interval=None, allowEmptySequence=None, topics=None),
        "batch", id="batch",
    ),  # fmt: skip
    pytest.param(
        N("batch", mode=["count"], count="abc", overlap="x", interval="NaN", allowEmptySequence={}, topics="oops"),
        "batch", id="batch-wrong-types",
    ),  # fmt: skip
    pytest.param(N("batch", mode="count", count=float("inf"), overlap=-5), "batch", id="batch-infinite-count"),
    pytest.param(N("batch", mode="count", count=True, overlap=True), "batch", id="batch-bool-count"),
    pytest.param(N("batch", mode="interval", interval=-3), "batch", id="batch-negative-interval"),
    pytest.param(N("batch", mode="count", count="1e999", overlap="1e999"), "batch", id="batch-huge-text"),
]  # fmt: skip


@pytest.mark.parametrize("node, type_", SORT_BATCH_JUNK)
def test_sort_and_batch_junk_values_convert_to_their_own_type(node, type_):
    r = convert_nodes(node)
    [converted] = tab_of(r, "Test")["nodes"]
    assert converted["type"] == type_
    valid(converted)


# ------------------------------------------------------------------ handlers: mqtt


MQTT_BROKER = {"id": "b0", "type": "mqtt-broker", "broker": "192.168.1.10", "port": "1883"}
TAB2 = {"id": "t2", "type": "tab", "label": "Other"}


def broker_of(r: dict[str, Any], label: str = "Test") -> dict[str, Any]:
    """The one MQTT broker node the import added to the tab `label`."""
    [broker] = [n for n in tab_of(r, label)["nodes"] if n["type"] == "mqtt-broker"]
    return broker


def test_mqtt_in_uses_the_broker_through_a_service_wire():
    r = convert_nodes(MQTT_BROKER, N("mqtt in", id_="m1", broker="b0", topic="home/#", qos="1", datatype="auto-detect"))
    tab = tab_of(r, "Test")
    broker = broker_of(r)
    assert broker["config"]["address"] == "192.168.1.10:1883"
    assert {n["id"]: n["type"] for n in tab["nodes"]} == {"m1": "mqtt-in", broker["id"]: "mqtt-broker"}
    [m] = [n for n in tab["nodes"] if n["type"] == "mqtt-in"]
    assert m["config"] == {"topic": "home/#", "qos": 1, "output": "auto"}  # no broker setting any more
    assert tab["edges"] == [{"source": broker["id"], "target": "m1", "service": "broker"}]
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


@pytest.mark.parametrize("datatype, output", [("utf8", "string"), ("json", "json"), ("buffer", "bytes"), ("auto-detect", "auto")])
def test_mqtt_in_datatype_mapping(datatype, output):
    assert one(N("mqtt in", broker="b0", topic="t", datatype=datatype), MQTT_BROKER)["config"]["output"] == output


def test_mqtt_in_without_topic_listens_to_everything():
    assert one(N("mqtt in", broker="b0", topic=""), MQTT_BROKER)["config"]["topic"] == "#"


def test_mqtt_broker_url_prefix_and_port_are_resolved():
    broker = {"id": "b1", "type": "mqtt-broker", "broker": "mqtt://broker.local", "port": "1884"}
    assert broker_of(convert_nodes(broker, N("mqtt in", broker="b1", topic="t")))["config"]["address"] == "broker.local:1884"
    no_port = {"id": "b2", "type": "mqtt-broker", "broker": "plain.local"}
    assert broker_of(convert_nodes(no_port, N("mqtt in", broker="b2", topic="t")))["config"]["address"] == "plain.local:1883"


def test_mqtt_out_qos_topic_and_retain_text():
    cfg = one(N("mqtt out", broker="b0", topic="home/ac/set", qos="", retain="true"), MQTT_BROKER)["config"]
    assert cfg == {"topic": "home/ac/set", "qos": 0, "retain": True}
    assert one(N("mqtt out", broker="b0", topic="t", qos="2", retain="false"), MQTT_BROKER)["config"] == {
        "topic": "t",
        "qos": 2,
        "retain": False,
    }


def test_mqtt_tls_is_imported_and_the_username_is_kept_without_its_password():
    broker = {**MQTT_BROKER, "usetls": True, "user": "u", "credentials": {"password": "p"}}
    r = convert_nodes(broker, N("mqtt out", broker="b0", topic="t"))
    config = broker_of(r)["config"]
    assert config["tls"] is True
    assert config["username"] == "u"
    assert "password" not in config  # secrets are not in the flow file: the user sets it on the broker node
    msgs = warnings(r)
    assert any("password" in m for m in msgs)
    assert not any("TLS" in m for m in msgs)


def test_mqtt_broker_without_tls_or_username_is_imported_plain():
    config = broker_of(convert_nodes(MQTT_BROKER, N("mqtt out", broker="b0", topic="t")))["config"]
    assert "tls" not in config and "username" not in config
    assert config["address"] == "192.168.1.10:1883"


# ------------------------------------------------------------------ mqtt: broker nodes, shortcuts, options


def test_one_broker_shared_by_two_tabs_is_a_broker_node_and_a_shortcut():
    r = convert_nodes(MQTT_BROKER, TAB2, N("mqtt in", "m1", broker="b0", topic="a"), N("mqtt out", "m2", z="t2", broker="b0", topic="b"))
    first, second = tab_of(r, "Test"), tab_of(r, "Other")
    broker = broker_of(r)
    [ref] = [n for n in second["nodes"] if n["type"] == "server-ref"]
    assert ref["id"] == f"{broker['id']}-ref"
    assert ref["config"]["server"] == broker["id"]  # the shortcut stands for the broker of the first tab
    assert not [n for n in second["nodes"] if n["type"] == "mqtt-broker"]  # one broker, not one per tab
    assert service_wires(first) == [(broker["id"], "m1")]
    assert service_wires(second) == [(ref["id"], "m2")]
    for node in [*first["nodes"], *second["nodes"]]:
        valid(node)
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


def test_broker_goes_to_the_first_tab_that_uses_it():
    r = convert_nodes(MQTT_BROKER, TAB2, N("mqtt in", "m1", z="t2", broker="b0", topic="a"))
    assert [n["type"] for n in tab_of(r, "Test")["nodes"]] == []
    assert broker_of(r, "Other")["config"]["address"] == "192.168.1.10:1883"
    assert not any(n["type"] == "server-ref" for t in r["tabs"] for n in t["nodes"])


def test_two_different_brokers_become_two_broker_nodes_without_shortcuts():
    brokers = [
        {"id": "b0", "type": "mqtt-broker", "broker": "one.test", "port": "1883"},
        {"id": "b1", "type": "mqtt-broker", "broker": "two.test", "port": "1884"},
    ]
    r = convert([TAB, TAB2, *brokers, N("mqtt in", "m1", broker="b0", topic="a"), N("mqtt out", "m2", z="t2", broker="b1", topic="b")])
    assert broker_of(r, "Test")["config"]["address"] == "one.test:1883"
    assert broker_of(r, "Other")["config"]["address"] == "two.test:1884"
    assert not any(n["type"] == "server-ref" for t in r["tabs"] for n in t["nodes"])
    assert service_wires(tab_of(r, "Test")) == [(broker_of(r, "Test")["id"], "m1")]
    assert service_wires(tab_of(r, "Other")) == [(broker_of(r, "Other")["id"], "m2")]
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


@pytest.mark.parametrize(
    ("keepalive", "expected"),
    [("abc", 60), (None, 60), ("1", 5), (1, 5), ("99999", 3600), ("30", 30), (7200, 3600)],
    ids=["text-falls-back", "missing", "one-is-raised-to-five", "int-one", "huge-is-capped", "thirty", "int-capped"],
)
def test_keepalive_is_clamped_to_the_broker_range(keepalive, expected):
    broker = {"id": "k1", "type": "mqtt-broker", "broker": "x.test", "keepalive": keepalive}
    config = broker_of(convert_nodes(broker, N("mqtt in", broker="k1", topic="t")))["config"]
    assert REGISTRY.get("mqtt-broker").Config.model_validate(config).keepalive == expected


def test_client_id_is_kept_and_limited_to_the_api_length():
    short = {"id": "k1", "type": "mqtt-broker", "broker": "x.test", "clientid": "bn-1"}
    assert broker_of(convert_nodes(short, N("mqtt in", broker="k1", topic="t")))["config"]["client_id"] == "bn-1"
    long = {"id": "k2", "type": "mqtt-broker", "broker": "x.test", "clientid": "c" * 300}
    config = broker_of(convert_nodes(long, N("mqtt in", broker="k2", topic="t")))["config"]
    assert config["client_id"] == "c" * 200
    assert REGISTRY.get("mqtt-broker").Config.model_validate(config).client_id == "c" * 200


def test_blank_client_id_is_not_imported():
    blank = {"id": "k1", "type": "mqtt-broker", "broker": "x.test", "clientid": "   "}
    assert "client_id" not in broker_of(convert_nodes(blank, N("mqtt in", broker="k1", topic="t")))["config"]


def test_invalid_broker_address_falls_back_to_localhost_with_a_warning():
    bad = {"id": "k1", "type": "mqtt-broker", "broker": "bad host:notaport"}
    r = convert_nodes(bad, N("mqtt in", broker="k1", topic="t"))
    assert broker_of(r)["config"]["address"] == "localhost:1883"
    assert any("bad host:notaport" in m and "localhost:1883" in m for m in warnings(r))
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


def test_missing_broker_configuration_falls_back_to_localhost_with_a_warning():
    r = convert_nodes(N("mqtt in", broker="gone", topic="t"))
    assert broker_of(r)["config"]["address"] == "localhost:1883"
    assert any("not found in the export" in m for m in warnings(r))


def test_two_brokers_on_the_same_address_keep_their_own_settings():
    reader = {"id": "b0", "type": "mqtt-broker", "broker": "plc.local", "port": "1883", "user": "reader"}
    admin = {"id": "b1", "type": "mqtt-broker", "broker": "plc.local", "port": "1883", "user": "admin", "usetls": True}
    r = convert_nodes(reader, admin, N("mqtt in", "m1", broker="b0", topic="a"), N("mqtt out", "m2", broker="b1", topic="b"))
    tab = tab_of(r, "Test")
    [source] = [e["source"] for e in tab["edges"] if e.get("service") == "broker" and e["target"] == "m2"]
    used_by_admin = next(n for n in tab["nodes"] if n["id"] == source)
    assert used_by_admin["config"]["username"] == "admin"
    assert used_by_admin["config"]["tls"] is True


def test_broker_node_takes_the_name_of_the_node_red_broker():
    assert broker_of(convert(fixture()), "Climate")["config"]["name"] == "Home broker"


# ------------------------------------------------------------------ handlers: http


@pytest.mark.parametrize(
    "fields, config",
    [
        ({"method": "post", "url": "/hook/x"}, {"method": "POST", "url": "/hook/x"}),
        ({"method": "get", "url": "hook"}, {"method": "GET", "url": "/hook"}),
    ],
)
def test_http_in_method_and_url(fields, config):
    assert one(N("http in", **fields))["config"] == config


def test_http_in_api_path_is_moved_under_hooks_with_a_warning():
    r = convert_nodes(N("http in", method="get", url="/api/status"))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"method": "GET", "url": "/hooks/api/status"}
    assert any("/api/ is reserved" in w for w in warnings(r))


def test_http_in_unsupported_method_becomes_get_with_a_warning():
    r = convert_nodes(N("http in", method="patch", url="/x"))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"method": "GET", "url": "/x"}
    assert any("PATCH not supported" in w for w in warnings(r))


def test_http_response_status_code():
    assert one(N("http response", statusCode="201"))["config"] == {"status": 201}
    assert one(N("http response", statusCode=""))["config"] == {"status": 200}


@pytest.mark.parametrize("ret, parse", [("obj", "json"), ("txt", "text"), ("bin", "bytes")])
def test_http_request_return_type_becomes_parse(ret, parse):
    cfg = one(N("http request", method="POST", url="https://api.example.com/x", ret=ret))["config"]
    assert cfg == {"method": "POST", "url": "https://api.example.com/x", "parse": parse}


# ------------------------------------------------------------------ handlers: websocket


def test_websocket_in_with_a_listener_is_server_mode():
    listener = {"id": "wl", "type": "websocket-listener", "path": "chat"}
    r = convert_nodes(listener, N("websocket in", server="wl"))
    [n] = tab_of(r, "Test")["nodes"]
    assert (n["type"], n["config"]) == ("websocket", {"mode": "server", "url": "/chat"})


def test_websocket_out_with_a_client_config_is_client_mode():
    client = {"id": "wc", "type": "websocket-client", "path": "ws://10.0.0.5:9000/feed"}
    r = convert_nodes(client, N("websocket out", client="wc"))
    [n] = tab_of(r, "Test")["nodes"]
    assert (n["type"], n["config"]) == ("websocket", {"mode": "client", "url": "ws://10.0.0.5:9000/feed"})


# ------------------------------------------------------------------ handlers: dashboard


def test_ui_gauge_title_is_the_label_and_label_is_the_unit():
    cfg = one(N("ui_gauge", group="group", title="Temperature", label="°C", min="0", max="40"), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "Temperature", "unit": "°C", "min": 0.0, "max": 40.0}


@pytest.mark.parametrize(
    "chart_type, kind",
    [("bar", "bar"), ("horizontalBar", "hbars"), ("line", "line"), (None, "line"), ("pie", "pie"), ("polar-area", "donut"), ("radar", "radar")],
)
def test_ui_chart_kind(chart_type, kind):
    extra = {} if chart_type is None else {"chartType": chart_type}
    cfg = one(N("ui_chart", group="group", label="History", **extra), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "History", "kind": kind}


def test_ui_switch_text_payloads_are_kept_as_text():
    cfg = one(N("ui_switch", group="group", label="Lamp", onvalue="ON", onvalueType="str", offvalue="OFF", offvalueType="str"), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "Lamp", "on": "ON", "off": "OFF"}


def test_ui_switch_boolean_values_are_booleans():
    node = N("ui_switch", group="group", label="L", onvalue="true", onvalueType="bool", offvalue="false", offvalueType="bool")
    cfg = one(node, *DASHBOARD)["config"]
    assert json.loads(cfg["on"]) is True and json.loads(cfg["off"]) is False


def test_ui_slider_range_and_step():
    cfg = one(N("ui_slider", group="group", label="Dim", min="0", max="255", step="5"), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "Dim", "min": 0.0, "max": 255.0, "step": 5.0}


def test_ui_button_payload_and_color():
    cfg = one(N("ui_button", group="group", label="Press", payload="toggle", bgcolor="#ff0000"), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "Press", "payload": "toggle", "color": "#ff0000"}


def test_ui_text_format_uses_jinja_names():
    cfg = one(N("ui_text", group="group", label="State", format="{{msg.payload}}"), *DASHBOARD)["config"]
    assert cfg == {"group": "Living room", "label": "State", "format": "{{ payload }}"}


@pytest.mark.parametrize("display, duration", [("7", 7.0), (None, 3.0)])
def test_ui_toast_display_time(display, duration):
    extra = {} if display is None else {"displayTime": display}
    assert one(N("ui_toast", **extra))["config"] == {"duration": duration}


# ------------------------------------------------------------------ handlers: files


@pytest.mark.parametrize(
    "fields, mode, newline",
    [
        ({"overwriteFile": "false"}, "append", True),
        ({"overwriteFile": "true"}, "overwrite", True),
        ({"overwriteFile": "delete"}, "delete", True),
        ({"overwriteFile": "false", "appendNewline": False}, "append", False),
    ],
)
def test_file_out_mode(fields, mode, newline):
    cfg = one(N("file", filename="/data/log.csv", **fields))["config"]
    assert cfg == {"path": "/data/log.csv", "mode": mode, "newline": newline}


@pytest.mark.parametrize("fmt, mode", [("utf8", "text"), ("lines", "lines"), ("", "bytes"), ("stream", "bytes")])
def test_file_in_format_becomes_mode(fmt, mode):
    assert one(N("file in", filename="/data/in.txt", format=fmt))["config"] == {"path": "/data/in.txt", "mode": mode}


# ------------------------------------------------------------------ handlers: every type, and unknown types


@pytest.mark.parametrize("type_", sorted(HANDLERS))
def test_every_handler_converts_a_bare_node_without_placeholder(type_):
    r = convert_nodes(N(type_))
    assert not any("no Wirefly equivalent" in w for w in warnings(r))
    nodes = tab_of(r, "Test")["nodes"]
    for n in nodes:
        valid(n)
    [n] = [x for x in nodes if x["type"] not in SERVER_TYPES]  # a bare MQTT node also gets its (default) broker


def test_unknown_type_becomes_a_placeholder_with_its_outputs_and_a_warning():
    r = convert_nodes(N("serial in", serial="port1", wires=[[], [], []]))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["type"] == "function" and n["config"]["outputs"] == 3
    code = n["config"]["code"]
    assert '"serial": "port1"' in code  # the original settings are kept as a comment
    assert "to rewrite: serial in" in code and 'node.status("yellow"' in code
    assert call(n, {"payload": 1}) is None  # drops every message
    assert any("no Wirefly equivalent for “serial in”" in w for w in warnings(r))
    valid(n)


# ------------------------------------------------------------------ generated Python, run for real


CHANGE_RULES = [
    {"t": "set", "p": "payload", "pt": "msg", "to": "ON", "tot": "str"},  # set str payload
    {"t": "set", "p": "topic", "pt": "msg", "to": "home/ac/set", "tot": "str"},  # set msg.topic
    {"t": "change", "p": "data.text", "pt": "msg", "from": "\\d+", "fromt": "re", "to": "N", "tot": "str"},  # regex
    {"t": "move", "p": "data.secret", "pt": "msg", "to": "token", "tot": "msg"},  # move
    {"t": "delete", "p": "data.old", "pt": "msg"},  # delete a prop
]


async def test_switch_with_checkall_false_sends_to_the_first_match_only():
    rules = [{"t": "gt", "v": "20", "vt": "num"}, {"t": "btwn", "v": "0", "vt": "num", "v2": "20", "v2t": "num"}, {"t": "else"}]
    conv = one(switch(rules, checkall="false", wires=[[], [], []]))
    rt = await deployed(conv, 3, feed=(25, 10, -5, 20))
    await fire(rt, ["in0", "in1", "in2", "in3"])
    assert payloads(rt, "dbg0") == [25]
    assert payloads(rt, "dbg1") == [10, 20]  # 20 is in 0..20, not above 20
    assert payloads(rt, "dbg2") == [-5]  # the otherwise output
    await rt.stop()


async def test_switch_with_checkall_true_sends_to_every_matching_output():
    rules = [{"t": "gt", "v": "20", "vt": "num"}, {"t": "btwn", "v": "0", "vt": "num", "v2": "30", "v2t": "num"}, {"t": "else"}]
    conv = one(switch(rules, checkall="true", wires=[[], [], []]))
    rt = await deployed(conv, 3, feed=(25, 10, 50, -5))
    await fire(rt, ["in0", "in1", "in2", "in3"])
    assert payloads(rt, "dbg0") == [25, 50]  # both 25 rules match 25; otherwise is for nothing matched
    assert payloads(rt, "dbg1") == [10, 25]
    assert payloads(rt, "dbg2") == [-5]
    await rt.stop()


async def test_multi_rule_change_runs_each_rule_in_order():
    conv = one(N("change", rules=CHANGE_RULES))
    rt = await deployed(conv, 1)
    msg = {"payload": "x", "topic": "in", "data": {"text": "room 42", "secret": "s3", "old": 1}}
    assert rt.inject(conv["id"], msg)
    await asyncio.sleep(0.05)
    [out] = received(rt, "dbg0")
    assert out["payload"] == "ON"  # set str payload
    assert out["topic"] == "home/ac/set"  # set msg.topic
    assert out["data"] == {"text": "room N"}  # regex change; the moved and deleted keys are gone
    assert out["token"] == "s3"  # move
    await rt.stop()


# ------------------------------------------------------------------ subflows


def fixture_subflow() -> dict[str, Any]:
    [sf] = [i for i in fixture() if i["type"] == "subflow"]
    return sf


def test_subflow_ports_become_subflow_in_and_numbered_subflow_out():
    sub = convert(fixture())["subflows"][0]
    nodes = {n["id"]: n for n in sub["nodes"]}
    assert nodes["aa11bb22cc33dd44-in"]["type"] == "subflow-in"
    assert (nodes["aa11bb22cc33dd44-out1"]["type"], nodes["aa11bb22cc33dd44-out1"]["config"]) == ("subflow-out", {"port": 1})
    assert (nodes["aa11bb22cc33dd44-out2"]["type"], nodes["aa11bb22cc33dd44-out2"]["config"]) == ("subflow-out", {"port": 2})


def test_subflow_wires_through_ports_including_the_pass_through():
    sub = convert(fixture())["subflows"][0]
    edges = {(e["source"], e["output"], e["target"]) for e in sub["edges"]}
    assert edges == {
        ("aa11bb22cc33dd44-in", 0, "5f5f5f5f5f5f5f5f"),  # the input feeds the inner function
        ("5f5f5f5f5f5f5f5f", 0, "aa11bb22cc33dd44-out1"),  # its result leaves by port 1
        ("aa11bb22cc33dd44-in", 0, "aa11bb22cc33dd44-out2"),  # the input wired straight to port 2
    }


def test_subflow_parameters_have_types_and_defaults():
    sub = convert(fixture())["subflows"][0]
    assert sub["params"] == [
        {"name": "window", "label": "window", "type": "num", "default": 5.0},
        {"name": "unit", "label": "unit", "type": "str", "default": "°C"},
        {"name": "secret", "label": "secret", "type": "str", "default": ""},
    ]
    assert sub["label"] == "Smooth" and sub["description"].startswith("# Smooth")


def test_subflow_credential_parameter_becomes_text_with_a_warning():
    r = convert(fixture())
    assert any("parameter 'secret' of type 'cred' imported as text" in w for w in warnings(r))


def test_subflow_status_port_is_reported():
    r = convert(fixture())
    assert any("the subflow status port is not supported" in w for w in warnings(r))


def test_subflow_instance_env_overrides_the_default_as_a_number():
    lights_climate = tab_of(convert(fixture()), "Climate")
    [instance] = [n for n in lights_climate["nodes"] if n["type"].startswith("subflow:")]
    assert instance["type"] == "subflow:aa11bb22cc33dd44"
    assert instance["config"] == {"window": 10.0}


def test_subflow_output_ports_are_fed_from_their_inner_outputs():
    inner_switch = {"id": "sw", "type": "switch", "z": "s1", "property": "payload", "propertyType": "msg", "rules": [{"t": "gt", "v": "1", "vt": "num"}, {"t": "else"}], "wires": [[], []], "x": 0, "y": 0}
    split = {
        "id": "s1",
        "type": "subflow",
        "name": "Split",
        "in": [{"x": 40, "y": 40, "wires": [{"id": "sw"}]}],
        "out": [{"x": 400, "y": 40, "wires": [{"id": "sw", "port": 0}]}, {"x": 400, "y": 120, "wires": [{"id": "sw", "port": 1}]}],
        "env": [],
    }
    [sub] = convert([split, inner_switch])["subflows"]
    assert {n["id"]: n["type"] for n in sub["nodes"]} == {"s1-in": "subflow-in", "s1-out1": "subflow-out", "s1-out2": "subflow-out", "sw": "switch"}
    assert {(e["source"], e["output"], e["target"]) for e in sub["edges"]} == {("s1-in", 0, "sw"), ("sw", 0, "s1-out1"), ("sw", 1, "s1-out2")}


def test_subflow_parameter_types_and_renamed_names():
    env = [
        {"name": "gain", "type": "num", "value": "2.5"},
        {"name": "on", "type": "bool", "value": "true"},
        {"name": "my-param", "type": "str", "value": "x"},
        {"name": "1st", "type": "str", "value": "y"},
        {"name": "name", "type": "str", "value": "z"},
        {"name": "bad", "type": "num", "value": "nope"},
    ]
    [sub] = convert([{"id": "s1", "type": "subflow", "name": "G", "in": [], "out": [], "env": env}])["subflows"]
    assert [(p["name"], p["type"], p["default"]) for p in sub["params"]] == [
        ("gain", "num", 2.5),
        ("on", "bool", True),
        ("my_param", "str", "x"),
        ("p_1st", "str", "y"),
        ("p_name", "str", "z"),
        ("bad", "num", 0),
    ]


def test_subflow_instance_values_follow_the_definition_types():
    split = {"id": "s1", "type": "subflow", "name": "G", "in": [], "out": [], "env": [{"name": "gain", "type": "num", "value": "1"}, {"name": "on", "type": "bool", "value": "false"}, {"name": "name", "type": "str", "value": ""}]}
    instance = N("subflow:s1", "u1", env=[{"name": "gain", "value": "3"}, {"name": "on", "value": "true"}, {"name": "name", "value": "q"}])
    r = convert([TAB, split, instance])
    [node] = tab_of(r, "Test")["nodes"]
    assert node["config"] == {"gain": 3.0, "on": True, "p_name": "q"}


# ------------------------------------------------------------------ robustness


@pytest.mark.parametrize("data", ["x", {}, [], [1, 2], [{"no": "type"}], None, 42], ids=repr)
def test_non_exports_are_refused_with_a_value_error(data):
    with pytest.raises(ValueError, match="not a Node-RED export"):
        convert(data)


def test_selection_without_its_tab_imports_as_an_imported_tab():
    r = convert([{"id": "a", "type": "inject", "z": "gone", "x": 0, "y": 0, "payloadType": "str", "payload": "x", "wires": [["b"]]}, {"id": "b", "type": "debug", "z": "gone", "x": 0, "y": 0, "wires": []}])
    [tab] = r["tabs"]
    assert tab["label"] == "Imported"
    assert [n["id"] for n in tab["nodes"]] == ["a", "b"]
    assert tab["edges"] == [{"source": "a", "output": 0, "target": "b"}]


def test_nodes_without_any_flow_are_gathered_in_an_imported_tab():
    r = convert([{"id": "a", "type": "debug", "wires": []}])
    assert [(t["label"], [n["id"] for n in t["nodes"]]) for t in r["tabs"]] == [("Imported", ["a"])]


def test_long_names_and_labels_are_truncated_to_the_api_limits():
    r = convert([{"id": "t9", "type": "tab", "label": "L" * 300}, N("debug", name="n" * 300, z="t9")])
    assert len(r["tabs"][0]["label"]) == 200
    assert len(r["tabs"][0]["nodes"][0]["config"]["name"]) == 200
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


GARBAGE = [
    N("inject", payloadType="str", payload="x", repeat="abc"),
    N("range", minin="x", maxin="y"),
    switch([{"t": "gt", "v": "abc", "vt": "num"}, {"t": "else"}]),
    switch([{"t": "gt", "v": "abc", "vt": "num"}, {"t": "weird"}, None]),
    switch([None]),
    N("change", rules="nope"),
    N("change", rules=[{"t": "set", "p": "a", "pt": "bogus", "to": {"x": 1}, "tot": "json"}]),
    N("mqtt in", broker="nope", qos="x"),
    N("mqtt out", broker=None, qos="x"),
    N("trigger", op1type="num", op1="abc", duration="abc", units="?"),
    N("delay", pauseType="rate", rate="abc"),
    N("delay", timeout="abc"),
    N("http response", statusCode="abc"),
    N("function", func="pass", outputs="abc"),
    N("inject", props="x"),
    N("ui_gauge", min="abc", max="x"),
    N("ui_toast", displayTime="never"),
    N("json", property=None, action=7),
    N("file", filename=None, overwriteFile=None),
    N("template", template=None, output=["a"]),
    N("rbe", func="deadband", gap="%%"),
    N("debug", x="abc", y=None),
]


@pytest.mark.parametrize("node", GARBAGE, ids=[f"{i}-{n['type']}" for i, n in enumerate(GARBAGE)])
def test_garbage_settings_convert_without_raising(node):
    nodes = tab_of(convert_nodes(node), "Test")["nodes"]
    assert len([n for n in nodes if n["type"] not in SERVER_TYPES]) == 1
    for n in nodes:
        valid(n)


REPORTED = [
    pytest.param(N("inject", payloadType="str", payload="x", repeat="abc"), id="inject-repeat"),
    pytest.param(
        N("range", minin="x"),
        id="range-minin",
    ),
    pytest.param(
        switch([{"t": "gt", "v": "abc", "vt": "num"}, {"t": "else"}]),
        id="switch-num-abc",
    ),
    pytest.param(switch([{"t": "gt", "v": "abc", "vt": "num"}, {"t": "eq", "v": "x", "vt": "str"}, {"t": "else"}]), id="switch-several-num-abc"),
    pytest.param(
        N("mqtt in", broker="nope", topic="a"),
        id="mqtt-in-unknown-broker",
    ),
]


@pytest.mark.parametrize("node", REPORTED)
def test_garbage_settings_are_reported(node):
    assert warnings(convert_nodes(node)), "a warning is expected for a setting that could not be understood"


# ------------------------------------------------------------------ regressions (bugs found and fixed)


@pytest.mark.parametrize("repeat", ["0", "-5"])
def test_inject_zero_or_negative_repeat_means_no_repeat(repeat):
    cfg = one(N("inject", payloadType="str", payload="x", repeat=repeat))["config"]
    assert cfg.get("repeat", "none") == "none"


def test_mqtt_out_retain_given_as_a_boolean():
    assert one(N("mqtt out", broker="b0", topic="t", qos=0, retain=True), MQTT_BROKER)["config"]["retain"] is True




@pytest.mark.parametrize(
    "node",
    [
        pytest.param(N("function", func="return msg", outputs=12), id="function-12"),
        pytest.param(
            switch([{"t": "eq", "v": str(i), "vt": "str"} for i in range(11)] + [{"t": "else"}], checkall="true"),
            id="switch-12",
        ),
    ],
)
def test_converted_outputs_are_within_the_wirefly_limit(node):
    assert one(node)["config"]["outputs"] <= 10


def test_rule_value_with_a_newline_still_compiles():
    r = convert_nodes(switch([{"t": "cont", "v": "a\nb", "vt": "str"}, {"t": "eq", "v": "x", "vt": "str"}, {"t": "else"}], checkall="true", wires=[[], [], []]))
    valid(tab_of(r, "Test")["nodes"][0])


def test_infinite_number_in_a_rule_runs():
    conv = one(switch([{"t": "gt", "v": "Infinity", "vt": "num"}, {"t": "eq", "v": "x", "vt": "str"}, {"t": "else"}], checkall="true", wires=[[], [], []]))
    call(conv, {"payload": 5})


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(
            "from",
            id="keyword",
        ),
        pytest.param(
            "température",
            id="non-ascii",
        ),
        pytest.param("my-param", id="dash-renamed"),
    ],
)
def test_subflow_parameter_names_are_accepted_by_the_api(name):
    r = convert([{"id": "s1", "type": "subflow", "name": "S", "in": [], "out": [], "env": [{"name": name, "type": "str", "value": "x"}]}])
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


def test_subflow_parameter_with_null_value_is_accepted_by_the_api():
    r = convert([{"id": "s1", "type": "subflow", "name": "S", "in": [], "out": [], "env": [{"name": "k", "type": "str", "value": None}]}])
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})


# ------------------------------------------------------------------ the HTTP endpoint


def test_api_import_converts_the_fixture_and_deploys_nothing(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as c:
        r = c.post("/api/import/node-red", json={"flows": fixture(), "taken": []})
        assert r.status_code == 200
        body = r.json()
        assert [t["label"] for t in body["tabs"]] == ["Climate", "Lights", "Old stuff"]
        assert body["stats"]["subflows"] == 1
        assert app.state.runtime.defs == {}  # the editor adds the result; nothing is deployed


def test_api_import_renames_the_ids_the_editor_already_uses(tmp_path):
    with TestClient(create_app(tmp_path)) as c:
        body = c.post("/api/import/node-red", json={"flows": fixture(), "taken": ["1111111111111111"]}).json()
    ids = [n["id"] for t in body["tabs"] for n in t["nodes"]]
    assert "1111111111111111" not in ids and "1111111111111111-2" in ids


@pytest.mark.parametrize(
    "body",
    [
        {"flows": "nope"},
        {"flows": []},
        {"flows": fixture(), "taken": "1111111111111111"},
    ],
    ids=["text", "empty", "taken-not-a-list"],
)
def test_api_import_refuses_invalid_input_with_422(tmp_path, body):
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/import/node-red", json=body).status_code == 422


@pytest.mark.parametrize("text", ["\x00", "a\rb", "x y", "\x1b[31m", "fin\x85"])
def test_control_characters_never_break_generated_code(text) -> None:
    """Regression (nightly fuzzing): a NUL in a JS function's code made the generated Python uncompilable."""
    export = [
        {"id": "t1", "type": "tab", "label": "T"},
        {"id": "f", "type": "function", "z": "t1", "func": text, "initialize": text, "wires": [[]]},
        {"id": "p", "type": f"odd{text}", "z": "t1", "wires": [[]]},
        {"id": "s", "type": "switch", "z": "t1", "rules": [{"t": f"x{text}"}, {"t": "eq", "v": text, "vt": "str"}, {"t": "else"}], "wires": [[], [], []]},
        {"id": "c", "type": "change", "z": "t1", "rules": [{"t": "set", "p": f"a{text}", "pt": "flow", "to": text, "tot": "str"}, {"t": "delete", "p": "b"}], "wires": [[]]},
    ]
    r = convert(export)
    codes = [n["config"]["code"] for n in r["tabs"][0]["nodes"] if n["type"] == "function"]
    assert len(codes) == 4
    for code in codes:
        compile(code, "converted", "exec")


def test_parameter_names_stay_unique_once_sanitized() -> None:
    """Regression (fuzzing): "a b" and "a_b" (or two empty names) both became "a_b": the import was refused."""
    export = [
        {"id": "t1", "type": "tab", "label": "T"},
        {"id": "sf", "type": "subflow", "name": "S", "in": [], "out": [],
         "env": [{"name": "a b", "type": "str", "value": "1"}, {"name": "a_b", "type": "str", "value": "2"}, {}, {}]},
        {"id": "i", "type": "subflow:sf", "z": "t1", "env": [{"name": "a_b", "value": "x", "type": "str"}, {"name": "zz", "value": "?"}], "wires": []},
    ]  # fmt: skip
    r = convert(export)
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})
    names = [p["name"] for p in r["subflows"][0]["params"]]
    assert names == ["a_b", "a_b_2", "param", "param_2"]
    assert r["tabs"][0]["nodes"][0]["config"] == {"a_b_2": "x"}  # instance values follow the renaming


def test_several_subflow_inputs_merge_into_one_port() -> None:
    """Regression (fuzzing): two inputs created two port nodes with the same id: the import was refused."""
    export = [
        {"id": "sf", "type": "subflow", "name": "S", "out": [],
         "in": [{"wires": [{"id": "a"}]}, {"wires": [{"id": "b"}]}]},
        {"id": "a", "type": "debug", "z": "sf", "wires": []},
        {"id": "b", "type": "debug", "z": "sf", "wires": []},
    ]  # fmt: skip
    r = convert(export)
    ApiFlows.model_validate({"tabs": r["tabs"], "subflows": r["subflows"]})
    sf = r["subflows"][0]
    assert [n["type"] for n in sf["nodes"]].count("subflow-in") == 1
    assert {e["target"] for e in sf["edges"]} == {"a", "b"}


# ------------------------------------------------------------------ exec / watch


def test_exec_in_exec_mode_runs_through_the_shell():
    r = convert_nodes(N("exec", command="ls", append="-l", addpay="payload", useSpawn="false", timer="5", wires=[[], [], []]))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["type"] == "exec"
    assert n["config"] == {"command": "ls -l", "append_payload": True, "shell": True, "mode": "wait", "timeout": 5.0}
    assert any("after the extra arguments" in w for w in warnings(r))
    valid(n)


def test_exec_in_spawn_mode_streams_without_shell():
    r = convert_nodes(N("exec", command="tail -f x.log", addpay=False, useSpawn="true", oldrc=True, wires=[[], [], []]))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"] == {"command": "tail -f x.log", "append_payload": False, "shell": False, "mode": "stream", "timeout": 0.0}
    assert not any(i["level"] == "info" and "exit code" in i["message"] for i in r["report"])  # oldrc: same format
    valid(n)


@pytest.mark.parametrize("addpay", [True, "true", "payload"])
def test_exec_addpay_forms(addpay):
    [n] = tab_of(convert_nodes(N("exec", command="echo", addpay=addpay, wires=[[], [], []])), "Test")["nodes"]
    assert n["config"]["append_payload"] is True


@pytest.mark.parametrize("command", ["", "   ", "echo 'unbalanced", None])
def test_exec_unreadable_command_becomes_echo(command):
    r = convert_nodes(N("exec", command=command, wires=[[], [], []]))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"]["command"] == "echo"
    assert any("could not be read" in w for w in warnings(r))
    valid(n)


@pytest.mark.parametrize("timer", ["abc", -3, "1e9", float("nan"), None])
def test_exec_odd_timers_are_clamped(timer):
    [n] = tab_of(convert_nodes(N("exec", command="ls", timer=timer, wires=[[], [], []])), "Test")["nodes"]
    assert 0 <= n["config"]["timeout"] <= 86400
    valid(n)


def test_watch_keeps_the_first_path():
    r = convert_nodes(N("watch", files="/tmp/in, /tmp/other", recursive=True))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["type"] == "watch" and n["config"] == {"path": "/tmp/in", "recursive": True}
    assert any("only '/tmp/in' is kept" in w for w in warnings(r))
    valid(n)


@pytest.mark.parametrize("files", ["", " , ", None, "\0"])
def test_watch_without_path_watches_the_project(files):
    r = convert_nodes(N("watch", files=files))
    [n] = tab_of(r, "Test")["nodes"]
    assert n["config"]["path"] == "."
    valid(n)


# ---- review regressions


def of_type(result: dict[str, Any], type_: str) -> list[dict[str, Any]]:
    return [n for t in result["tabs"] + result["subflows"] for n in t["nodes"] if n["type"] == type_]


def jinja_compiles(text: str) -> bool:
    import jinja2

    try:
        jinja2.Environment(autoescape=False, undefined=jinja2.ChainableUndefined).from_string(text)
    except jinja2.TemplateSyntaxError:
        return False
    return True


def render(text: str, msg: dict[str, Any]) -> str:
    import jinja2

    return jinja2.Environment(autoescape=False, undefined=jinja2.ChainableUndefined).from_string(text).render(msg)


def prologue() -> dict[str, Any]:
    """The helper functions of generated Python code (_get, _set, _delete…), as a namespace."""
    import operator

    from wirefly.importers.nodered import _FN_PROLOGUE

    ns: dict[str, Any] = {"operator": operator}
    exec(_FN_PROLOGUE, ns)  # noqa: S102 - the code under test
    return ns


# 1. array indexes in paths


@pytest.mark.parametrize("path", ["payload[0]", "payload.0"])
def test_change_on_a_list_item_runs_as_python_and_keeps_the_list(path):
    conv = one(N("change", rules=[{"t": "set", "p": path, "pt": "msg", "to": "9", "tot": "num"}]))
    assert conv["type"] == "function"  # Wirefly's own Change node cannot address list items
    assert call(conv, {"payload": [1, 2, 3]}) == {"payload": [9, 2, 3]}


def test_change_on_a_list_item_of_a_nested_path():
    conv = one(N("change", rules=[{"t": "set", "p": "payload.list[2].x", "pt": "msg", "to": "5", "tot": "num"}]))
    msg = call(conv, {"payload": {"list": [{"x": 1}, {"x": 2}, {"x": 3}]}})
    assert msg["payload"] == {"list": [{"x": 1}, {"x": 2}, {"x": 5}]}


def test_switch_on_a_list_item_runs_as_python():
    conv = one(N("switch", property="payload[0]", propertyType="msg", rules=[{"t": "gt", "v": "5", "vt": "num"}, {"t": "else"}], checkall="true", wires=[[], []]))
    assert conv["type"] == "function"
    assert call(conv, {"payload": [9]})[0] is not None
    assert call(conv, {"payload": [1]})[1] == {"payload": [1]}


def test_helpers_read_list_items_and_miss_as_none():
    ns = prologue()
    data = {"a": [10, 20, 30]}
    assert ns["_get"](data, "a.1") == 20
    assert ns["_get"](data, "a.3") is None
    assert ns["_get"](data, "a.-1") is None
    assert ns["_get"](data, "a.x") is None


def test_helpers_set_list_items_replace_append_or_refuse_and_never_make_a_dict():
    ns = prologue()
    data = {"a": [1, 2]}
    ns["_set"](data, "a.0", 9)
    assert data == {"a": [9, 2]}
    ns["_set"](data, "a.2", 7)  # index == length: appended
    assert data == {"a": [9, 2, 7]}
    with pytest.raises(IndexError):
        ns["_set"](data, "a.5", 1)
    with pytest.raises(IndexError):
        ns["_set"](data, "a.-1", 1)
    with pytest.raises(TypeError):  # a text key on a list
        ns["_set"](data, "a.x", 1)
    assert data == {"a": [9, 2, 7]}


def test_helpers_set_through_a_list_keep_the_list():
    ns = prologue()
    data = {"a": [{"x": 1}]}
    ns["_set"](data, "a.0.x", 2)
    assert data == {"a": [{"x": 2}]}
    ns["_set"](data, "a.1.y", 3)
    assert data == {"a": [{"x": 2}, {"y": 3}]}


def test_helpers_delete_a_list_item_and_ignore_a_missing_one():
    ns = prologue()
    data = {"a": [1, 2, 3]}
    ns["_delete"](data, "a.1")
    assert data == {"a": [1, 3]}
    ns["_delete"](data, "a.9")
    assert data == {"a": [1, 3]}


def test_numeric_keys_of_an_object_stay_keys():
    ns = prologue()
    data: dict[str, Any] = {}
    ns["_set"](data, "a.0", 1)
    assert data == {"a": {"0": 1}}
    assert ns["_get"](data, "a.0") == 1


# 2. gauge and slider bounds: 0 is a real value


@pytest.mark.parametrize(
    "lo, hi, expected",
    [(-20, 0, (-20.0, 0.0)), (0, 0, (0.0, 0.0)), ("0", "5", (0.0, 5.0)), ("", "", (0.0, 100.0)), ("abc", "x", (0.0, 100.0))],
)
def test_ui_gauge_bounds_keep_zero_and_negative_values(lo, hi, expected):
    cfg = one(N("ui_gauge", group="g1", title="T", label="", min=lo, max=hi), *DASHBOARD)["config"]
    assert (cfg["min"], cfg["max"]) == expected


@pytest.mark.parametrize(
    "lo, hi, expected",
    [(0, 0, (0.0, 0.0)), ("-5", "0", (-5.0, 0.0)), ("", "", (0.0, 100.0))],
)
def test_ui_slider_bounds_keep_zero_and_negative_values(lo, hi, expected):
    cfg = one(N("ui_slider", group="g1", label="x", min=lo, max=hi, step=""), *DASHBOARD)["config"]
    assert (cfg["min"], cfg["max"]) == expected
    assert cfg["step"] == 1.0


# 3. ui_text: dotted paths


def test_ui_text_dotted_path_renders_the_nested_value():
    text = one(N("ui_text", group="g1", label="S", format="{{msg.payload.temp}} C"), *DASHBOARD)["config"]["format"]
    assert render(text, {"payload": {"temp": 21}}) == "21 C"


# 4. ui_text: triple braces and mustache sections


def test_ui_text_triple_braces_compile_and_render_unescaped():
    text = one(N("ui_text", group="g1", label="S", format="{{{msg.payload}}} x"), *DASHBOARD)["config"]["format"]
    assert jinja_compiles(text)
    assert render(text, {"payload": "<b>"}) == "<b> x"


@pytest.mark.parametrize("fmt", ["{{#msg.payload}}yes{{/msg.payload}}", "{{^msg.payload}}no{{/msg.payload}}", "{{> partial}}"])
def test_ui_text_sections_and_partials_are_removed_with_a_warning(fmt):
    r = convert_nodes(*DASHBOARD, N("ui_text", group="g1", label="S", format=fmt))
    [node] = of_type(r, "ui-text")
    assert jinja_compiles(node["config"]["format"])
    assert any("section" in w for w in warnings(r))


def test_template_mustache_section_compiles():
    r = convert_nodes(N("template", template="{{#payload}}x{{/payload}}", syntax="mustache", output="str"))
    [node] = of_type(r, "template")
    assert jinja_compiles(node["config"]["template"])


# 5. ui_button payload types, and the topic it cannot keep


@pytest.mark.parametrize(
    "ptype, payload, expected",
    [("num", "5", 5), ("bool", "true", True), ("json", '{"cmd": "on"}', {"cmd": "on"}), ("str", "42", "42"), ("str", "timestamp", "timestamp")],
)
def test_ui_button_payload_types_like_inject(ptype, payload, expected):
    from wirefly.nodes.common import parse_value

    cfg = one(N("ui_button", group="g1", label="Go", payload=payload, payloadType=ptype, topic=""), *DASHBOARD)["config"]
    assert parse_value(cfg["payload"]) == expected


def test_ui_button_date_payload_sends_the_timestamp():
    from wirefly.nodes.common import parse_value

    cfg = one(N("ui_button", group="g1", label="Now", payload="", payloadType="date", topic=""), *DASHBOARD)["config"]
    assert isinstance(parse_value(cfg["payload"]), int)


def test_ui_button_topic_is_reported_as_not_kept():
    r = convert_nodes(*DASHBOARD, N("ui_button", group="g1", label="Go", payload="x", payloadType="str", topic="cmd/1"))
    assert any("topic" in w for w in warnings(r))


# 6. http in: route parameters


def test_http_in_route_parameters_are_reported():
    r = convert_nodes(N("http in", method="get", url="/user/:id"))
    assert any("route parameter" in w for w in warnings(r))


def test_http_in_plain_url_has_no_route_warning():
    r = convert_nodes(N("http in", method="get", url="/user/list"))
    assert not any("route parameter" in w for w in warnings(r))


# 7. file nodes: filename from msg, empty filename


def test_file_in_filename_from_msg_is_not_the_literal_name():
    r = convert_nodes(N("file in", filename="filename", filenameType="msg", format="utf8"))
    [node] = of_type(r, "file-in")
    assert node["config"]["path"] != "filename"
    assert not warnings(r)  # FileIn reads msg.filename itself


def test_file_out_filename_from_msg_is_reported_and_not_the_literal_name():
    r = convert_nodes(N("file", filename="filename", filenameType="msg", appendNewline=True, overwriteFile="false"))
    [node] = of_type(r, "file-out")
    assert node["config"]["path"] != "filename"
    assert any("msg" in w for w in warnings(r))


def test_file_in_filename_from_another_property_is_reported():
    r = convert_nodes(N("file in", filename="msg.path", filenameType="msg", format="utf8"))
    assert any("msg.path" in w for w in warnings(r))


@pytest.mark.parametrize("node_type", ["file", "file in"])
def test_empty_file_name_is_reported(node_type):
    r = convert_nodes(N(node_type, filename="", filenameType="str", appendNewline=True, overwriteFile="false", format="utf8"))
    [node] = of_type(r, "file-out" if node_type == "file" else "file-in")
    assert node["config"]["path"]
    assert any("no file name" in w for w in warnings(r))


# 8. change with a regex: JavaScript replacement patterns


def test_change_regex_replacement_group_becomes_a_python_group():
    conv = one(N("change", rules=[{"t": "change", "p": "payload", "pt": "msg", "from": "(\\d+)", "fromt": "re", "to": "[$1]", "tot": "str"}]))
    assert call(conv, {"payload": "a12"})["payload"] == "a[12]"


def test_change_regex_replacement_whole_match_and_dollar_sign():
    conv = one(N("change", rules=[{"t": "change", "p": "payload", "pt": "msg", "from": "(\\d+)", "fromt": "re", "to": "<$&>$$", "tot": "str"}]))
    assert call(conv, {"payload": "a12"})["payload"] == "a<12>$"


def test_change_regex_replacement_backslash_is_literal():
    conv = one(N("change", rules=[{"t": "change", "p": "payload", "pt": "msg", "from": "(\\d+)", "fromt": "re", "to": "\\$1", "tot": "str"}]))
    assert call(conv, {"payload": "a12"})["payload"] == "a\\12"


def test_change_regex_replacement_of_a_missing_group_stays_literal():
    conv = one(N("change", rules=[{"t": "change", "p": "payload", "pt": "msg", "from": "(\\d+)", "fromt": "re", "to": "[$2]", "tot": "str"}]))
    assert call(conv, {"payload": "a12"})["payload"] == "a[$2]"


# 9. link and junction fan-out: each node expanded once


def test_link_loop_converts_quickly_and_wires_every_target_once():
    import time

    nodes = [
        TAB,
        {"id": "src", "type": "inject", "z": "t1", "wires": [["ina"]]},
        {"id": "ina", "type": "link in", "z": "t1", "wires": [["outa", "outb"]]},
        {"id": "outa", "type": "link out", "z": "t1", "mode": "link", "links": ["ina", "inb"]},
        {"id": "outb", "type": "link out", "z": "t1", "mode": "link", "links": ["ina"]},
        {"id": "inb", "type": "link in", "z": "t1", "wires": [["dbg"]]},
        {"id": "dbg", "type": "debug", "z": "t1"},
    ]
    started = time.perf_counter()
    r = convert(nodes)
    assert time.perf_counter() - started < 2
    tab = tab_of(r, "Test")
    assert targets(tab, "src") == ["ina"]
    assert targets(tab, "ina") == ["outa", "outa-2", "outb"]  # outa reaches two link ins: two Link out nodes
    assert targets(tab, "inb") == ["dbg"]


def test_junction_diamond_of_40_layers_converts_quickly():
    import time

    layers = 40
    nodes: list[dict[str, Any]] = [TAB]
    for k in range(layers):
        for side in "ab":
            nxt = [f"j{k + 1}{s}" for s in "ab"] if k + 1 < layers else ["dbg"]
            nodes.append({"id": f"j{k}{side}", "type": "junction", "z": "t1", "wires": [nxt]})
    nodes += [{"id": "dbg", "type": "debug", "z": "t1"}, {"id": "src", "type": "inject", "z": "t1", "wires": [["j0a", "j0b"]]}]
    started = time.perf_counter()
    r = convert(nodes)
    assert time.perf_counter() - started < 2
    assert targets(tab_of(r, "Test"), "src") == ["dbg"]


# 10. long junction chains are not cut


def test_junction_chain_of_3000_still_connects_inject_to_debug():
    nodes: list[dict[str, Any]] = [TAB, {"id": "src", "type": "inject", "z": "t1", "wires": [["j0"]]}, {"id": "dbg", "type": "debug", "z": "t1"}]
    for k in range(3000):
        nodes.append({"id": f"j{k}", "type": "junction", "z": "t1", "wires": [[f"j{k + 1}" if k < 2999 else "dbg"]]})
    r = convert(nodes)
    assert targets(tab_of(r, "Test"), "src") == ["dbg"]


# 11. settings Wirefly cannot keep are reported


def test_inject_once_delay_other_than_the_default_is_reported():
    r = convert_nodes(N("inject", payloadType="str", payload="x", topic="", repeat="", once=True, onceDelay=5))
    assert any("onceDelay" in w for w in warnings(r))


@pytest.mark.parametrize("delay", [0.1, "0.1"])
def test_inject_default_once_delay_is_silent(delay):
    r = convert_nodes(N("inject", payloadType="str", payload="x", topic="", repeat="", once=True, onceDelay=delay))
    assert not any("onceDelay" in w for w in warnings(r))


@pytest.mark.parametrize("repeat", ["0.05", "0.01"])
def test_inject_repeat_below_the_minimum_is_reported(repeat):
    r = convert_nodes(N("inject", payloadType="date", payload="", topic="", repeat=repeat, once=False))
    [node] = of_type(r, "inject")
    assert node["config"]["interval"] == 0.1
    assert any(repeat in w for w in warnings(r))


def test_ui_chart_unknown_type_is_a_line_with_a_warning():
    r = convert_nodes(*DASHBOARD, N("ui_chart", group="g1", label="L", chartType="sundial"))
    assert warnings(r) and one(N("ui_chart", group="g1", label="L", chartType="sundial"), *DASHBOARD)["config"]["kind"] == "line"


@pytest.mark.parametrize("chart_type", ["pie", "horizontalBar", "radar", "polar-area"])
def test_ui_chart_supported_types_are_silent(chart_type):
    assert not warnings(convert_nodes(*DASHBOARD, N("ui_chart", group="g1", label="L", chartType=chart_type)))


def test_ui_chart_remove_older_becomes_a_window():
    cfg = one(N("ui_chart", group="group", label="L", chartType="line", removeOlder=30, removeOlderUnit="60"), *DASHBOARD)["config"]
    assert (cfg["window"], cfg["window_s"]) == ("duration", 1800.0)


@pytest.mark.parametrize(("points", "kept"), [("50", 50), ("1", 2), ("5000", 1000)])
def test_ui_chart_remove_older_points_becomes_points_kept(points, kept):
    cfg = one(N("ui_chart", group="group", label="L", chartType="line", removeOlderPoints=points), *DASHBOARD)["config"]
    assert cfg["points"] == kept


def test_ui_chart_node_red_defaults_are_silent():
    r = convert_nodes(*DASHBOARD, N("ui_chart", group="g1", label="L", chartType="line", removeOlder=1, removeOlderPoints="", removeOlderUnit="3600"))
    assert not warnings(r)


def test_http_request_headers_are_reported():
    r = convert_nodes(N("http request", method="GET", url="https://x", ret="txt", headers={"X-Key": "1"}))
    assert any("headers" in w for w in warnings(r))


def test_http_response_headers_are_reported():
    r = convert_nodes(N("http response", statusCode="", headers={"X-Key": "1"}))
    assert any("headers" in w for w in warnings(r))


def test_mqtt_in_base64_is_reported():
    r = convert_nodes(N("mqtt in", broker="b0", topic="a", qos="0", datatype="base64"), MQTT_BROKER)
    assert any("base64" in w for w in warnings(r))


# 12. inject: the text "timestamp" stays text


async def test_inject_text_timestamp_stays_text():
    r = convert_nodes(N("inject", "in1", payloadType="str", payload="timestamp", topic="", repeat="", once=False))
    [inj] = of_type(r, "inject")
    nodes = [NodeDef(inj["id"], "inject", "f1", inj["config"], wires=[["dbg"]]), NodeDef("dbg", "debug", "f1", {"output": "msg"})]
    rt = Runtime(default_registry())
    deployment = await rt.deploy([FlowDef("f1", "Flow", nodes)])
    assert not deployment.errors
    assert rt.inject(inj["id"])
    await asyncio.sleep(0.05)
    assert [m["payload"] for m in received(rt, "dbg")] == ["timestamp"]
    await rt.stop()


# 13. non-finite JSON values in generated code


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "[NaN, 1]", '{"a": Infinity}'])
def test_json_non_finite_rule_value_compiles_and_runs(value):
    conv = one(N("switch", property="payload", propertyType="msg", rules=[{"t": "eq", "v": value, "vt": "json"}, {"t": "else"}], checkall="true", wires=[[], []]))
    assert call(conv, {"payload": 1})[1] == {"payload": 1}


# 14. values Wirefly rejects are fixed with a warning


@pytest.mark.parametrize("status", ["600", "99", "0", "abc"])
def test_http_response_status_out_of_range_becomes_200_with_a_warning(status):
    r = convert_nodes(N("http response", statusCode=status, headers={}))
    [node] = of_type(r, "http-response")
    assert node["config"]["status"] == 200
    assert warnings(r)


@pytest.mark.parametrize("gap, expected", [("-1", 1.0), ("NaN", 0.5), ("abc", 0.5)])
def test_rbe_invalid_gap_is_fixed_with_a_warning(gap, expected):
    r = convert_nodes(N("rbe", func="deadband", gap=gap, start="", inout="out", property="payload"))
    [node] = of_type(r, "filter")
    assert node["config"]["band"] == expected
    assert warnings(r)


@pytest.mark.parametrize("display", ["0", "-1", "abc", 0])
def test_ui_toast_display_time_out_of_range_uses_the_default_with_a_warning(display):
    r = convert_nodes(*DASHBOARD, N("ui_toast", position="top right", displayTime=display))
    [node] = of_type(r, "ui-notification")
    assert node["config"]["duration"] == 3
    assert warnings(r)


def test_exec_command_longer_than_the_limit_becomes_a_placeholder():
    r = convert_nodes(N("exec", command="echo " + "a" * 10001, addpay=False, append="", useSpawn="false", timer=""))
    assert len(of_type(r, "function")) == 1
    assert warnings(r)


def test_unknown_node_with_more_outputs_than_wirefly_allows_drops_the_extra_wires_with_a_warning():
    wires = [[f"x{i}"] for i in range(12)]
    nodes = [TAB, {"id": "n1", "type": "weird-node", "z": "t1", "wires": wires}]
    nodes += [{"id": f"x{i}", "type": "debug", "z": "t1"} for i in range(12)]
    r = convert(nodes)
    tab = tab_of(r, "Test")
    [node] = [n for n in tab["nodes"] if n["id"] == "n1"]
    assert node["config"]["outputs"] == 10
    assert max(e["output"] for e in tab["edges"] if e["source"] == "n1") == 9
    assert any("dropped" in w for w in warnings(r))


HOSTILE = [
    N("http response", statusCode="600", headers={"x": 1}),
    N("rbe", func="deadband", gap="-2", start="", inout="out", property="payload"),
    N("ui_toast", displayTime="0"),
    N("exec", command="echo " + "a" * 12000, addpay=False, append="", useSpawn="false", timer=""),
    N("ui_gauge", group="g1", title="", label="", min="", max="x"),
    N("ui_slider", group="g1", label="", min=0, max=0, step=0),
    N("inject", payload="timestamp", payloadType="str", topic="", repeat="0.01", once=True, onceDelay=5),
    N("file", filename="filename", filenameType="msg", appendNewline=True, overwriteFile="false"),
    N("file in", filename="", filenameType="flow", format="utf8"),
    N("change", rules=[{"t": "change", "p": "payload[0]", "pt": "msg", "from": "(", "fromt": "re", "to": "$1$&$$$<x>", "tot": "str"}]),
    N("switch", property="payload[0]", propertyType="msg", rules=[{"t": "eq", "v": "NaN", "vt": "json"}, {"t": "else"}], checkall="true", wires=[[], []]),
    N("ui_text", group="g1", label="S", format="{{{msg.payload.x}}} {{#y}}{{/y}} {{> p}}"),
    N("ui_button", group="g1", label="Go", payload="NaN", payloadType="num", topic="t"),
    N("http request", method="GET", url="https://x", ret="obj", headers={"a": "b"}),
    N("json", property="payload", action="", pretty=True),
    N("ui_chart", group="g1", label="L", chartType="pie", removeOlderPoints="5"),
    N("template", template="{{#a}}{{{b}}}{{/a}}", syntax="mustache", output="json"),
    N("trigger", op1="1", op1type="num", op2="x", op2type="json", duration="0", units="s"),
    N("delay", pauseType="rate", rate="0", nbRateUnits="0", rateUnits="second"),
    N("range", minin="1", maxin="1", minout="1", maxout="1", action="scale", round=True),
    N("mqtt out", broker="b0", topic="x", qos="9", retain="x"),
    N("ui_switch", group="g1", label="L", onvalue="NaN", onvalueType="num", offvalue="x", offvalueType="json"),
    N("unknown-thing", "u1", wires=[[f"x{i}"] for i in range(12)]),
]


@pytest.mark.parametrize("node", HOSTILE)
def test_every_converted_node_of_hostile_settings_passes_its_config_schema(node):
    targets_debug = [{"id": f"x{i}", "type": "debug", "z": "t1"} for i in range(12)]
    r = convert_nodes(*DASHBOARD, MQTT_BROKER, node, *targets_debug)
    checked = 0
    for t in r["tabs"] + r["subflows"]:
        for n in t["nodes"]:
            valid(n)
            checked += 1
    assert checked >= 1


# 15. many tabs: members grouped once


def test_many_tabs_convert_in_time_that_grows_with_their_number():
    import time

    def took(tabs: int) -> float:
        nodes: list[dict[str, Any]] = []
        for t in range(tabs):
            nodes.append({"id": f"t{t}", "type": "tab", "label": f"T{t}"})
            nodes += [{"id": f"t{t}n{i}", "type": "debug", "z": f"t{t}", "x": i, "y": t} for i in range(10)]
        started = time.process_time()
        assert len(convert(nodes)["tabs"]) == tabs
        return time.process_time() - started

    # 8 times the tabs: about 8 times as long, 64 times if tab members were grouped again for each node. A bound in
    # seconds failed on a slow GitHub runner
    assert min(took(4000) for _ in range(2)) < 30 * min(took(500) for _ in range(3))


@pytest.mark.parametrize("node_type, fields", [("mqtt in", {"topic": "a", "datatype": "utf8"}), ("mqtt out", {"topic": "a", "retain": ""})])
def test_mqtt_qos_outside_0_to_2_is_clamped_with_a_warning(node_type, fields):
    r = convert_nodes(N(node_type, broker="b0", qos="9", **fields), MQTT_BROKER)
    [node] = of_type(r, "mqtt-in" if node_type == "mqtt in" else "mqtt-out")
    assert node["config"]["qos"] == 2
    assert warnings(r)


def test_switch_with_an_invalid_regex_never_matches_and_is_reported():
    conv = one(N("switch", property="payload", propertyType="msg", rules=[{"t": "regex", "v": "(", "vt": "str"}, {"t": "else"}], checkall="true", wires=[[], []]))
    assert conv["type"] == "function"
    assert call(conv, {"payload": "("})[0] is None
    assert call(conv, {"payload": "("})[1] == {"payload": "("}
    r = convert_nodes(N("switch", property="payload", propertyType="msg", rules=[{"t": "regex", "v": "(", "vt": "str"}], checkall="true", wires=[[]]))
    assert any("invalid regular expression" in w for w in warnings(r))


# ------------------------------------------------------------------ handlers: link in, link out, link call, complete


def by_id(result: dict[str, Any], label: str = "Test") -> dict[str, dict[str, Any]]:
    return {n["id"]: n for n in tab_of(result, label)["nodes"]}


OFF_TAB = {"id": "t3", "type": "tab", "label": "Off", "disabled": True}


def test_link_in_and_out_on_one_tab_become_link_nodes():
    r = convert_nodes(
        N("inject", "src", payloadType="str", payload="x", wires=[["lo"]]),
        N("link out", "lo", links=["li"]),
        N("link in", "li", name="alerts", wires=[["dbg"]]),
        N("debug", "dbg"),
    )
    nodes = by_id(r)
    assert nodes["li"]["type"] == "link-in" and nodes["li"]["config"]["channel"] == "alerts"
    assert nodes["lo"]["type"] == "link-out" and nodes["lo"]["config"]["mode"] == "send"
    assert nodes["lo"]["config"]["channel"] == "alerts"
    assert targets(tab_of(r, "Test"), "src") == ["lo"]
    assert targets(tab_of(r, "Test"), "li") == ["dbg"]
    assert warnings(r) == []
    for n in nodes.values():
        valid(n)


def test_link_between_tabs_is_kept_with_the_same_channel():
    tab2 = {"id": "t2", "type": "tab", "label": "Other"}
    r = convert([TAB, tab2, N("link out", "lo", links=["li"]), N("link in", "li", z="t2", name="alerts")])
    [out] = [n for n in tab_of(r, "Test")["nodes"] if n["type"] == "link-out"]
    [inn] = [n for n in tab_of(r, "Other")["nodes"] if n["type"] == "link-in"]
    assert out["config"]["channel"] == inn["config"]["channel"] == "alerts"
    assert warnings(r) == []


def test_link_channel_names_are_unique_and_generated():
    r = convert_nodes(
        N("link in", "a1", name="a"),
        N("link in", "a2", name="a"),
        N("link in", "u1", name=""),
        N("link in", "u2"),
        N("link out", "lo", links=["a2"]),
    )
    nodes = by_id(r)
    assert [nodes[i]["config"]["channel"] for i in ("a1", "a2", "u1", "u2")] == ["a", "a-2", "link-1", "link-2"]
    assert nodes["lo"]["config"]["channel"] == "a-2"


def test_link_channel_names_keep_exact_names_before_suffixed_duplicates():
    r = convert_nodes(N("link in", "a1", name="a"), N("link in", "a2", name="a"), N("link in", "a3", name="a-2"))
    nodes = by_id(r)
    assert [nodes[i]["config"]["channel"] for i in ("a1", "a2", "a3")] == ["a", "a-3", "a-2"]


def test_link_out_to_several_link_ins_becomes_one_link_out_per_target():
    r = convert_nodes(
        N("inject", "src", payloadType="str", payload="x", wires=[["lo"]]),
        N("inject", "src2", payloadType="str", payload="y", wires=[["lo"]]),
        N("link out", "lo", name="out", links=["i1", "i2", "i3"]),
        N("link in", "i1", name="a", wires=[["d1"]]),
        N("link in", "i2", name="b", wires=[["d2"]]),
        N("link in", "i3", name="c"),
        N("debug", "d1"),
        N("debug", "d2"),
    )
    tab = tab_of(r, "Test")
    nodes = by_id(r)
    assert [nodes[i]["config"]["channel"] for i in ("lo", "lo-2", "lo-3")] == ["a", "b", "c"]
    assert all(nodes[i]["type"] == "link-out" and nodes[i]["config"]["name"] == "out" for i in ("lo", "lo-2", "lo-3"))
    assert nodes["lo-2"]["y"] == nodes["lo"]["y"] + 30 and nodes["lo-3"]["y"] == nodes["lo"]["y"] + 60
    assert nodes["lo-2"]["x"] == nodes["lo"]["x"]
    # every source that wired to the original link out wires to each new one
    assert targets(tab, "src") == ["lo", "lo-2", "lo-3"]
    assert targets(tab, "src2") == ["lo", "lo-2", "lo-3"]
    assert targets(tab, "lo") == []  # link outs have no outputs
    assert [(i["level"], i["node"]) for i in r["report"] if "one Link out per target" in i["message"]] == [("info", "out")]
    assert warnings(r) == []
    for n in nodes.values():
        valid(n)


def test_link_out_to_several_link_ins_avoids_ids_already_in_use():
    r = convert_nodes(N("link out", "lo", links=["i1", "i2"]), N("link in", "i1", name="a"), N("link in", "i2", name="b"), N("debug", "lo-2"))
    tab = tab_of(r, "Test")
    ids = [n["id"] for n in tab["nodes"]]
    assert len(ids) == len(set(ids)) == 5  # i1, i2, lo, the extra link out (lo-2), and the debug node renamed (lo-2-2)
    assert sorted(n["config"]["channel"] for n in tab["nodes"] if n["type"] == "link-out") == ["a", "b"]
    assert "lo-2" in ids and "lo-2-2" in ids


def test_link_out_in_return_mode_is_a_return_link_out():
    conv = one(N("link out", "lo", mode="return"))
    assert conv["type"] == "link-out" and conv["config"]["mode"] == "return"


def test_link_out_without_any_link_in_has_an_empty_channel_and_a_warning():
    r = convert_nodes(N("link out", "lo", links=["gone"]))
    [lo] = tab_of(r, "Test")["nodes"]
    assert lo["type"] == "link-out" and lo["config"]["channel"] == ""
    assert any("gone" in w for w in warnings(r))


def test_link_out_to_a_link_in_on_a_disabled_tab_keeps_its_channel():
    r = convert([TAB, OFF_TAB, N("link out", "lo", links=["li"]), N("link in", "li", z="t3", name="alerts")])
    [lo] = tab_of(r, "Test")["nodes"]
    assert lo["config"]["channel"] == "alerts"  # the tab is disabled, not gone: enabled again, the link works
    assert warnings(r) == []


def test_disabled_nodes_are_imported_disabled_with_their_wires():
    r = convert_nodes(
        N("inject", "src", payloadType="str", payload="x", wires=[["dbg"]]),
        N("debug", "dbg", d=True),
        N("link out", "lo", links=["li"], d=True),
        N("link in", "li", name="alerts"),
    )
    nodes = by_id(r)
    assert nodes["dbg"].get("disabled") is True and nodes["src"].get("disabled") is None
    assert nodes["lo"].get("disabled") is True
    assert targets(tab_of(r, "Test"), "src") == ["dbg"]  # the wire is kept: enabled again, it carries messages
    assert warnings(r) == []


@pytest.mark.parametrize("timeout, expected", [("5", 5.0), ("0.5", 0.5), (None, 30.0), ("", 30.0)])
def test_link_call_static_takes_the_channel_of_its_link_in_and_its_timeout(timeout, expected):
    r = convert_nodes(N("link call", "c1", linkType="static", links=["li"], timeout=timeout), N("link in", "li", name="svc"))
    conv = by_id(r)["c1"]
    assert conv["type"] == "link-call"
    assert conv["config"]["channel"] == "svc" and conv["config"]["timeout"] == expected
    assert warnings(r) == []


@pytest.mark.parametrize("timeout", ["-1", "0", "abc"])
def test_link_call_timeout_that_is_not_positive_becomes_30_with_a_warning(timeout):
    r = convert_nodes(N("link call", "c1", links=["li"], timeout=timeout), N("link in", "li", name="svc"))
    assert by_id(r)["c1"]["config"]["timeout"] == 30
    assert warnings(r)


def test_link_call_dynamic_has_no_channel():
    r = convert_nodes(N("link call", "c1", linkType="dynamic", links=[], timeout="5"))
    assert by_id(r)["c1"]["config"] == {"channel": "", "timeout": 5.0}
    assert warnings(r) == []


def test_link_call_without_a_link_in_has_an_empty_channel_and_a_warning():
    r = convert_nodes(N("link call", "c1", links=["gone"]))
    assert by_id(r)["c1"]["config"]["channel"] == ""
    assert any("gone" in w for w in warnings(r))


def test_link_call_to_several_link_ins_uses_the_first_with_a_warning():
    r = convert_nodes(N("link call", "c1", links=["l1", "l2"]), N("link in", "l1", name="a"), N("link in", "l2", name="b"))
    assert by_id(r)["c1"]["config"]["channel"] == "a"
    assert any("first" in w for w in warnings(r))


def test_complete_converts_its_scope_to_new_ids_and_reports_the_rest():
    r = convert_nodes(N("complete", "c1", scope=["w1", "w2", "nope"]), N("debug", "w1"), N("debug", "w2"))
    assert by_id(r)["c1"]["type"] == "complete"
    assert by_id(r)["c1"]["config"]["nodes"] == ["w1", "w2"]
    assert any("nope" in w for w in warnings(r))


def test_complete_does_not_watch_nodes_of_another_tab():
    tab2 = {"id": "t2", "type": "tab", "label": "Other"}
    r = convert([TAB, tab2, N("complete", "c1", scope=["w3"]), N("debug", "w3", z="t2")])
    assert by_id(r)["c1"]["config"]["nodes"] == []
    assert any("watches nothing" in w for w in warnings(r))


@pytest.mark.parametrize("fields", [{"scope": []}, {}], ids=["empty", "missing"])
def test_complete_with_no_node_to_watch_warns(fields):
    r = convert_nodes(N("complete", "c1", **fields))
    assert by_id(r)["c1"]["config"]["nodes"] == []
    assert any("watches nothing" in w for w in warnings(r))


LINK_JUNK = [
    pytest.param(N("link in", name=["a"], wires="x"), "link-in", id="link-in"),
    pytest.param(N("link in", name=None, links=5), "link-in", id="link-in-no-name"),
    pytest.param(N("link out", links="li", mode=7), "link-out", id="link-out-text-links"),
    pytest.param(N("link out", links=[None, 3, {"a": 1}], mode="weird"), "link-out", id="link-out-junk-links"),
    pytest.param(N("link out", links=None, mode=None), "link-out", id="link-out-no-links"),
    pytest.param(N("link call", links="li", linkType=5, timeout=[1]), "link-call", id="link-call"),
    pytest.param(N("link call", links=[None], timeout="abc", linkType="dynamic"), "link-call", id="link-call-dynamic-junk"),
    pytest.param(N("link call", links=["li"], timeout=float("nan")), "link-call", id="link-call-nan"),
    pytest.param(N("link call", links=["li"], timeout=True), "link-call", id="link-call-bool"),
    pytest.param(N("link call", links=["li"], timeout="1e999"), "link-call", id="link-call-infinite"),
    pytest.param(N("complete", scope="x", uncaught="yes"), "complete", id="complete-text-scope"),
    pytest.param(N("complete", scope=[None, 1, {"a": 1}]), "complete", id="complete-junk-scope"),
]  # fmt: skip


@pytest.mark.parametrize("node, type_", LINK_JUNK)
def test_link_and_complete_junk_values_convert_to_their_own_type(node, type_):
    r = convert_nodes(N("link in", "li", name="alerts"), node)
    assert not any("no Wirefly equivalent" in w or "could not convert" in w for w in warnings(r))
    assert by_id(r)["n1"]["type"] == type_
    for n in tab_of(r, "Test")["nodes"]:
        valid(n)


# ------------------------------------------------------------------ groups


def test_groups_become_wirefly_groups_with_their_name_and_colour():
    r = convert_nodes(
        N("debug", "a", g="g1"),
        N("debug", "b", g="g1"),
        N("debug", "c"),
        {"id": "g1", "type": "group", "z": "t1", "name": "Lights", "style": {"fill": "#FFBFBF", "stroke": "#999999"}, "nodes": ["a", "b"]},
    )
    assert tab_of(r, "Test")["groups"] == [{"id": "g1", "label": "Lights", "color": "#ffbfbf", "nodes": ["a", "b"]}]
    assert warnings(r) == []


def test_a_group_inside_a_group_is_kept_and_the_outer_one_frames_its_nodes_too():
    r = convert_nodes(
        N("debug", "a"),
        N("debug", "b"),
        N("junction", "j"),
        {"id": "inner", "type": "group", "z": "t1", "name": "In", "style": {"stroke": "#3f93cf"}, "nodes": ["b"]},
        {"id": "outer", "type": "group", "z": "t1", "nodes": ["a", "inner", "j", "missing"]},
    )
    groups = {g["id"]: g for g in tab_of(r, "Test")["groups"]}
    assert groups["outer"]["nodes"] == ["a", "b"]  # a junction is dissolved, an unknown id left out
    assert groups["inner"] == {"id": "inner", "label": "In", "color": "#3f93cf", "nodes": ["b"]}
    assert groups["outer"]["color"] == ""


def test_an_empty_group_is_left_out_and_a_tab_without_groups_has_no_key():
    r = convert_nodes(N("debug", "a"), {"id": "g", "type": "group", "z": "t1", "nodes": []})
    assert "groups" not in tab_of(r, "Test")


def test_imported_groups_are_accepted_by_the_api():
    r = convert_nodes(N("debug", "a"), {"id": "g", "type": "group", "z": "t1", "name": "G", "nodes": ["a"]})
    ApiFlows.model_validate({"tabs": r["tabs"]})


@pytest.mark.parametrize("inside", [{"a": "a"}, {"a": "b", "b": "a"}])
def test_a_subflow_that_contains_itself_is_refused(inside):
    nodes: list[dict[str, Any]] = [{"id": s, "type": "subflow", "name": s.upper(), "in": [], "out": []} for s in inside]
    nodes += [{"id": f"n{s}", "type": f"subflow:{of}", "z": s, "wires": []} for s, of in inside.items()]
    with pytest.raises(ValueError, match="contains itself: A → "):
        convert(nodes)
