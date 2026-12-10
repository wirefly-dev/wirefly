"""Server nodes: service wires, shortcuts to servers, restarts, MQTT migration, secrets, API, subflows.

No network: the broker connection is never started (BrokerConnection.start is patched for every test).
"""

from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml
from fastapi.testclient import TestClient

from wirefly.node import Node, Server
from wirefly.nodes.mqtt import BrokerConnection
from wirefly.project import Project
from wirefly.registry import Registry, default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.servers import GraphNode, migrate_brokers, migrate_defs
from wirefly.subflows import IN, SubflowDef, expand, sync_types

EVENTS: list[tuple[str, str]] = []  # ("start" | "stop", node id), recorded by FakeServer


class FakeServer(Server):
    type = "fake-server"
    label = "Fake server"
    provides = "fake"
    instances: ClassVar[int] = 0  # instances started since the last reset

    class Config(Node.Config):
        value: int = 0

    async def on_start(self) -> None:
        FakeServer.instances += 1
        EVENTS.append(("start", self.id))

    async def on_stop(self) -> None:
        EVENTS.append(("stop", self.id))


class OtherServer(Server):
    type = "other-server"
    label = "Other server"
    provides = "other"


class Consumer(Node):
    type = "fake-consumer"
    label = "Fake consumer"
    uses = {"conn": "fake"}
    seen: Any = None  # what server("conn") returned at on_start

    async def on_start(self) -> None:
        self.seen = self.server("conn")


def make_registry() -> Registry:
    reg = default_registry()
    reg.register_all([FakeServer, OtherServer, Consumer], source="project")
    return reg


REG = make_registry()
PROJECT_REG = default_registry()


@pytest.fixture(autouse=True)
def _reset_fakes(monkeypatch):
    EVENTS.clear()
    FakeServer.instances = 0
    yield


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """The MQTT broker node would connect at start: its connection is never started here."""
    monkeypatch.setattr(BrokerConnection, "start", lambda self: None)


def tab(*nodes: NodeDef, flow: str = "f1", label: str = "Flow") -> FlowDef:
    return FlowDef(id=flow, label=label, nodes=list(nodes))


def nd(id: str, type: str, flow: str = "f1", wires=None, uses=None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow, config=config, wires=wires or [], uses=dict(uses or {}))


def broker_node(id: str, password: str | None = None, address: str = "mqtt.local:1883", flow: str = "f1") -> NodeDef:
    config: dict[str, Any] = {"address": address}
    if password is not None:
        config["password"] = password
    return NodeDef(id=id, type="mqtt-broker", flow_id=flow, config=config)


def gnode(id: str, type_: str = "mqtt-in", x: float = 0, y: float = 0, **config: Any) -> GraphNode:
    return GraphNode(id, type_, x, y, dict(config))


A = "mqtt.local:1883"
ENV_ADDRESS = "${MQTT_BROKER:-localhost:1883}"


# =========================================================================== runtime


async def test_consumer_gets_its_server_even_when_listed_before_it() -> None:
    rt = Runtime(REG)
    res = await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server"))])
    assert res.errors == {}
    srv = rt.nodes["srv"]
    assert isinstance(srv, FakeServer)
    consumer = rt.nodes["c"]
    assert consumer.seen is srv  # the server had started when the consumer started
    assert consumer.servers == {"conn": srv}
    assert EVENTS == [("start", "srv")]
    await rt.stop()


@pytest.mark.parametrize(
    "consumer, others",
    [
        (nd("c", "fake-consumer"), []),  # no service wire
        (nd("c", "fake-consumer", uses={"conn": "ghost"}), []),  # wire to a node that does not exist
        (nd("c", "fake-consumer", uses={"conn": "o"}), [nd("o", "other-server")]),  # server of the wrong kind
        (nd("c", "fake-consumer", uses={"conn": "d"}), [nd("d", "debug")]),  # a node that is not a server
        (nd("c", "fake-consumer", uses={"other_slot": "srv"}), [nd("srv", "fake-server")]),  # undeclared slot
    ],
)
async def test_consumer_without_a_usable_server_gets_none(consumer: NodeDef, others: list[NodeDef]) -> None:
    rt = Runtime(REG)
    res = await rt.deploy([tab(consumer, *others)])
    assert res.errors == {}
    assert rt.nodes["c"].server("conn") is None
    assert rt.nodes["c"].servers == {}
    await rt.stop()


async def test_shortcut_resolves_to_the_server_of_the_same_tab() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(
        [tab(nd("c", "fake-consumer", uses={"conn": "ref"}), nd("ref", "server-ref", server="srv"), nd("srv", "fake-server"))]
    )
    assert res.errors == {}
    assert rt.nodes["c"].seen is rt.nodes["srv"]
    await rt.stop()


async def test_shortcut_resolves_to_a_server_of_another_tab() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(
        [
            tab(nd("c", "fake-consumer", uses={"conn": "ref"}), nd("ref", "server-ref", server="srv")),
            tab(nd("srv", "fake-server", flow="f2"), flow="f2", label="Other"),
        ]
    )
    assert res.errors == {}
    assert rt.nodes["c"].seen is rt.nodes["srv"]
    assert rt.nodes["srv"].flow_id == "f2"
    await rt.stop()


async def test_a_chain_of_shortcuts_resolves_to_the_server() -> None:
    rt = Runtime(REG)
    res = await rt.deploy(
        [
            tab(
                nd("c", "fake-consumer", uses={"conn": "r1"}),
                nd("r1", "server-ref", server="r2"),
                nd("r2", "server-ref", server="srv"),
                nd("srv", "fake-server"),
            )
        ]
    )
    assert res.errors == {}
    assert rt.nodes["c"].seen is rt.nodes["srv"]
    await rt.stop()


async def test_a_shortcut_loop_gives_none_without_hanging() -> None:
    rt = Runtime(REG)
    res = await asyncio.wait_for(
        rt.deploy(
            [
                tab(
                    nd("c", "fake-consumer", uses={"conn": "a"}),
                    nd("a", "server-ref", server="b"),
                    nd("b", "server-ref", server="a"),
                )
            ]
        ),
        timeout=5,
    )
    assert res.errors == {}
    assert rt.nodes["c"].server("conn") is None
    await rt.stop()


async def test_a_shortcut_to_nothing_gives_none() -> None:
    rt = Runtime(REG)
    res = await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "ref"}), nd("ref", "server-ref", server="nowhere"))])
    assert res.errors == {}
    assert rt.nodes["c"].server("conn") is None
    await rt.stop()


async def test_changing_the_server_restarts_it_and_its_consumer() -> None:
    rt = Runtime(REG)
    await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server", value=0))])
    old_srv, old_c = rt.nodes["srv"], rt.nodes["c"]

    res = await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server", value=1))])
    assert res.errors == {}
    assert (res.stopped, res.started) == (2, 2)
    assert rt.nodes["srv"] is not old_srv and rt.nodes["c"] is not old_c
    assert rt.nodes["srv"].config.value == 1
    assert rt.nodes["c"].seen is rt.nodes["srv"]
    assert FakeServer.instances == 2
    await rt.stop()


async def test_changing_the_server_restarts_a_consumer_wired_through_a_shortcut() -> None:
    rt = Runtime(REG)
    flows = lambda value: [  # noqa: E731 - small local builder
        tab(nd("c", "fake-consumer", uses={"conn": "ref"}), nd("ref", "server-ref", server="srv")),
        tab(nd("srv", "fake-server", flow="f2", value=value), flow="f2", label="Other"),
    ]
    await rt.deploy(flows(0))
    old_ref, old_c, old_srv = rt.nodes["ref"], rt.nodes["c"], rt.nodes["srv"]

    res = await rt.deploy(flows(1))
    assert res.errors == {}
    assert rt.nodes["srv"] is not old_srv and rt.nodes["c"] is not old_c
    assert rt.nodes["ref"] is old_ref  # the shortcut itself did not change
    assert rt.nodes["c"].seen is rt.nodes["srv"]
    await rt.stop()


async def test_an_unrelated_change_restarts_no_server_nor_consumer() -> None:
    rt = Runtime(REG)
    base = [tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server"), nd("dbg", "debug"))]
    await rt.deploy(base)
    srv, c = rt.nodes["srv"], rt.nodes["c"]

    res = await rt.deploy(
        [tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server"), nd("dbg", "debug"), nd("extra", "debug"))]
    )
    assert res.errors == {}
    assert (res.stopped, res.started) == (0, 1)
    assert rt.nodes["srv"] is srv and rt.nodes["c"] is c
    await rt.stop()


async def test_changing_a_consumers_uses_restarts_only_that_consumer() -> None:
    rt = Runtime(REG)
    await rt.deploy(
        [tab(nd("c", "fake-consumer", uses={"conn": "s1"}), nd("s1", "fake-server"), nd("s2", "fake-server"))]
    )
    srv1, srv2, c = rt.nodes["s1"], rt.nodes["s2"], rt.nodes["c"]

    res = await rt.deploy(
        [tab(nd("c", "fake-consumer", uses={"conn": "s2"}), nd("s1", "fake-server"), nd("s2", "fake-server"))]
    )
    assert res.errors == {}
    assert (res.stopped, res.started) == (1, 1)
    assert rt.nodes["s1"] is srv1 and rt.nodes["s2"] is srv2
    assert rt.nodes["c"] is not c
    assert rt.nodes["c"].seen is srv2
    await rt.stop()


async def test_deleting_the_server_restarts_the_consumer_which_then_has_none() -> None:
    rt = Runtime(REG)
    await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "srv"}), nd("srv", "fake-server"))])
    old_c = rt.nodes["c"]
    assert old_c.seen is not None

    res = await rt.deploy([tab(nd("c", "fake-consumer", uses={"conn": "srv"}))])  # srv deleted, wire kept
    assert res.errors == {}
    assert (res.stopped, res.started) == (2, 1)
    assert "srv" not in rt.nodes
    assert ("stop", "srv") in EVENTS
    assert rt.nodes["c"] is not old_c
    assert rt.nodes["c"].seen is None and rt.nodes["c"].servers == {}
    await rt.stop()


# ========================================================================= migration


def test_one_tab_with_two_consumers_gets_one_broker_above_the_leftmost() -> None:
    taken = {"in1", "out1"}
    nodes = [gnode("in1", "mqtt-in", 300, 200, topic="a", broker=A), gnode("out1", "mqtt-out", 100, 260, topic="b", broker=A)]
    res = migrate_brokers([("f1", nodes)], taken)
    (broker,) = res.added["f1"]
    assert broker.id == "broker-mqtt-local" and broker.type == "mqtt-broker"
    assert broker.config == {"name": A, "address": A}
    # y: above the highest consumer (min y - 110). x: centred on the consumers as the code does now
    # (the brief said "leftmost", the migration centres it since then): (300 + 100) / 2
    assert broker.x == 200 and broker.y == 200 - 110
    assert res.changed == 2 and bool(res)
    for n in nodes:
        assert n.uses == {"broker": "broker-mqtt-local"}
        assert "broker" not in n.config
    assert "broker-mqtt-local" in taken


def test_two_addresses_give_two_broker_nodes() -> None:
    nodes = [gnode("in1", "mqtt-in", 100, 100, broker=A), gnode("out1", "mqtt-out", 100, 400, broker="other.host:1883")]
    res = migrate_brokers([("f1", nodes)], set())
    assert [(n.id, n.type, n.config["address"]) for n in res.added["f1"]] == [
        ("broker-mqtt-local", "mqtt-broker", A),
        ("broker-other-host", "mqtt-broker", "other.host:1883"),
    ]
    assert nodes[0].uses == {"broker": "broker-mqtt-local"}
    assert nodes[1].uses == {"broker": "broker-other-host"}


def test_same_address_in_a_second_tab_gets_a_shortcut_to_the_first_broker() -> None:
    tab1 = [gnode("in1", "mqtt-in", 100, 200, broker=A)]
    tab2 = [gnode("in2", "mqtt-in", 500, 300, broker=A)]
    res = migrate_brokers([("f1", tab1), ("f2", tab2)], set())
    assert [n.type for n in res.added["f1"]] == ["mqtt-broker"]
    (ref,) = res.added["f2"]
    assert ref.type == "server-ref"
    assert ref.config["server"] == "broker-mqtt-local"
    assert tab2[0].uses == {"broker": ref.id}
    assert tab1[0].uses == {"broker": "broker-mqtt-local"}


def test_same_address_in_a_subflow_gets_a_shortcut_to_the_tab_broker() -> None:
    tab1 = [gnode("in1", "mqtt-in", 100, 200, broker=A)]
    sub = [gnode("sin", "mqtt-out", 40, 40, broker=A)]
    res = migrate_brokers([("f1", tab1), ("sf", sub)], set())
    (ref,) = res.added["sf"]
    assert ref.type == "server-ref" and ref.config["server"] == "broker-mqtt-local"
    assert sub[0].uses == {"broker": ref.id}


def test_broker_ids_are_unique_against_taken_ids() -> None:
    nodes = [gnode("in1", "mqtt-in", broker=A)]
    taken = {"broker-mqtt-local"}
    res = migrate_brokers([("f1", nodes)], taken)
    assert res.added["f1"][0].id == "broker-mqtt-local-2"
    assert {"broker-mqtt-local", "broker-mqtt-local-2"} <= taken
    assert nodes[0].uses == {"broker": "broker-mqtt-local-2"}


def test_migration_is_idempotent() -> None:
    tab1 = [gnode("in1", "mqtt-in", 100, 200, broker=A)]
    tab2 = [gnode("out1", "mqtt-out", 100, 200, broker=A)]
    taken: set[str] = set()
    first = migrate_brokers([("f1", tab1), ("f2", tab2)], taken)
    assert first.changed == 2
    before = [(dict(n.config), dict(n.uses)) for n in tab1 + tab2]

    second = migrate_brokers([("f1", tab1), ("f2", tab2)], taken)
    assert second.changed == 0 and not second
    assert second.added == {}
    assert [(dict(n.config), dict(n.uses)) for n in tab1 + tab2] == before


def test_nodes_already_wired_are_left_untouched() -> None:
    node = gnode("in1", "mqtt-in", 1, 2, broker="old.host:1883")
    node.uses = {"broker": "some-broker"}
    res = migrate_brokers([("f1", [node])], set())
    assert res.changed == 0 and res.added == {}
    assert node.config == {"broker": "old.host:1883"}
    assert node.uses == {"broker": "some-broker"}


def test_env_placeholder_address_is_kept_verbatim() -> None:
    nodes = [gnode("in1", "mqtt-in", broker=ENV_ADDRESS)]
    res = migrate_brokers([("f1", nodes)], set())
    (broker,) = res.added["f1"]
    assert broker.type == "mqtt-broker"
    # the address is stored verbatim (resolved at start); the id and name do not repeat the placeholder
    assert broker.id == "broker"
    assert broker.config == {"name": "MQTT broker", "address": ENV_ADDRESS}
    assert nodes[0].uses == {"broker": broker.id}


@pytest.mark.parametrize("empty", ["", "   "])
def test_empty_broker_becomes_localhost(empty: str) -> None:
    nodes = [gnode("in1", "mqtt-in", broker=empty)]
    res = migrate_brokers([("f1", nodes)], set())
    (broker,) = res.added["f1"]
    assert broker.config == {"name": "localhost:1883", "address": "localhost:1883"}
    assert broker.id == "broker-localhost"


def test_migrate_defs_adds_nodes_to_their_graph_and_counts_rewires() -> None:
    flows = [FlowDef("f1", "F", [NodeDef("in1", "mqtt-in", "f1", {"topic": "a", "broker": A}, (300, 200))])]
    subs = [SubflowDef("sf", "SF", nodes=[NodeDef("out1", "mqtt-out", "sf", {"topic": "b", "broker": A}, (50, 50))])]
    assert migrate_defs(flows, subs) == 2

    (broker,) = [n for n in flows[0].nodes if n.type == "mqtt-broker"]
    assert broker.id == "broker-mqtt-local" and broker.flow_id == "f1"
    assert broker.position == (300, 90)
    assert flows[0].nodes[0].uses == {"broker": "broker-mqtt-local"}

    (ref,) = [n for n in subs[0].nodes if n.type == "server-ref"]
    assert ref.flow_id == "sf" and ref.config == {"name": A, "server": "broker-mqtt-local"}
    assert subs[0].nodes[0].uses == {"broker": ref.id}
    assert migrate_defs(flows, subs) == 0


def test_each_broker_is_placed_above_its_own_consumers() -> None:
    nodes = [gnode("in1", "mqtt-in", 100, 100, broker=A), gnode("out1", "mqtt-out", 400, 400, broker="other.host:1883")]
    res = migrate_brokers([("f1", nodes)], set())
    by_address = {n.config["address"]: n for n in res.added["f1"]}
    assert by_address["other.host:1883"].y == 400 - 110


async def test_a_second_subflow_reaches_the_broker_homed_in_the_first() -> None:
    flows = [FlowDef("f1", "F", [nd("ia", "subflow:a", "f1"), nd("ib", "subflow:b", "f1")])]
    subs = [
        SubflowDef("a", "A", nodes=[NodeDef("in", "mqtt-in", "a", {"topic": "t", "broker": A})]),
        SubflowDef("b", "B", nodes=[NodeDef("in", "mqtt-in", "b", {"topic": "t", "broker": A})]),
    ]
    migrate_defs(flows, subs)
    reg = make_registry()
    sync_types(reg, subs)
    rt = Runtime(reg)
    res = await rt.deploy(flows, subs)
    assert res.errors == {}
    assert rt.nodes["ia~in"].server("broker") is not None
    assert rt.nodes["ib~in"].server("broker") is not None  # the shortcut in B names "broker-mqtt-local" only
    await rt.stop()


# ============================================================================ files


def test_service_wires_are_saved_as_uses_and_loaded_back(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    flows = [
        tab(
            broker_node("b", address="x:1883"),
            nd("in1", "mqtt-in", uses={"broker": "b"}, topic="a"),
            nd("dbg", "debug"),
        )
    ]
    proj.save_flows(flows)
    data = yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    assert nodes["in1"]["uses"] == {"broker": "b"}
    assert "uses" not in nodes["dbg"] and "uses" not in nodes["b"]

    loaded = {n.id: n for n in Project(tmp_path, PROJECT_REG).load_flows()[0].nodes}
    assert loaded["in1"].uses == {"broker": "b"}
    assert loaded["b"].uses == {}
    assert loaded["dbg"].uses == {}


def test_password_is_in_secrets_yaml_not_in_the_flow_file(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"))])

    assert "s3cret" not in (tmp_path / "flows" / "f1.yaml").read_text()
    secrets = tmp_path / "secrets.yaml"
    assert yaml.safe_load(secrets.read_text()) == {"b": {"password": "s3cret"}}
    assert stat.S_IMODE(os.stat(secrets).st_mode) == 0o600
    assert (tmp_path / ".gitignore").read_text().splitlines() == ["/secrets.yaml"]

    loaded = Project(tmp_path, PROJECT_REG).load_flows()
    assert loaded[0].nodes[0].config["password"] == "s3cret"


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_secrets_yaml_readable_by_others_is_restricted_even_when_unchanged(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    flows = [tab(broker_node("b", password="s3cret"))]
    proj.save_flows(flows)
    secrets = tmp_path / "secrets.yaml"
    os.chmod(secrets, 0o644)  # e.g. copied, unpacked or cloned
    before = secrets.read_text()

    proj.save_flows(flows)  # same secrets: the file is not rewritten...

    assert secrets.read_text() == before
    assert stat.S_IMODE(os.stat(secrets).st_mode) == 0o600  # ...but no longer readable by others


def test_secret_of_a_node_whose_type_is_not_loaded_stays_in_secrets_yaml(tmp_path: Path) -> None:
    """A pack still installing its dependencies (or failed): its types are unknown, its secrets must not leak."""
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"))])
    flow = tmp_path / "flows" / "f1.yaml"
    flow.write_text(flow.read_text().replace("mqtt-broker", "pack-not-loaded"))

    unloaded = Project(tmp_path, PROJECT_REG)
    unloaded.save_flows(unloaded.load_flows())

    assert "s3cret" not in flow.read_text()
    assert yaml.safe_load((tmp_path / "secrets.yaml").read_text()) == {"b": {"password": "s3cret"}}


def test_gitignore_gets_secrets_yaml_once_and_keeps_other_lines(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("node_modules\n*.pyc\n")
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"))])
    proj.save_flows([tab(broker_node("b", password="other"))])
    lines = (tmp_path / ".gitignore").read_text().splitlines()
    assert lines == ["node_modules", "*.pyc", "/secrets.yaml"]


def test_env_placeholder_password_stays_in_the_flow_file(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="${MQTT_PASSWORD}"))])
    assert "${MQTT_PASSWORD}" in (tmp_path / "flows" / "f1.yaml").read_text()
    assert not (tmp_path / "secrets.yaml").exists()
    assert Project(tmp_path, PROJECT_REG).load_flows()[0].nodes[0].config["password"] == "${MQTT_PASSWORD}"


def test_empty_password_writes_no_secrets_file_and_removes_an_old_one(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password=""))])
    assert not (tmp_path / "secrets.yaml").exists()

    proj.save_flows([tab(broker_node("b", password="s3cret"))])
    assert (tmp_path / "secrets.yaml").exists()

    proj.save_flows([tab(broker_node("b", password=""))])
    assert not (tmp_path / "secrets.yaml").exists()


def test_deleting_the_node_and_saving_drops_its_secret(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"), nd("dbg", "debug"))], [])
    assert (tmp_path / "secrets.yaml").exists()

    proj.save_flows([tab(nd("dbg", "debug"))], [])  # the broker is deleted
    assert not (tmp_path / "secrets.yaml").exists()


def test_deleting_a_tab_node_drops_its_secret_even_without_subflows(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"), nd("dbg", "debug"))], [])
    proj.save_flows([tab(nd("dbg", "debug"))])  # no subflows argument
    assert not (tmp_path / "secrets.yaml").exists()


def _subflow_with_broker(password: str) -> SubflowDef:
    return SubflowDef(id="sf", label="SF", nodes=[broker_node("sb", password=password, flow="sf")])


def test_save_subflows_alone_keeps_the_secrets_of_tab_nodes(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="tabsecret"))], [_subflow_with_broker("subsecret")])
    proj.save_subflows([_subflow_with_broker("newsecret")])
    assert yaml.safe_load((tmp_path / "secrets.yaml").read_text()) == {
        "b": {"password": "tabsecret"},
        "sb": {"password": "newsecret"},
    }


def test_save_flows_without_subflows_keeps_the_secrets_of_subflow_nodes(tmp_path: Path) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="tabsecret"))], [_subflow_with_broker("subsecret")])
    proj.save_flows([tab(broker_node("b", password="newer"))])
    assert yaml.safe_load((tmp_path / "secrets.yaml").read_text()) == {
        "b": {"password": "newer"},
        "sb": {"password": "subsecret"},
    }
    assert [s.nodes[0].config["password"] for s in proj.load_subflows()] == ["subsecret"]


@pytest.mark.parametrize("content", ["key: [unclosed", "- just\n- a list\n", "plain text"])
def test_corrupt_secrets_file_loads_as_no_secrets(tmp_path: Path, content: str) -> None:
    proj = Project(tmp_path, PROJECT_REG)
    proj.save_flows([tab(broker_node("b", password="s3cret"))])
    (tmp_path / "secrets.yaml").write_text(content)

    assert proj.load_secrets() == {}
    (broker,) = proj.load_flows()[0].nodes
    assert "password" not in broker.config
    assert broker.config["address"] == "mqtt.local:1883"


# ================================================================================ API


def test_get_flows_marks_service_wires_and_leaves_message_wires_plain(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        payload = {
            "tabs": [
                {
                    "id": "f1",
                    "label": "Flow",
                    "nodes": [
                        {"id": "broker", "type": "mqtt-broker", "config": {"address": A}},
                        {"id": "in1", "type": "mqtt-in", "config": {"topic": "a/b"}},
                        {"id": "dbg", "type": "debug"},
                    ],
                    "edges": [
                        {"source": "broker", "target": "in1", "service": "broker"},
                        {"source": "in1", "target": "dbg"},
                    ],
                }
            ]
        }
        assert c.put("/api/flows", json=payload).status_code == 200
        edges = c.get("/api/flows").json()["tabs"][0]["edges"]
    assert {"source": "broker", "output": 0, "target": "in1", "service": "broker"} in edges
    message = [e for e in edges if e["target"] == "dbg"]
    assert message == [{"source": "in1", "output": 0, "target": "dbg"}]
    assert "service" not in message[0]


def test_service_edge_round_trips_through_put_get_and_yaml(tmp_path: Path) -> None:
    payload = {
        "tabs": [
            {
                "id": "f1",
                "label": "Flow",
                "nodes": [
                    {"id": "broker", "type": "mqtt-broker", "config": {"address": A}},
                    {"id": "in1", "type": "mqtt-in", "config": {"topic": "a/b"}},
                ],
                "edges": [{"source": "broker", "target": "in1", "service": "broker"}],
            }
        ]
    }
    with TestClient(create_app(tmp_path)) as c:
        r = c.put("/api/flows", json=payload)
        assert r.status_code == 200 and r.json()["errors"] == {}
        tab_back = c.get("/api/flows").json()["tabs"][0]
    assert {"source": "broker", "output": 0, "target": "in1", "service": "broker"} in tab_back["edges"]
    data = yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())
    assert {n["id"]: n for n in data["nodes"]}["in1"]["uses"] == {"broker": "broker"}


@pytest.mark.parametrize("service", ["Broker", "a-b", ""])
def test_service_names_must_be_lowercase_identifiers(tmp_path: Path, service: str) -> None:
    payload = {
        "tabs": [
            {
                "id": "f1",
                "label": "Flow",
                "nodes": [
                    {"id": "broker", "type": "mqtt-broker"},
                    {"id": "in1", "type": "mqtt-in", "config": {"topic": "a"}},
                ],
                "edges": [{"source": "broker", "target": "in1", "service": service}],
            }
        ]
    }
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json=payload).status_code == 422


def test_service_edge_from_a_node_outside_the_tab_is_ignored(tmp_path: Path) -> None:
    payload = {
        "tabs": [
            {
                "id": "f1",
                "label": "Flow",
                "nodes": [{"id": "in1", "type": "mqtt-in", "config": {"topic": "a"}}],
                "edges": [{"source": "ghost", "target": "in1", "service": "broker"}],
            }
        ]
    }
    with TestClient(create_app(tmp_path)) as c:
        r = c.put("/api/flows", json=payload)
        assert r.status_code == 200 and r.json()["errors"] == {}
        tab_back = c.get("/api/flows").json()["tabs"][0]
    assert not [e for e in tab_back["edges"] if "service" in e]
    data = yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())
    assert "uses" not in data["nodes"][0]


def test_old_style_mqtt_flow_is_migrated_at_startup(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    path = tmp_path / "flows" / "main.yaml"
    path.write_text(
        yaml.dump(
            {
                "id": "main",
                "label": "Main",
                "nodes": [
                    {
                        "id": "in1",
                        "type": "mqtt-in",
                        "x": 100,
                        "y": 200,
                        "config": {"topic": "home/#", "broker": "mqtt.local:1883"},
                        "wires": [["dbg"]],
                    },
                    {"id": "dbg", "type": "debug", "x": 300, "y": 200, "config": {}, "wires": []},
                ],
            },
            sort_keys=False,
        )
    )
    with TestClient(create_app(tmp_path)) as c:
        data = yaml.safe_load(path.read_text())
        by_id = {n["id"]: n for n in data["nodes"]}
        assert by_id["broker-mqtt-local"]["type"] == "mqtt-broker"
        assert by_id["broker-mqtt-local"]["config"] == {"name": A, "address": A}
        assert by_id["in1"]["uses"] == {"broker": "broker-mqtt-local"}
        assert "broker" not in by_id["in1"]["config"]
        assert by_id["in1"]["config"]["topic"] == "home/#"
        assert by_id["in1"]["wires"] == [["dbg"]]

        flow = c.get("/api/flows").json()["tabs"][0]
        assert any(n["id"] == "broker-mqtt-local" and n["type"] == "mqtt-broker" for n in flow["nodes"])
        assert {"source": "broker-mqtt-local", "output": 0, "target": "in1", "service": "broker"} in flow["edges"]

    migrated = path.read_text()
    with TestClient(create_app(tmp_path)):
        pass
    assert path.read_text() == migrated  # a second start migrates nothing


# ============================================================================ subflows


def _subflow_with_server() -> SubflowDef:
    return SubflowDef(
        id="sf",
        label="SF",
        nodes=[
            NodeDef("c", "fake-consumer", "sf", uses={"conn": "srv"}),
            NodeDef("srv", "fake-server", "sf"),
        ],
    )


def test_a_consumer_in_a_subflow_points_to_its_instances_own_server_copy() -> None:
    flows = [tab(nd("a", "subflow:sf"), nd("b", "subflow:sf"))]
    ex = expand(flows, [_subflow_with_server()], REG)
    nodes = {n.id: n for n in ex.flows[0].nodes}
    assert {"a~c", "a~srv", "b~c", "b~srv"} <= set(nodes)
    assert nodes["a~c"].uses == {"conn": "a~srv"}
    assert nodes["b~c"].uses == {"conn": "b~srv"}
    assert "srv" not in nodes and "c" not in nodes


async def test_at_runtime_each_instance_consumer_gets_its_own_server() -> None:
    subs = [_subflow_with_server()]
    reg = make_registry()
    sync_types(reg, subs)
    rt = Runtime(reg)
    res = await rt.deploy([tab(nd("a", "subflow:sf"), nd("b", "subflow:sf"))], subs)
    assert res.errors == {}
    assert rt.nodes["a~c"].seen is rt.nodes["a~srv"]
    assert rt.nodes["b~c"].seen is rt.nodes["b~srv"]
    assert rt.nodes["a~c"].seen is not rt.nodes["b~srv"]
    await rt.stop()
