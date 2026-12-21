import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime, expand_env
from wirefly.server import create_app
from wirefly.subflows import SubflowDef, sync_types

REG = default_registry()

DOUBLE = """
async def on_message(msg, send):
    msg["payload"] = msg["payload"] * 2
    await send(msg)
"""

BOOM = """
def on_message(msg, send):
    raise ValueError("boom")
"""


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_payloads(rt: Runtime) -> list:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug"]


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


async def test_messages_flow_through_wires() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]], payload="21"),
            nd("fn", "function", [["dbg"]], code=DOUBLE),
            nd("dbg", "debug"),
        )
    )
    assert rt.inject("inj")
    await settle()
    assert debug_payloads(rt) == [42]
    await rt.stop()


async def test_fan_out_gives_each_branch_its_own_copy() -> None:
    mutate = 'def on_message(msg, send):\n    msg["payload"] = "changed"\n    return msg\n'
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["a", "b"]], payload='"orig"'),
            nd("a", "function", [["dbg"]], code=mutate),
            nd("b", "debug"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert sorted(debug_payloads(rt)) == ["changed", "orig"]
    await rt.stop()


async def test_errors_go_to_catch_nodes() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=BOOM),
            nd("catch", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    caught = [e["value"] for e in rt.debug_log if e["kind"] == "debug"]
    assert caught and "boom" in caught[0]["error"]["message"]
    assert caught[0]["error"]["source"]["id"] == "fn"
    await rt.stop()


async def test_redeploy_only_restarts_changed_nodes() -> None:
    rt = Runtime(REG)
    nodes = [nd("inj", "inject", [["dbg"]]), nd("dbg", "debug")]
    await rt.deploy(flow(*nodes))
    inj, dbg = rt.nodes["inj"], rt.nodes["dbg"]

    res = await rt.deploy(flow(nd("inj", "inject", [["dbg"]], payload='"x"'), nd("dbg", "debug")))
    assert res.stopped == 1 and res.started == 1
    assert rt.nodes["inj"] is not inj and rt.nodes["dbg"] is dbg
    await rt.stop()


async def test_redeploy_with_explicit_defaults_restarts_nothing() -> None:
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]], payload="1"), nd("dbg", "debug")))
    # the editor sends full configs (defaults filled in) — that is not a change
    res = await rt.deploy(
        flow(
            nd("inj", "inject", [["dbg"]], payload="1", topic="", repeat="none", interval=60, once=False, name=""),
            nd("dbg", "debug", output="msg.payload", active=True, console=False),
        )
    )
    assert (res.stopped, res.started) == (0, 0)
    await rt.stop()


async def test_invalid_config_and_unknown_type_are_reported() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(flow(nd("a", "nope"), nd("b", "inject", interval=-5)))
    assert set(res.errors) == {"a", "b"}
    assert rt.statuses["a"]["color"] == "red"
    await rt.stop()


async def test_deploy_reports_all_config_errors() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(flow(nd("b", "inject", repeat="bogus", interval=-5)))
    assert len(res.field_errors["b"]) == 2
    assert [e["field"] for e in res.field_errors["b"]] == ["repeat", "interval"]
    assert res.errors["b"].startswith("repeat: ") and res.errors["b"].endswith("(+1 more)")
    assert rt.statuses["b"] == {"color": "red", "text": f"invalid config — {res.errors['b']}"}
    await rt.stop()


async def test_deploy_field_errors_inside_subflow() -> None:
    sf = SubflowDef("sf", "Sf", nodes=[NodeDef(id="n", type="inject", flow_id="sf", config={"interval": -5})])
    reg = default_registry()
    sync_types(reg, [sf])
    rt = Runtime(reg)
    instance = NodeDef(id="i1", type="subflow:sf", flow_id="f1")
    res = await rt.deploy(flow(instance), [sf])
    assert [e["field"] for e in res.field_errors["i1~n"]] == ["interval"]
    assert "i1" not in res.field_errors
    await rt.stop()


def test_valid_nodes_still_start_and_project_saved(tmp_path: Path) -> None:
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        tabs = {
            "tabs": [
                {
                    "id": "api",
                    "label": "API",
                    "nodes": [
                        {"id": "bad", "type": "inject", "config": {"repeat": "bogus", "interval": -5}},
                        {"id": "in", "type": "http-in", "config": {"method": "GET", "url": "/hello"}},
                        {"id": "tpl", "type": "template", "config": {"template": "Hello {{ payload.name }}"}},
                        {"id": "out", "type": "http-response", "config": {}},
                    ],
                    "edges": [{"source": "in", "target": "tpl"}, {"source": "tpl", "target": "out"}],
                }
            ]
        }
        body = client.put("/api/flows", json=tabs).json()
        assert set(body["errors"]) == {"bad"}
        assert {e["field"] for e in body["field_errors"]["bad"]} == {"repeat", "interval"}
        assert body["started"] == 3
        assert client.get("/hello", params={"name": "Ada"}).text == "Hello Ada"
        assert (tmp_path / "flows" / "api.yaml").exists()


async def test_desktop_node_on_a_server_says_desktop_only() -> None:
    rt = Runtime(REG)  # the server's registry: no desktop nodes
    res = await rt.deploy(flow(nd("hk", "desktop-hotkey", [["dbg"]], shortcut="Ctrl+Alt+B"), nd("dbg", "debug")))
    assert "desktop app only" in res.errors["hk"]
    assert rt.statuses["hk"] == {"color": "grey", "text": "desktop app only"}
    assert "dbg" not in res.errors
    await rt.stop()


async def test_function_syntax_error_sets_status() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(flow(nd("fn", "function", code="def on_message(msg, send)\n  pass")))
    assert "fn" in res.errors
    assert "syntax error" in rt.statuses["fn"]["text"]
    await rt.stop()


def test_project_roundtrip_keeps_code_in_py_files(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    flows = flow(nd("fn", "function", [["dbg"]], code=DOUBLE, name="Double"), nd("dbg", "debug"))
    proj.save_flows(flows)
    assert (tmp_path / "flows" / "f1" / "fn.py").read_text() == DOUBLE
    assert "$file" in (tmp_path / "flows" / "f1.yaml").read_text()
    loaded = proj.load_flows()
    assert loaded[0].nodes[0].config["code"] == DOUBLE
    assert loaded[0].nodes[0].wires == [["dbg"]]

    proj.save_flows(flow(nd("dbg", "debug")))  # function node deleted → its file too
    assert not (tmp_path / "flows" / "f1" / "fn.py").exists()


def test_api_deploy_inject_and_http_in(tmp_path: Path) -> None:
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        assert {t["type"] for t in client.get("/api/node-types").json()} >= {"inject", "function", "ui-gauge"}
        tabs = {
            "tabs": [
                {
                    "id": "api",
                    "label": "API",
                    "nodes": [
                        {"id": "in", "type": "http-in", "config": {"method": "GET", "url": "/hello"}},
                        {"id": "tpl", "type": "template", "config": {"template": "Hello {{ payload.name }}"}},
                        {"id": "out", "type": "http-response", "config": {}},
                    ],
                    "edges": [{"source": "in", "target": "tpl"}, {"source": "tpl", "target": "out"}],
                }
            ]
        }
        r = client.put("/api/flows", json=tabs)
        assert r.status_code == 200 and r.json()["errors"] == {}
        assert client.get("/hello", params={"name": "Ada"}).text == "Hello Ada"
        assert client.get("/api/flows").json()["tabs"][0]["edges"][1] == {"source": "tpl", "output": 0, "target": "out"}
        assert (tmp_path / "flows" / "api.yaml").exists()

        with client.websocket_connect("/api/ws") as ws:
            assert ws.receive_json()["t"] == "snapshot"


def test_expand_env_substitutes_variables_and_defaults(monkeypatch) -> None:
    monkeypatch.setenv("BN_HOST", "mosquitto")
    monkeypatch.delenv("BN_MISSING", raising=False)
    assert expand_env("${BN_HOST}:1883") == "mosquitto:1883"
    assert expand_env("${BN_MISSING:-localhost}:1883") == "localhost:1883"
    assert expand_env("${BN_MISSING}") == ""
    assert expand_env({"a": ["${BN_HOST}", 3]}) == {"a": ["mosquitto", 3]}
    assert expand_env("no $ref here, ${not valid}") == "no $ref here, ${not valid}"


async def test_env_is_expanded_at_start_but_not_in_saved_config(monkeypatch) -> None:
    monkeypatch.setenv("BN_PAYLOAD", '"from env"')
    rt = Runtime(REG)
    await rt.deploy(flow(nd("inj", "inject", [["dbg"]], payload="${BN_PAYLOAD}"), nd("dbg", "debug")))
    rt.inject("inj")
    await settle()
    assert debug_payloads(rt) == ["from env"]
    assert rt.defs["inj"].config["payload"] == "${BN_PAYLOAD}"  # what the editor/project sees
    await rt.stop()


async def test_a_default_naming_a_variable_is_expanded_too(monkeypatch) -> None:
    """Regression: a pack's password = "${EMAIL_PASSWORD}" default reached the node as that literal text."""
    from wirefly.node import Field, Node

    class Secretive(Node):
        type = "secretive"

        class Config(Node.Config):
            token: str = Field(default="${BN_TOKEN}")

        async def on_message(self, msg, send) -> None:
            msg["payload"] = self.config.token
            await send(msg)

    monkeypatch.setenv("BN_TOKEN", "s3cret")
    reg = default_registry()
    reg.register(Secretive)
    rt = Runtime(reg)
    await rt.deploy(flow(nd("inj", "inject", [["s"]]), nd("s", "secretive", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("inj")
    await settle()
    assert debug_payloads(rt) == ["s3cret"]
    assert "token" not in rt.defs["s"].config  # the project still omits it
    await rt.stop()


async def test_a_node_with_its_own_run_method_still_gets_messages() -> None:
    """Regression: a pack node's `_run` (its connection loop) replaced the loop feeding on_message."""
    from wirefly.node import Node

    class Looping(Node):
        type = "looping"

        async def on_start(self) -> None:
            self.create_task(self._run())

        async def _run(self) -> None:
            await asyncio.sleep(3600)

        async def on_message(self, msg, send) -> None:
            await send(msg)

    reg = default_registry()
    reg.register(Looping)
    rt = Runtime(reg)
    await rt.deploy(flow(nd("inj", "inject", [["l"]]), nd("l", "looping", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("inj")
    await settle()
    assert len(debug_payloads(rt)) == 1
    await rt.stop()


async def test_env_placeholders_do_not_restart_unchanged_nodes() -> None:
    """Regression: a field only valid once ${VAR} is resolved made every deploy restart the node."""
    from wirefly.registry import default_registry
    from wirefly.runtime import FlowDef, NodeDef, Runtime

    reg = default_registry()
    rt = Runtime(reg)
    saved = {"broker": "${MQTT_BROKER:-localhost:1}", "topic": "a/b"}  # as loaded from YAML: defaults omitted
    from_editor = {**reg.get("mqtt-out").Config.model_validate({"topic": "a/b"}).model_dump(), **saved}
    await rt.deploy([FlowDef("f", "F", [NodeDef("m", "mqtt-out", "f", saved)])])
    first = rt.nodes["m"]
    res = await rt.deploy([FlowDef("f", "F", [NodeDef("m", "mqtt-out", "f", from_editor)])])
    assert res.stopped == 0 and rt.nodes["m"] is first
    await rt.stop()
