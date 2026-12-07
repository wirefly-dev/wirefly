"""Tests for the MQTT nodes (wirefly.nodes.mqtt): the MqttBroker server node, MqttIn and MqttOut.

No broker is ever contacted: `aiomqtt.Client` is replaced by `FakeBroker`, an in-memory stand-in that
records subscribe/unsubscribe/publish calls and feeds incoming messages from an asyncio queue.
`RECONNECT_DELAY` is shortened to 0.01 s.

The in/out nodes reach their connection through the service port: `Env.node(..., broker=b)` sets
`node.servers["broker"]` to a started MqttBroker before the node starts, as the runtime does.

Sections follow the checklist in tests/README.md: 1 metadata & schema, 2 config validation (broker and
in/out), 2b what the broker connection is given, 3 happy path per mode, 4 input edge cases,
5 message preservation, 6 errors (incl. no broker), 7 status (incl. the broker's own status),
8 lifecycle, 8b broker node and connection sharing, 9 timing (reconnect/backlog),
10 integration through a real Runtime.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import aiomqtt
import pytest
from pydantic import ValidationError

from wirefly.fields import validate_config
from wirefly.nodes import mqtt as mqtt_mod
from wirefly.nodes.mqtt import (
    BACKLOG,
    BROKERS,
    MqttBroker,
    MqttIn,
    MqttOut,
    check_broker,
)
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()
NO_BROKER_TEXT = "connect an MQTT broker"


# ----------------------------------------------------------------- fake broker


class FakeBroker:
    """In-memory replacement for aiomqtt.Client. Never touches the network."""

    def __init__(self) -> None:
        self.up = True  # when False, every connection attempt fails
        self.error_on_connect: BaseException = aiomqtt.MqttError("connection refused")
        self.endpoints: list[tuple[str, int]] = []  # one entry per Client() constructed
        self.options: list[dict[str, Any]] = []  # the keyword arguments of each Client() constructed
        self.current: FakeClient | None = None  # the session currently connected
        self.subscribed: list[tuple[str, int]] = []
        self.unsubscribed: list[str] = []
        self.published: list[tuple[str, Any, int, bool]] = []
        self.closed = 0  # sessions that were properly exited
        self.on_publish: Callable[[], Any] | None = None  # one-shot hook run after a publish is recorded

    def factory(self, host: str, port: int, **kwargs: Any) -> FakeClient:
        self.endpoints.append((host, port))
        self.options.append(kwargs)
        return FakeClient(self)

    def deliver(self, topic: str, payload: bytes, qos: int = 0, retain: bool = False) -> None:
        """Push an incoming message into the currently connected session."""
        assert self.current is not None, "not connected"
        self.current.inbox.put_nowait(aiomqtt.Message(topic, payload, qos, retain, 1, None))

    def drop(self, exc: BaseException | None = None) -> None:
        """Simulate the connection being lost."""
        assert self.current is not None, "not connected"
        self.current.inbox.put_nowait(exc or aiomqtt.MqttError("connection lost"))


class FakeClient:
    def __init__(self, broker: FakeBroker) -> None:
        self.broker = broker
        self.inbox: asyncio.Queue[aiomqtt.Message | BaseException] = asyncio.Queue()

    async def __aenter__(self) -> FakeClient:
        if not self.broker.up:
            raise self.broker.error_on_connect
        self.broker.current = self
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        self.broker.closed += 1
        if self.broker.current is self:
            self.broker.current = None
        return False

    async def subscribe(self, topic: str, qos: int = 0, *args: Any, **kwargs: Any) -> tuple[int, ...]:
        self.broker.subscribed.append((topic, qos))
        return (0,)

    async def unsubscribe(self, topic: str, *args: Any, **kwargs: Any) -> None:
        self.broker.unsubscribed.append(topic)

    async def publish(self, topic: str, payload: Any = None, qos: int = 0, retain: bool = False, *a: Any, **kw: Any) -> None:
        self.broker.published.append((topic, payload, qos, retain))
        hook, self.broker.on_publish = self.broker.on_publish, None
        if hook is not None:
            await hook()

    @property
    def messages(self):  # noqa: ANN201 - async generator like aiomqtt's
        return self._iter()

    async def _iter(self):  # noqa: ANN202
        while True:
            item = await self.inbox.get()
            if isinstance(item, BaseException):
                raise item
            yield item


# ----------------------------------------------------------------- helpers


class MqttHarness(NodeHarness):
    """NodeHarness that can be stopped once: a test may stop a node itself, teardown stops it again safely."""

    def __init__(self, cls: type, config: dict[str, Any] | None = None, node_id: str = "n1") -> None:
        super().__init__(cls, config, node_id)  # type: ignore[arg-type]
        self.stopped = False

    async def start(self) -> None:
        self.stopped = False
        await super().start()

    async def stop(self) -> None:
        if not self.stopped:
            self.stopped = True
            await super().stop()


class Env:
    def __init__(self, broker: FakeBroker) -> None:
        self.broker = broker
        self.nodes: list[MqttHarness] = []

    def node(
        self,
        cls: type,
        config: dict[str, Any] | None = None,
        node_id: str = "n1",
        broker: MqttHarness | None = None,
    ) -> MqttHarness:
        """A node. `broker` is a started MqttBroker harness: it is wired to the node's service port."""
        h = MqttHarness(cls, config, node_id)
        if broker is not None:
            h.node.servers = {"broker": broker.node}  # set before start, as the runtime does
        self.nodes.append(h)
        return h

    async def broker_up(self, config: dict[str, Any] | None = None, node_id: str = "broker") -> MqttHarness:
        """A started MqttBroker, at b.test:1883 unless `config` says otherwise."""
        h = self.node(MqttBroker, {"address": "b.test:1883", **(config or {})}, node_id=node_id)
        await h.start()
        return h


@pytest.fixture
async def env(monkeypatch):
    broker = FakeBroker()
    monkeypatch.setattr(mqtt_mod.aiomqtt, "Client", broker.factory)
    monkeypatch.setattr(mqtt_mod, "RECONNECT_DELAY", 0.01)
    e = Env(broker)
    yield e
    for h in reversed(e.nodes):  # the nodes using a broker first, the broker last
        await h.stop()


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


async def until(pred: Callable[[], Any], timeout: float = 0.5) -> None:
    """Poll `pred` until true. Returns at once when it already holds; only a broken test waits the full timeout."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.001)


def connected(h: MqttHarness) -> bool:
    return h.status is not None and h.status["color"] == "green"


def track_status(h: MqttHarness) -> list[tuple[str, str]]:
    """Record every (color, text) status the node sets, in order."""
    history: list[tuple[str, str]] = []
    original = h.rt.set_status

    def spy(node_id: str, status: dict[str, str] | None) -> None:
        if status is not None:
            history.append((status["color"], status["text"]))
        original(node_id, status)

    h.rt.set_status = spy  # type: ignore[method-assign]
    return history


def collapse(seq: list) -> list:
    out: list = []
    for item in seq:
        if not out or out[-1] != item:
            out.append(item)
    return out


async def connected_out(env: Env, config: dict[str, Any]) -> MqttHarness:
    """An MqttOut wired to a started broker, once the connection is up."""
    b = await env.broker_up()
    h = env.node(MqttOut, config, broker=b)
    await h.start()
    await until(lambda: connected(h))
    return h


async def offline_out(env: Env, config: dict[str, Any]) -> MqttHarness:
    """An MqttOut whose broker is unreachable: its messages are queued."""
    env.broker.up = False
    b = await env.broker_up()
    h = env.node(MqttOut, config, broker=b)
    await h.start()
    await until(lambda: h.status is not None and h.status["color"] == "red")
    return h


async def feed_in(env: Env, config: dict[str, Any], payload: bytes, topic: str = "home/kitchen/temperature") -> MqttHarness:
    """Start an MqttIn with `config` on a started broker, deliver one message, wait for its outcome."""
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "home/+/temperature", **config}, broker=b)
    await h.start()
    await until(lambda: env.broker.current is not None)
    env.broker.deliver(topic, payload)
    await until(lambda: bool(h.sent) or bool(h.rt.errors))
    return h


def only_sent(h: MqttHarness) -> tuple[int, dict[str, Any]]:
    assert len(h.sent) == 1, h.sent
    return h.sent[0]


# ------------------------------------------------ 1. metadata & schema


def test_mqtt_broker_describe() -> None:
    d = MqttBroker.describe()
    assert (d["type"], d["label"], d["category"]) == ("mqtt-broker", "MQTT broker", "servers")
    assert (d["inputs"], d["outputs"], d["widget"]) == (0, 0, None)
    assert d["provides"] == "mqtt"
    assert d["uses"] is None  # a server uses nothing
    assert d["config"] == MqttBroker.Config.model_json_schema()


def test_mqtt_in_describe() -> None:
    d = MqttIn.describe()
    assert (d["type"], d["label"], d["category"]) == ("mqtt-in", "MQTT in", "network")
    assert (d["inputs"], d["outputs"], d["widget"]) == (0, 1, None)
    assert d["uses"] == {"broker": "mqtt"}
    assert d["provides"] is None
    assert d["config"] == MqttIn.Config.model_json_schema()


def test_mqtt_out_describe() -> None:
    d = MqttOut.describe()
    assert (d["type"], d["label"], d["category"]) == ("mqtt-out", "MQTT out", "network")
    assert (d["inputs"], d["outputs"]) == (1, 0)
    assert d["uses"] == {"broker": "mqtt"}


@pytest.mark.parametrize("cls", [MqttBroker, MqttIn, MqttOut])
def test_every_schema_field_has_a_title_and_a_default(cls) -> None:
    props = cls.Config.model_json_schema()["properties"]
    assert "name" in props
    for field, prop in props.items():
        assert prop.get("title"), f"{field} has no title"
        assert "default" in prop, f"{field} has no default"


def test_broker_address_defaults_to_localhost_and_lists_examples() -> None:
    prop = MqttBroker.Config.model_json_schema()["properties"]["address"]
    assert prop["default"] == "localhost:1883"
    assert prop["examples"] == BROKERS


def test_broker_password_is_a_password_field() -> None:
    prop = MqttBroker.Config.model_json_schema()["properties"]["password"]
    assert prop["format"] == "password"
    assert prop["default"] == ""


@pytest.mark.parametrize("cls", [MqttBroker, MqttIn, MqttOut])
def test_default_config_is_valid(cls) -> None:
    assert cls.Config().name == ""


def test_mqtt_broker_defaults() -> None:
    assert MqttBroker.Config().model_dump() == {
        "name": "",
        "address": "localhost:1883",
        "client_id": "",
        "username": "",
        "password": "",
        "tls": False,
        "keepalive": 60,
    }


def test_mqtt_in_defaults() -> None:
    cfg = MqttIn.Config()
    assert (cfg.topic, cfg.qos, cfg.output) == ("home/+/temperature", 0, "auto")


# ------------------------------------------------ 2. config validation


@pytest.mark.parametrize("value", ["localhost", "localhost:1883", "mosquitto.local:1", "10.0.0.5:65535"])
def test_valid_broker_addresses_are_accepted(value: str) -> None:
    assert check_broker(value) == value


def test_broker_address_is_stripped() -> None:
    assert check_broker("  mosquitto.local:1883 ") == "mosquitto.local:1883"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("", "host:port"),
        (":1883", "host:port"),
        ("host:0", "invalid broker port '0'"),
        ("host:65536", "invalid broker port '65536'"),
        ("host:abc", "invalid broker port 'abc'"),
        ("host:", "invalid broker port ''"),
        ("host:-1", "invalid broker port"),
    ],
)
def test_invalid_broker_addresses_are_rejected(value: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        check_broker(value)


@pytest.mark.parametrize("address", ["localhost:0", "host:70000", "host:x", ":1883"])
def test_broker_config_rejects_bad_addresses(address: str) -> None:
    with pytest.raises(ValidationError):
        MqttBroker.Config(address=address)


@pytest.mark.parametrize("field", ["client_id", "username"])
def test_client_id_and_username_are_limited_to_200_characters(field: str) -> None:
    assert getattr(MqttBroker.Config(**{field: "x" * 200}), field) == "x" * 200
    with pytest.raises(ValidationError):
        MqttBroker.Config(**{field: "x" * 201})


def test_password_is_limited_to_1000_characters() -> None:
    assert len(MqttBroker.Config(password="p" * 1000).password) == 1000
    with pytest.raises(ValidationError):
        MqttBroker.Config(password="p" * 1001)


def test_tls_must_be_a_boolean() -> None:
    assert MqttBroker.Config(tls=True).tls is True
    with pytest.raises(ValidationError):
        MqttBroker.Config(tls=["yes"])


@pytest.mark.parametrize("value", [4, 0, -1, 3601, 99999])
def test_keepalive_out_of_bounds_is_rejected(value: int) -> None:
    with pytest.raises(ValidationError):
        MqttBroker.Config(keepalive=value)


@pytest.mark.parametrize("value", [5, 60, 3600])
def test_keepalive_bounds_are_accepted(value: int) -> None:
    assert MqttBroker.Config(keepalive=value).keepalive == value


@pytest.mark.parametrize("qos", [-1, 3, 1.5])
def test_qos_out_of_bounds_is_rejected(qos) -> None:
    with pytest.raises(ValidationError):
        MqttIn.Config(qos=qos)
    with pytest.raises(ValidationError):
        MqttOut.Config(qos=qos)


@pytest.mark.parametrize("qos", [0, 1, 2])
def test_qos_bounds_are_accepted(qos) -> None:
    assert MqttIn.Config(qos=qos).qos == qos
    assert MqttOut.Config(qos=qos).qos == qos


@pytest.mark.parametrize("mode", ["xml", "AUTO", ""])
def test_unknown_output_mode_is_rejected(mode) -> None:
    with pytest.raises(ValidationError):
        MqttIn.Config(output=mode)


@pytest.mark.parametrize("mode", ["auto", "string", "json", "bytes"])
def test_every_output_mode_is_accepted(mode) -> None:
    assert MqttIn.Config(output=mode).output == mode


def test_retain_must_be_a_boolean() -> None:
    with pytest.raises(ValidationError):
        MqttOut.Config(retain=["yes"])


def test_empty_subscription_topic_is_rejected() -> None:
    with pytest.raises(ValidationError):
        MqttIn.Config(topic="")


def test_empty_broker_address_is_required() -> None:
    # "" was refused before too (no host); the field rule gives the editor the same answer, in words
    assert validate_config(MqttBroker, {"address": ""}) == [{"field": "address", "message": "required"}]


@pytest.mark.parametrize("value", ["${MQTT_BROKER}", "mosquitto.local", "[::1]:1883"])
def test_broker_address_rule_accepts_placeholders_and_ipv6(value: str) -> None:
    assert MqttBroker.Config(address=value).address == value


def test_publish_topic_empty_means_msg_topic() -> None:
    assert MqttOut.Config().topic == ""
    assert MqttOut.Config(topic="").topic == ""


def test_topic_hints_reach_the_schema() -> None:
    props_in = MqttIn.Config.model_json_schema()["properties"]["topic"]
    props_out = MqttOut.Config.model_json_schema()["properties"]["topic"]
    assert props_in["x-hint"] == "Filter: + for one level, # for the rest, e.g. home/+/temperature"
    assert props_out["x-hint"] == "No + or # (wildcards are for subscriptions). Empty: the topic of msg.topic"
    assert "x-check" not in props_in and "x-check" not in props_out  # hints only: no rule to refuse a value


@pytest.mark.parametrize("cls", [MqttIn, MqttOut])
def test_legacy_broker_setting_is_ignored_not_an_error(cls) -> None:
    # flows saved before the broker node existed still carry `broker`: it is not a field any more
    assert "broker" not in cls.Config.model_json_schema()["properties"]
    cfg = cls.Config.model_validate({"broker": "localhost:abc", "topic": "a/b"})
    assert "broker" not in cfg.model_dump()


# ------------------------------------------------ 2b. what the broker connection is given


async def test_broker_connects_to_the_host_and_port_of_its_address(env: Env) -> None:
    b = await env.broker_up({"address": "mq.test:8883"})
    conn = b.node.connection
    assert conn is not None
    assert (conn.address, conn.host, conn.port) == ("mq.test:8883", "mq.test", 8883)
    await until(lambda: env.broker.endpoints)
    assert env.broker.endpoints == [("mq.test", 8883)]


async def test_address_without_port_means_1883(env: Env) -> None:
    b = await env.broker_up({"address": "mq.test"})
    assert (b.node.connection.host, b.node.connection.port) == ("mq.test", 1883)


async def test_empty_options_are_given_to_the_client_as_none(env: Env) -> None:
    b = await env.broker_up({"address": "mq.test:1883", "client_id": "", "username": "", "password": ""})
    assert b.node.connection.client_options == {
        "identifier": None,
        "username": None,
        "password": None,
        "tls_params": None,
        "keepalive": 60,
    }


async def test_client_options_are_passed_to_the_client(env: Env) -> None:
    b = await env.broker_up(
        {"address": "mq.test:8883", "client_id": "bn-1", "username": "alice", "password": "s3cret", "tls": True, "keepalive": 30}
    )
    opts = b.node.connection.client_options
    assert (opts["identifier"], opts["username"], opts["password"], opts["keepalive"]) == ("bn-1", "alice", "s3cret", 30)
    assert isinstance(opts["tls_params"], aiomqtt.TLSParameters)
    await until(lambda: env.broker.options)
    sent = env.broker.options[0]
    assert (sent["identifier"], sent["username"], sent["password"], sent["keepalive"]) == ("bn-1", "alice", "s3cret", 30)
    assert isinstance(sent["tls_params"], aiomqtt.TLSParameters)


async def test_tls_off_gives_no_tls_parameters(env: Env) -> None:
    b = await env.broker_up({"tls": False})
    assert b.node.connection.client_options["tls_params"] is None


# ------------------------------------------------ 3. happy path, every mode


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b'{"t": 21.5}', {"t": 21.5}),
        (b"21.5", 21.5),
        (b"true", True),
        (b'"quoted"', "quoted"),
        (b"[1, 2]", [1, 2]),
        (b"plain text", "plain text"),
        (b"", ""),  # empty payload (e.g. clearing a retained message) stays an empty string
    ],
)
async def test_auto_mode_parses_json_and_falls_back_to_text(env: Env, raw: bytes, expected: Any) -> None:
    h = await feed_in(env, {"output": "auto"}, raw)
    out, msg = only_sent(h)
    assert out == 0
    assert msg["payload"] == expected


async def test_auto_mode_keeps_non_utf8_payloads_as_bytes(env: Env) -> None:
    h = await feed_in(env, {"output": "auto"}, b"\xff\xfe\x00")
    assert only_sent(h)[1]["payload"] == b"\xff\xfe\x00"


async def test_string_mode_never_parses_json(env: Env) -> None:
    h = await feed_in(env, {"output": "string"}, b'{"t": 1}')
    assert only_sent(h)[1]["payload"] == '{"t": 1}'


async def test_string_mode_decodes_unicode(env: Env) -> None:
    h = await feed_in(env, {"output": "string"}, "température 21°C ☃".encode())
    assert only_sent(h)[1]["payload"] == "température 21°C ☃"


async def test_bytes_mode_returns_raw_bytes_even_for_json(env: Env) -> None:
    h = await feed_in(env, {"output": "bytes"}, b'{"t": 1}')
    assert only_sent(h)[1]["payload"] == b'{"t": 1}'


async def test_json_mode_parses_valid_json(env: Env) -> None:
    h = await feed_in(env, {"output": "json"}, b'{"t": [1, 2]}')
    assert only_sent(h)[1]["payload"] == {"t": [1, 2]}


async def test_json_mode_with_invalid_json_reports_error_and_sends_nothing(env: Env) -> None:
    h = await feed_in(env, {"output": "json"}, b"{not json")
    assert h.sent == []
    assert len(h.rt.errors) == 1
    _, exc, msg = h.rt.errors[0]
    assert isinstance(exc, ValueError)
    assert msg is None


async def test_json_mode_rejects_non_utf8_payload(env: Env) -> None:
    h = await feed_in(env, {"output": "json"}, b"\xff\xfe\x00")
    assert h.sent == []
    assert len(h.rt.errors) == 1


async def test_auto_mode_is_the_default_output(env: Env) -> None:
    h = await feed_in(env, {}, b"42")
    assert only_sent(h)[1]["payload"] == 42


# ------------------------------------------------ 3b. subscriptions & wildcard matching


@pytest.mark.parametrize(
    ("filter_", "topic", "sentinel", "delivered"),
    [
        ("home/+/temperature", "home/kitchen/temperature", "home/a/temperature", True),
        ("home/+/temperature", "home/a/b/temperature", "home/a/temperature", False),
        ("home/+/temperature", "home/kitchen/humidity", "home/a/temperature", False),
        ("home/#", "home/kitchen/temperature", "home/a", True),
        ("home/#", "home", "home/a", True),
        ("home/#", "office/x", "home/a", False),
        ("#", "anything/at/all", "x", True),
        ("sensor/1", "sensor/1", "sensor/1", True),
        ("sensor/1", "sensor/10", "sensor/1", False),
        ("sensor/+", "sensor", "sensor/1", False),
    ],
)
async def test_topic_filter_matching(env: Env, filter_, topic, sentinel, delivered) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": filter_}, broker=b)
    await h.start()
    await until(lambda: env.broker.current is not None)
    # The probe and a sentinel that is known to match are delivered back to back. Messages are
    # handled in order, so when the sentinel arrives the probe has already been handled (or dropped).
    env.broker.deliver(topic, b"probe")
    env.broker.deliver(sentinel, b"sentinel")
    await until(lambda: any(m["payload"] == "sentinel" for _, m in h.sent))
    got = [m["payload"] for _, m in h.sent]
    assert got == (["probe", "sentinel"] if delivered else ["sentinel"])


async def test_subscribes_with_configured_topic_and_qos(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b", "qos": 2}, broker=b)
    await h.start()
    await until(lambda: env.broker.subscribed)
    assert env.broker.subscribed == [("a/b", 2)]


async def test_subscriptions_are_restored_after_reconnect(env: Env) -> None:
    env.broker.up = False
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b"}, broker=b)
    await h.start()
    await until(lambda: h.status is not None and h.status["color"] == "red")
    assert env.broker.subscribed == []
    env.broker.up = True
    await until(lambda: env.broker.subscribed == [("a/b", 0)])
    await until(lambda: env.broker.current is not None)
    env.broker.deliver("a/b", b"after reconnect")
    await until(lambda: h.sent)
    assert only_sent(h)[1]["payload"] == "after reconnect"


async def test_incoming_message_carries_topic_qos_retain_and_msgid(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "home/+/temperature"}, broker=b)
    await h.start()
    await until(lambda: env.broker.current is not None)
    env.broker.deliver("home/hall/temperature", b"19", qos=1, retain=True)
    await until(lambda: h.sent)
    out, msg = only_sent(h)
    assert out == 0
    assert msg["topic"] == "home/hall/temperature"
    assert msg["qos"] == 1
    assert msg["retain"] is True
    assert len(msg["_msgid"]) == 8


# ------------------------------------------------ 4. input edge cases (outgoing side)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"a": 1, "b": [1, 2]}, '{"a": 1, "b": [1, 2]}'),
        ([1, "x", None], '[1, "x", null]'),
        ({"nested": {"deep": [True, None]}}, '{"nested": {"deep": [true, null]}}'),
        (b"\x00\x01\xff", b"\x00\x01\xff"),
        ("hello", "hello"),
        (42, 42),
        (21.5, 21.5),
        (None, None),
    ],
)
async def test_payload_encoding(env: Env, payload: Any, expected: Any) -> None:
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": payload})
    assert env.broker.published == [("out/x", expected, 0, False)]


async def test_dict_and_list_payloads_are_json_text(env: Env) -> None:
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": {"a": "x"}})
    (_, data, _, _) = env.broker.published[0]
    assert isinstance(data, str)
    assert json.loads(data) == {"a": "x"}


async def test_unicode_text_and_json_round_trip(env: Env) -> None:
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": "température ☃"})
    await h.input({"payload": {"city": "Zürich"}})
    text, dict_json = (p[1] for p in env.broker.published)
    assert text == "température ☃"
    assert json.loads(dict_json) == {"city": "Zürich"}


async def test_dict_containing_bytes_is_published_as_valid_json(env: Env) -> None:
    # used to raise TypeError (found by the fuzzer); bytes become text, or base64 if not UTF-8
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": {"raw": b"\xff\x00", "text": b"hi", "nan": float("nan")}})
    [(topic, data, _, _)] = env.broker.published
    assert json.loads(data) == {"raw": "/wA=", "text": "hi", "nan": None}


async def test_bool_payload_is_published_as_json_true(env: Env) -> None:
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": True})
    assert env.broker.published == [("out/x", "true", 0, False)]


# ------------------------------------------------ 5. message preservation


async def test_config_topic_wins_over_msg_topic(env: Env) -> None:
    h = await connected_out(env, {"topic": "a/b"})
    await h.input({"topic": "c/d", "payload": "x"})
    assert env.broker.published[0][0] == "a/b"


async def test_msg_topic_is_used_when_config_topic_is_empty(env: Env) -> None:
    h = await connected_out(env, {})
    await h.input({"topic": "sensors/x", "payload": "x"})
    assert env.broker.published[0][0] == "sensors/x"


async def test_qos_and_retain_come_from_config(env: Env) -> None:
    h = await connected_out(env, {"topic": "t", "qos": 2, "retain": True})
    await h.input({"payload": "x"})
    assert env.broker.published == [("t", "x", 2, True)]


async def test_out_node_sends_nothing_and_leaves_the_message_untouched(env: Env) -> None:
    h = await connected_out(env, {"topic": "t"})
    msg = {"_msgid": "m1", "topic": "x", "payload": {"a": 1}, "extra": "keep"}
    before = dict(msg)
    await h.input(msg)
    assert h.sent == []
    assert msg == before


# ------------------------------------------------ 6. errors


async def test_missing_topic_raises_clear_error(env: Env) -> None:
    h = await connected_out(env, {})
    with pytest.raises(ValueError, match="no topic: set it in the node or in msg.topic"):
        await h.input({"payload": "x"})
    assert env.broker.published == []


async def test_empty_msg_topic_counts_as_missing(env: Env) -> None:
    h = await connected_out(env, {})
    with pytest.raises(ValueError, match="no topic"):
        await h.input({"topic": "", "payload": "x"})
    with pytest.raises(ValueError, match="no topic"):
        await h.input({"topic": None, "payload": "x"})


async def test_invalid_json_on_incoming_is_reported_not_emitted(env: Env) -> None:
    h = await feed_in(env, {"output": "json"}, b"<xml/>")
    assert h.sent == []
    assert isinstance(h.rt.errors[0][1], ValueError)


async def test_mqtt_in_without_a_broker_says_so_and_subscribes_to_nothing(env: Env) -> None:
    h = env.node(MqttIn, {"topic": "a/b"})  # no broker wired
    await h.start()
    assert h.status == {"color": "red", "text": NO_BROKER_TEXT}
    assert env.broker.endpoints == []
    assert env.broker.subscribed == []
    await h.stop()  # stopping such a node is fine


async def test_mqtt_out_without_a_broker_fails_every_message(env: Env) -> None:
    h = env.node(MqttOut, {"topic": "t"})  # no broker wired
    await h.start()
    assert h.status == {"color": "red", "text": NO_BROKER_TEXT}
    for _ in range(2):
        with pytest.raises(RuntimeError, match="connect an MQTT broker"):
            await h.input({"payload": "x"})
    assert h.sent == []
    assert env.broker.published == []
    assert env.broker.endpoints == []


async def test_broker_that_is_not_running_counts_as_no_broker(env: Env) -> None:
    b = env.node(MqttBroker, {"address": "b.test:1883"}, node_id="b")  # never started: no connection
    h = env.node(MqttOut, {"topic": "t"}, broker=b)
    await h.start()
    assert h.status == {"color": "red", "text": NO_BROKER_TEXT}
    with pytest.raises(RuntimeError, match="connect an MQTT broker"):
        await h.input({"payload": "x"})


# ------------------------------------------------ 7. status


async def test_mqtt_in_status_follows_the_connection_lifecycle(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b"}, broker=b)
    history = track_status(h)
    await h.start()
    await until(lambda: history and history[-1] == ("green", "connected"))
    env.broker.drop()
    await until(lambda: ("red", "disconnected") in history)
    await until(lambda: history[-1] == ("green", "connected"))
    assert collapse(history) == [
        ("yellow", "connecting…"),
        ("green", "connected"),
        ("red", "disconnected"),
        ("yellow", "connecting…"),
        ("green", "connected"),
    ]


@pytest.mark.parametrize(
    "error",
    [aiomqtt.MqttError("connection refused"), OSError("No route to host")],
    ids=["mqtt-error", "os-error"],
)
async def test_unreachable_broker_shows_red_and_keeps_retrying(env: Env, error: BaseException) -> None:
    env.broker.up = False
    env.broker.error_on_connect = error
    b = await env.broker_up()
    h = env.node(MqttIn, broker=b)
    history = track_status(h)
    await h.start()
    await until(lambda: len(env.broker.endpoints) >= 3)
    assert ("red", "disconnected") in history
    assert all(color != "green" for color, _ in history)
    assert env.broker.subscribed == []


async def test_mqtt_out_status_is_green_when_sent(env: Env) -> None:
    h = await connected_out(env, {"topic": "t"})
    await h.input({"payload": "hello"})
    assert h.status == {"color": "green", "text": "sent hello"}


async def test_mqtt_out_status_truncates_long_payloads(env: Env) -> None:
    h = await connected_out(env, {"topic": "t"})
    await h.input({"payload": "x" * 100})
    assert h.status == {"color": "green", "text": "sent " + "x" * 24}


async def test_mqtt_out_status_shows_queue_size_while_disconnected(env: Env) -> None:
    h = await offline_out(env, {"topic": "t"})
    await h.input({"payload": "a"})
    assert h.status == {"color": "red", "text": "disconnected — 1 queued"}
    await h.input({"payload": "b"})
    assert h.status == {"color": "red", "text": "disconnected — 2 queued"}


async def test_mqtt_out_status_mirrors_the_broker_connection(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttOut, {"topic": "t"}, broker=b)
    history = track_status(h)
    await h.start()
    await until(lambda: connected(h))
    env.broker.drop()
    await until(lambda: ("red", "disconnected") in history)
    await until(lambda: connected(h))
    assert collapse(history) == [
        ("yellow", "connecting…"),
        ("green", "connected"),
        ("red", "disconnected"),
        ("yellow", "connecting…"),
        ("green", "connected"),
    ]


# ------------------------------------------------ 7b. status of the broker node itself


async def test_broker_status_is_yellow_while_connecting_then_green(env: Env) -> None:
    b = env.node(MqttBroker, {"address": "b.test:1883"}, node_id="b")
    history = track_status(b)
    await b.start()
    await until(lambda: connected(b))
    assert collapse(history) == [("yellow", "connecting…"), ("green", "connected")]
    assert b.status == {"color": "green", "text": "connected"}


async def test_broker_status_turns_red_on_connection_loss_and_back_to_green(env: Env) -> None:
    b = await env.broker_up()
    history = track_status(b)
    await until(lambda: connected(b))
    env.broker.drop()
    await until(lambda: ("red", "disconnected") in history)
    await until(lambda: connected(b))
    assert collapse(history) == [
        ("yellow", "connecting…"),
        ("green", "connected"),
        ("red", "disconnected"),
        ("yellow", "connecting…"),
        ("green", "connected"),
    ]


@pytest.mark.parametrize(
    "error",
    [aiomqtt.MqttError("connection refused"), OSError("No route to host")],
    ids=["mqtt-error", "os-error"],
)
async def test_unreachable_broker_node_is_red_and_keeps_retrying(env: Env, error: BaseException) -> None:
    env.broker.up = False
    env.broker.error_on_connect = error
    b = env.node(MqttBroker, {"address": "b.test:1883"}, node_id="b")
    history = track_status(b)
    await b.start()
    await until(lambda: len(env.broker.endpoints) >= 3)
    assert ("red", "disconnected") in history
    assert all(color != "green" for color, _ in history)
    assert b.node.connection.connected is False


# ------------------------------------------------ 8. lifecycle


async def test_unsubscribes_from_topic_on_stop(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b"}, broker=b)
    await h.start()
    await until(lambda: env.broker.subscribed)
    await h.stop()
    assert env.broker.unsubscribed == ["a/b"]
    assert env.broker.current is not None  # the broker node still owns the session


async def test_shared_topic_is_unsubscribed_only_when_last_listener_stops(env: Env) -> None:
    b = await env.broker_up()
    a = env.node(MqttIn, {"topic": "a/b"}, broker=b, node_id="a")
    c = env.node(MqttIn, {"topic": "a/b"}, broker=b, node_id="c")
    await a.start()
    await c.start()
    await until(lambda: len(env.broker.subscribed) >= 1)
    await a.stop()
    assert env.broker.unsubscribed == []
    await c.stop()
    assert env.broker.unsubscribed == ["a/b"]


async def test_stopped_node_gets_no_more_status_updates(env: Env) -> None:
    b = await env.broker_up()
    a = env.node(MqttIn, {"topic": "a/b"}, broker=b, node_id="a")
    c = env.node(MqttIn, {"topic": "a/b"}, broker=b, node_id="c")
    a_history = track_status(a)
    c_history = track_status(c)
    await a.start()
    await c.start()
    await until(lambda: ("green", "connected") in c_history)
    await a.stop()
    seen = len(a_history)
    env.broker.drop()  # c sees the loss, a (stopped) must not
    await until(lambda: ("red", "disconnected") in c_history)
    assert len(a_history) == seen


async def test_start_stop_start_resubscribes_and_works(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b"}, broker=b)
    await h.start()
    await until(lambda: env.broker.subscribed)
    await h.stop()
    await h.start()
    await until(lambda: len(env.broker.subscribed) == 2)
    await until(lambda: env.broker.current is not None)
    env.broker.deliver("a/b", b"again")
    await until(lambda: h.sent)
    assert only_sent(h)[1]["payload"] == "again"


async def test_no_message_is_emitted_after_stop(env: Env) -> None:
    b = await env.broker_up()
    h = env.node(MqttIn, {"topic": "a/b"}, broker=b)
    await h.start()
    await until(lambda: env.broker.current is not None)
    session = env.broker.current
    await h.stop()
    session.inbox.put_nowait(aiomqtt.Message("a/b", b"late", 0, False, 1, None))
    await asyncio.sleep(0.02)  # give any stray task a chance to run
    assert h.sent == []


async def test_stop_detaches_the_node_from_the_broker_connection(env: Env) -> None:
    h = await connected_out(env, {"topic": "t"})
    conn = h.node._conn
    assert conn is not None
    await h.stop()
    assert h.node._conn is None
    assert h.node._on_conn_status not in conn.status_listeners


async def test_start_stop_start_for_mqtt_out_reconnects_through_the_broker(env: Env) -> None:
    h = await connected_out(env, {"topic": "t"})
    await h.stop()
    await h.start()
    await until(lambda: connected(h))
    await h.input({"payload": "again"})
    assert env.broker.published == [("t", "again", 0, False)]
    assert env.broker.endpoints == [("b.test", 1883)]  # the broker node kept its connection


# ------------------------------------------------ 8b. broker node and connection sharing


async def test_nodes_on_the_same_broker_share_one_connection(env: Env) -> None:
    b = await env.broker_up({"address": "b.test:1883"})
    a = env.node(MqttIn, {"topic": "x/#"}, broker=b, node_id="a")
    o = env.node(MqttOut, {"topic": "y"}, broker=b, node_id="o")
    await a.start()
    await o.start()
    await until(lambda: connected(a) and connected(o))
    assert env.broker.endpoints == [("b.test", 1883)]
    assert a.node._conn is o.node._conn is b.node.connection


async def test_different_brokers_get_separate_connections(env: Env) -> None:
    b1 = await env.broker_up({"address": "one.test:1883"}, node_id="b1")
    b2 = await env.broker_up({"address": "two.test:1884"}, node_id="b2")
    a = env.node(MqttIn, {"topic": "x"}, broker=b1, node_id="a")
    o = env.node(MqttOut, {"topic": "y"}, broker=b2, node_id="o")
    await a.start()
    await o.start()
    await until(lambda: len(env.broker.endpoints) == 2)
    assert sorted(env.broker.endpoints) == [("one.test", 1883), ("two.test", 1884)]
    assert a.node._conn is not o.node._conn


async def test_shared_connection_routes_each_message_to_its_listener(env: Env) -> None:
    b = await env.broker_up()
    a = env.node(MqttIn, {"topic": "room/a/#"}, broker=b, node_id="a")
    c = env.node(MqttIn, {"topic": "room/b/#"}, broker=b, node_id="c")
    await a.start()
    await c.start()
    await until(lambda: len(env.broker.subscribed) == 2)
    env.broker.deliver("room/a/temp", b"one")
    env.broker.deliver("room/b/temp", b"two")
    await until(lambda: a.sent and c.sent)
    assert [m["payload"] for _, m in a.sent] == ["one"]
    assert [m["payload"] for _, m in c.sent] == ["two"]


async def test_connection_outlives_its_nodes_and_closes_with_the_broker_node(env: Env) -> None:
    b = await env.broker_up()
    a = env.node(MqttIn, {"topic": "x/#"}, broker=b, node_id="a")
    o = env.node(MqttOut, {"topic": "y"}, broker=b, node_id="o")
    await a.start()
    await o.start()
    await until(lambda: connected(a))
    await a.stop()
    await o.stop()
    assert env.broker.closed == 0
    assert env.broker.current is not None
    await b.stop()
    assert env.broker.closed == 1
    assert env.broker.current is None
    assert b.node.connection is None


# ------------------------------------------------ 9. timing: reconnect & backlog


async def test_messages_queued_while_disconnected_are_flushed_in_order(env: Env) -> None:
    h = await offline_out(env, {"topic": "out/x"})
    for i in range(3):
        await h.input({"payload": f"m{i}"})
    assert h.status == {"color": "red", "text": "disconnected — 3 queued"}
    assert env.broker.published == []
    env.broker.up = True
    await until(lambda: len(env.broker.published) == 3)
    assert [p[1] for p in env.broker.published] == ["m0", "m1", "m2"]
    await until(lambda: connected(h))


async def test_backlog_keeps_only_the_newest_messages_up_to_its_maximum(env: Env) -> None:
    h = await offline_out(env, {"topic": "out/x"})
    total = BACKLOG + 25
    for i in range(total):
        await h.input({"payload": f"m{i}"})
    assert h.status == {"color": "red", "text": f"disconnected — {BACKLOG} queued"}
    env.broker.up = True
    await until(lambda: len(env.broker.published) == BACKLOG)
    assert [p[1] for p in env.broker.published] == [f"m{i}" for i in range(total - BACKLOG, total)]


async def test_new_message_during_flush_keeps_order(env: Env) -> None:
    h = await offline_out(env, {"topic": "out/x"})
    await h.input({"payload": "m0"})
    await h.input({"payload": "m1"})

    async def live_message() -> None:  # runs inside the first flushed publish
        await h.input({"payload": "live"})

    env.broker.on_publish = live_message
    env.broker.up = True
    await until(lambda: len(env.broker.published) == 3)
    assert [p[1] for p in env.broker.published] == ["m0", "m1", "live"]


async def test_publish_while_connected_is_sent_immediately(env: Env) -> None:
    h = await connected_out(env, {"topic": "out/x"})
    await h.input({"payload": "now"})
    assert env.broker.published == [("out/x", "now", 0, False)]


# ------------------------------------------------ 10. integration (real Runtime)


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, uses: dict[str, str] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [], uses=uses or {})


def broker_nd(id: str = "b", **config: Any) -> NodeDef:
    return nd(id, "mqtt-broker", **{"address": "b.test:1883", **config})


def debug_entries(rt: Runtime) -> list[dict[str, Any]]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


async def test_mqtt_in_through_wires_reaches_debug_node(env: Env, rt: Runtime) -> None:
    await rt.deploy(
        flow(
            broker_nd("b"),
            nd("in", "mqtt-in", [["dbg"]], uses={"broker": "b"}, topic="home/#", output="json"),
            nd("dbg", "debug"),
        )
    )
    await until(lambda: rt.statuses.get("in", {}).get("color") == "green")
    env.broker.deliver("home/kitchen/temp", b'{"t": 21}')
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert entry["value"]["payload"] == {"t": 21}
    assert entry["topic"] == "home/kitchen/temp"


async def test_injected_message_is_published_by_mqtt_out(env: Env, rt: Runtime) -> None:
    await rt.deploy(
        flow(
            broker_nd("b"),
            nd("inj", "inject", [["out"]], payload='{"on": true}'),
            nd("out", "mqtt-out", uses={"broker": "b"}, topic="home/lamp", qos=1, retain=True),
        )
    )
    await until(lambda: rt.statuses.get("out", {}).get("color") == "green")
    rt.inject("inj")
    await until(lambda: env.broker.published)
    assert env.broker.published == [("home/lamp", '{"on": true}', 1, True)]


async def test_runtime_gives_the_out_node_the_broker_node_instance(env: Env, rt: Runtime) -> None:
    await rt.deploy(flow(broker_nd("b"), nd("out", "mqtt-out", uses={"broker": "b"}, topic="t")))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "green")
    assert rt.nodes["out"].servers["broker"] is rt.nodes["b"]
    assert isinstance(rt.nodes["b"], MqttBroker)


async def test_runtime_shares_one_connection_and_releases_it_on_stop(env: Env, rt: Runtime) -> None:
    await rt.deploy(
        flow(
            broker_nd("b"),
            nd("in", "mqtt-in", uses={"broker": "b"}, topic="x/#"),
            nd("out", "mqtt-out", uses={"broker": "b"}, topic="y"),
        )
    )
    await until(lambda: rt.statuses.get("in", {}).get("color") == "green" and rt.statuses.get("out", {}).get("color") == "green")
    assert env.broker.endpoints == [("b.test", 1883)]
    await rt.stop()
    assert env.broker.closed == 1
    assert rt.nodes == {}


async def test_removing_mqtt_in_unsubscribes_and_keeps_the_broker(env: Env, rt: Runtime) -> None:
    base = [broker_nd("b"), nd("in", "mqtt-in", uses={"broker": "b"}, topic="home/#")]
    await rt.deploy(flow(*base))
    await until(lambda: env.broker.subscribed)
    broker = rt.nodes["b"]
    res = await rt.deploy(flow(broker_nd("b")))
    assert res.stopped == 1  # only the in node: the broker did not change
    assert env.broker.unsubscribed == ["home/#"]
    assert "in" not in rt.statuses
    assert rt.nodes["b"] is broker
    assert env.broker.current is not None


async def test_changing_the_broker_restarts_its_users_but_an_unrelated_change_does_not(env: Env, rt: Runtime) -> None:
    def users(**broker_config: Any) -> list[NodeDef]:
        return [
            broker_nd("b", **broker_config),
            nd("in", "mqtt-in", uses={"broker": "b"}, topic="a/#"),
            nd("out", "mqtt-out", uses={"broker": "b"}, topic="t"),
        ]

    await rt.deploy(flow(*users()))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "green")
    old = (rt.nodes["b"], rt.nodes["in"], rt.nodes["out"])

    # an unrelated node appears in the same tab: nothing that exists is restarted
    res = await rt.deploy(flow(*users(), nd("dbg", "debug")))
    assert res.stopped == 0
    assert (rt.nodes["b"], rt.nodes["in"], rt.nodes["out"]) == old
    dbg = rt.nodes["dbg"]

    # the broker's own settings change: the broker and its two users restart, the debug node does not
    res = await rt.deploy(flow(*users(keepalive=30), nd("dbg", "debug")))
    assert res.stopped == 3
    assert rt.nodes["b"] is not old[0]
    assert rt.nodes["in"] is not old[1]
    assert rt.nodes["out"] is not old[2]
    assert rt.nodes["dbg"] is dbg
    assert rt.nodes["out"].servers["broker"] is rt.nodes["b"]
    assert rt.nodes["b"].connection is not None
    assert rt.nodes["b"].connection.client_options["keepalive"] == 30
    await until(lambda: rt.statuses.get("out", {}).get("color") == "green")


async def test_unreachable_broker_is_shown_in_runtime_status(env: Env, rt: Runtime) -> None:
    env.broker.up = False
    await rt.deploy(flow(broker_nd("b", address="down.test:1883"), nd("out", "mqtt-out", uses={"broker": "b"}, topic="t")))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "red")
    assert rt.statuses["out"]["text"] == "disconnected"


async def test_out_node_without_a_service_wire_says_no_broker(env: Env, rt: Runtime) -> None:
    await rt.deploy(flow(nd("out", "mqtt-out", topic="t")))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "red")
    assert rt.statuses["out"]["text"] == NO_BROKER_TEXT
    assert env.broker.endpoints == []


async def test_legacy_broker_setting_alone_connects_to_nothing(env: Env, rt: Runtime) -> None:
    # a flow saved before service wires: the old `broker` key is ignored at runtime
    await rt.deploy(flow(nd("out", "mqtt-out", broker="b.test:1883", topic="t")))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "red")
    assert rt.statuses["out"]["text"] == NO_BROKER_TEXT
    assert env.broker.endpoints == []


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [(None, ("fallback.test", 1884)), ("from-env.test:1885", ("from-env.test", 1885))],
    ids=["default", "from-environment"],
)
async def test_broker_address_placeholder_is_expanded_before_the_node_starts(
    env: Env, rt: Runtime, monkeypatch: pytest.MonkeyPatch, env_value: str | None, expected: tuple[str, int]
) -> None:
    if env_value is None:
        monkeypatch.delenv("MQTT_TEST_BROKER", raising=False)
    else:
        monkeypatch.setenv("MQTT_TEST_BROKER", env_value)
    placeholder = "${MQTT_TEST_BROKER:-fallback.test:1884}"
    await rt.deploy(flow(broker_nd("b", address=placeholder), nd("out", "mqtt-out", uses={"broker": "b"}, topic="t")))
    await until(lambda: rt.statuses.get("out", {}).get("color") == "green")
    assert env.broker.endpoints == [expected]
    assert rt.nodes["b"].config.address == f"{expected[0]}:{expected[1]}"
    assert rt.defs["b"].config["address"] == placeholder  # the saved flow keeps the placeholder


# ------------------------------------------------ review regressions: IPv6 brokers


@pytest.mark.parametrize(
    ("address", "host", "port"),
    [
        ("localhost", "localhost", 1883),
        ("mqtt.local:8883", "mqtt.local", 8883),
        ("[::1]:1883", "::1", 1883),
        ("[fe80::1]", "fe80::1", 1883),
        ("  [2001:db8::5]:8883 ", "2001:db8::5", 8883),
    ],
)
def test_broker_addresses_including_ipv6(address, host, port):
    from wirefly.nodes.mqtt import BrokerConnection, check_broker

    check_broker(address)
    conn = BrokerConnection(address)
    assert (conn.host, conn.port) == (host, port)


@pytest.mark.parametrize("address", ["::1", "fe80::1", "[::1", "[]:1883", "[::1]1883", "[::1]:0", "[::1]:x"])
def test_bare_or_malformed_ipv6_is_rejected_with_a_hint(address):
    from wirefly.nodes.mqtt import check_broker

    with pytest.raises(ValueError):
        check_broker(address)
