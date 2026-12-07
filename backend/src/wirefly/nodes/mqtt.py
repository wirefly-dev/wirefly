"""MQTT: the broker server node (one auto-reconnecting connection) and the in/out nodes wired to it."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import Callable
from typing import Any, Literal

import aiomqtt
from pydantic import field_validator

from ..jsonutil import dumps
from ..node import Field, Msg, Node, SendFn, Server

log = logging.getLogger("wirefly.mqtt")

RECONNECT_DELAY = 5.0
BACKLOG = 100  # messages kept while the broker is unreachable
BROKERS = ["mosquitto.local:1883", "localhost:1883", "hivemq.cloud:8883"]

Listener = Callable[[aiomqtt.Message], None]
StatusFn = Callable[[bool, str], None]


def split_address(value: str) -> tuple[str, int | None]:
    """'host', 'host:port' or '[ipv6]:port' → (host, port or None). Raises ValueError with a clear message."""
    text = value.strip()
    if text.startswith("["):
        host, sep, rest = text[1:].partition("]")
        if not sep or not host or (rest and not rest.startswith(":")):
            raise ValueError("an IPv6 broker is written [address]:port, e.g. [::1]:1883")
        port = rest[1:]
    elif text.count(":") > 1:
        raise ValueError("an IPv6 broker is written [address]:port, e.g. [::1]:1883")
    else:
        host, _, port = text.partition(":")
        if ":" in text and not port:
            raise ValueError("invalid broker port '' (expected 1-65535)")
    if not host:
        raise ValueError("broker must look like host:port")
    if port:
        if not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError(f"invalid broker port {port!r} (expected 1-65535)")
        return host, int(port)
    return host, None


def check_broker(value: str) -> str:
    """'host:port' (port optional, 1-65535); IPv6 as '[address]:port'."""
    split_address(value)
    return value.strip()


class BrokerConnection:
    """One connection to a broker, shared by every MQTT node wired to its broker node."""

    def __init__(
        self,
        address: str,
        client_id: str = "",
        username: str = "",
        password: str = "",
        tls: bool = False,
        keepalive: int = 60,
    ) -> None:
        host, port = split_address(address)
        self.address = address
        self.host = host
        self.port = port or 1883
        self.client_options: dict[str, Any] = {
            "identifier": client_id or None,
            "username": username or None,
            "password": password or None,
            "tls_params": aiomqtt.TLSParameters() if tls else None,
            "keepalive": keepalive,
        }
        self.client: aiomqtt.Client | None = None
        self.subs: dict[Listener, tuple[str, int]] = {}
        self.status_listeners: set[StatusFn] = set()
        self.connected = False
        self.backlog: deque[tuple[str, Any, int, bool]] = deque(maxlen=BACKLOG)
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def _set_status(self, connected: bool, text: str) -> None:
        self.connected = connected
        for fn in list(self.status_listeners):
            fn(connected, text)

    async def _loop(self) -> None:
        while True:
            try:
                self._set_status(False, "connecting…")
                async with aiomqtt.Client(self.host, self.port, timeout=10, **self.client_options) as client:
                    try:
                        done: set[tuple[str, int]] = set()
                        for sub in set(self.subs.values()):
                            await client.subscribe(sub[0], qos=sub[1])
                            done.add(sub)
                        # flush what was published while disconnected, in order; new publishes
                        # keep queuing behind it until self.client is set below
                        while self.backlog:
                            topic, payload, qos, retain = self.backlog[0]
                            await client.publish(topic, payload, qos=qos, retain=retain)
                            self.backlog.popleft()
                        self.client = client
                        for sub in set(self.subs.values()) - done:  # added while we were connecting
                            await client.subscribe(sub[0], qos=sub[1])
                        self._set_status(True, "connected")
                        async for message in client.messages:
                            for listener, (topic, _) in list(self.subs.items()):
                                if message.topic.matches(topic):
                                    try:
                                        listener(message)
                                    except Exception:  # noqa: BLE001 - one bad listener must not drop the connection
                                        log.exception("MQTT listener failed on %s", message.topic)
                    finally:
                        self.client = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - aiomqtt raises MqttError, OSError…
                log.info("broker %s: %s", self.address, exc)
            self._set_status(False, "disconnected")
            await asyncio.sleep(RECONNECT_DELAY)

    async def subscribe(self, topic: str, qos: int, listener: Listener) -> None:
        self.subs[listener] = (topic, qos)
        if self.client:
            await self.client.subscribe(topic, qos=qos)

    async def unsubscribe(self, listener: Listener) -> None:
        topic, _ = self.subs.pop(listener, ("", 0))
        still_used = any(t == topic for t, _ in self.subs.values())
        if self.client and topic and not still_used:
            try:
                await self.client.unsubscribe(topic)
            except Exception:  # noqa: BLE001
                pass

    async def publish(self, topic: str, payload: Any, qos: int, retain: bool) -> bool:
        """Publish now, or keep the message for when the broker comes back. Returns True if sent."""
        if self.client is None:
            self.backlog.append((topic, payload, qos, retain))
            return False
        await self.client.publish(topic, payload, qos=qos, retain=retain)
        return True


class MqttBroker(Server):
    """An MQTT broker: one connection, shared by every MQTT node wired to it.

    Wire its service port to the **broker** port of MQTT in and MQTT out nodes. To use it from another
    flow tab, add a shortcut to it there (palette › **Servers**).

    ### Configuration
    - **Address** — the broker as `host:port`; the port is optional (1883, or 8883 with TLS usually).
      Default `localhost:1883`. Required. `${VAR}` reads an environment variable, e.g. `${MQTT_BROKER:-localhost:1883}`.
    - **Client ID** — the client identifier given to the broker. Empty (default): a random one.
    - **Username** — for brokers that require a login. Empty by default.
    - **Password** — kept out of the flow files, in the project's `secrets.yaml` (not shared through git).
      `${VAR}` reads it from an environment variable instead.
    - **TLS** — encrypted connection (`mqtts`), checked against the system's certificates. Off by default.
    - **Keepalive** — seconds between keepalive pings (5 to 3600). Default `60`.

    ### Details
    - Status under the node: yellow `connecting…`, green `connected`, red `disconnected` while waiting
      to reconnect (every 5 seconds).
    - While disconnected, the messages of MQTT out nodes are kept (the last 100) and sent in order
      when the connection is back.
    - Changing the broker restarts the MQTT nodes wired to it.
    """

    type = "mqtt-broker"
    label = "MQTT broker"
    icon = "server"
    provides = "mqtt"

    class Config(Node.Config):
        address: str = Field(
            default="localhost:1883",
            title="Address",
            check="required",
            hint="host:port, e.g. mosquitto.local:1883 or [::1]:1883",
            json_schema_extra={"examples": BROKERS},
        )
        client_id: str = Field(default="", title="Client ID", max_length=200)
        username: str = Field(default="", title="Username", max_length=200)
        password: str = Field(default="", title="Password", max_length=1000, json_schema_extra={"format": "password"})
        tls: bool = Field(default=False, title="TLS")
        keepalive: int = Field(default=60, ge=5, le=3600, title="Keepalive")

        _address = field_validator("address")(check_broker)

    connection: BrokerConnection | None = None

    async def on_start(self) -> None:
        c = self.config
        self.connection = BrokerConnection(c.address, c.client_id, c.username, c.password, c.tls, c.keepalive)
        self.connection.status_listeners.add(self._on_status)
        self.connection.start()

    def _on_status(self, connected: bool, text: str) -> None:
        self.status("green" if connected else ("yellow" if "connecting" in text else "red"), text)

    async def on_stop(self) -> None:
        if self.connection is not None:
            await self.connection.close()
            self.connection = None


NO_BROKER = "connect an MQTT broker"


class _MqttNode(Node):
    uses = {"broker": "mqtt"}  # noqa: RUF012 - class-level declaration, never mutated
    _conn: BrokerConnection | None = None

    def _attach(self) -> bool:
        """Use the connection of the broker node wired to the service port; False when there is none."""
        broker = self.server("broker")
        conn = getattr(broker, "connection", None)
        if conn is None:
            self.status("red", NO_BROKER)
            return False
        self._conn = conn
        conn.status_listeners.add(self._on_conn_status)
        self._on_conn_status(conn.connected, "connected" if conn.connected else "connecting…")
        return True

    def _on_conn_status(self, connected: bool, text: str) -> None:
        self.status("green" if connected else ("yellow" if "connecting" in text else "red"), text)

    async def on_stop(self) -> None:
        if self._conn is not None:
            self._conn.status_listeners.discard(self._on_conn_status)
            self._conn = None


class MqttIn(_MqttNode):
    """Subscribes to an MQTT topic.

    Receives the messages published on a topic of an MQTT broker, such as Mosquitto, and sends each one
    into the flow. Wire its **broker** port (at the top) to an MQTT broker node: its connection is shared
    by all the MQTT nodes wired to it.

    ### Outputs
    - **Output** — one message per MQTT message: `payload` is the decoded content (see **Output** below),
      `topic` is the topic it was published on, and `qos` and `retain` are set.

    ### Configuration
    - **Topic** — the topic to subscribe to. `+` matches one level and `#` matches all remaining levels,
      e.g. `home/+/temperature` or `home/#`. Required.
    - **QoS** — quality of service: `0` (default), `1` or `2`.
    - **Output** — how the payload is decoded: `auto` (default) parses it as JSON if it is valid JSON, else
      keeps it as text if it is UTF-8, else as bytes; `string` text; `json` parsed JSON; `bytes` the raw bytes.

    ### Details
    - Status under the node: yellow `connecting…`, green `connected`, red `disconnected` while waiting to
      reconnect, red `connect an MQTT broker` when no broker node is wired to its broker port.
    - After a connection loss, the broker is retried every 5 seconds.
    - In `json` mode, a payload that is not valid JSON is an error: it is dropped and a Catch node gets the error.
      In `string` mode, a payload that is not UTF-8 is passed as bytes.
    - The subscription is removed when the node is removed or the flow is redeployed.
    - Example: a message published on `home/kitchen/temp` with the payload `21.5` gives `payload` `21.5`
      (a number), `topic` `home/kitchen/temp`, `qos` `0` and `retain` `false`.
    """

    type = "mqtt-in"
    label = "MQTT in"
    category = "network"
    icon = "radio"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        topic: str = Field(
            default="home/+/temperature",
            title="Topic",
            min_length=1,
            hint="Filter: + for one level, # for the rest, e.g. home/+/temperature",
        )
        qos: Literal[0, 1, 2] = Field(default=0, title="QoS")
        output: Literal["auto", "string", "json", "bytes"] = Field(default="auto", title="Output")

    async def on_start(self) -> None:
        if self._attach():
            assert self._conn is not None
            await self._conn.subscribe(self.config.topic, self.config.qos, self._on_mqtt)

    def _decode(self, raw: bytes) -> Any:
        mode = self.config.output
        if mode == "bytes":
            return raw
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            if mode == "json":
                raise ValueError("payload is not valid UTF-8, so it cannot be JSON") from None
            return raw
        if mode == "string":
            return text
        try:
            return json.loads(text)
        except ValueError:
            if mode == "json":
                raise
            return text

    def _on_mqtt(self, m: aiomqtt.Message) -> None:
        raw = m.payload if isinstance(m.payload, bytes) else str(m.payload).encode()
        try:
            payload = self._decode(raw)
        except ValueError as exc:
            self._rt.report_error(self, exc, None)
            return
        msg = self.new_message(payload, str(m.topic), qos=m.qos, retain=m.retain)
        self.create_task(self.send(msg))

    async def on_stop(self) -> None:
        if self._conn is not None:
            await self._conn.unsubscribe(self._on_mqtt)
        await super().on_stop()


class MqttOut(_MqttNode):
    """Publishes messages to an MQTT topic.

    Sends `msg.payload` to a topic of an MQTT broker. The node has no output: the message ends here.
    Wire its **broker** port (at the top) to an MQTT broker node.

    ### Inputs
    - `payload` — sent as is when it is text, bytes or a number. Objects, lists and booleans are sent as
      JSON (`true` for `True`). Other values are sent as text.
    - `topic` — used when **Topic** is empty.

    ### Configuration
    - **Topic** — the topic to publish to. When it is set, it is used instead of `msg.topic`. Empty by
      default; no `+` or `#`, since wildcards only work in subscriptions.
    - **QoS** — quality of service: `0` (default), `1` or `2`.
    - **Retain** — ask the broker to keep the message for future subscribers. Off by default.

    ### Details
    - Status under the node: green `sent …` with the start of the payload, or red `disconnected — N queued`
      while the broker is unreachable.
    - While disconnected, messages are kept (the last 100; the oldest are dropped first) and sent in order
      when the connection is back.
    - Without a broker node wired to its broker port, every message is an error (`connect an MQTT broker`).
    - A message with no topic (neither **Topic** nor `msg.topic`) is an error:
      `ValueError: no topic: set it in the node or in msg.topic`. A Catch node gets the error.
    - Example: a payload `{"temp": 21.5}` is published as the text `{"temp": 21.5}`.
    """

    type = "mqtt-out"
    label = "MQTT out"
    category = "network"
    icon = "send"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        topic: str = Field(
            default="",
            title="Topic",
            hint="No + or # (wildcards are for subscriptions). Empty: the topic of msg.topic",
        )
        qos: Literal[0, 1, 2] = Field(default=0, title="QoS")
        retain: bool = Field(default=False, title="Retain")

    async def on_start(self) -> None:
        self._attach()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self._conn is None:
            raise RuntimeError(NO_BROKER)
        topic = self.config.topic or str(msg.get("topic") or "")
        if not topic:
            raise ValueError("no topic: set it in the node or in msg.topic")
        p = msg.get("payload")
        if isinstance(p, dict | list | bool):
            data: Any = dumps(p)  # True → "true"; nested bytes/NaN handled (see jsonutil)
        elif isinstance(p, bytes | str | int | float) or p is None:
            data = p
        else:
            data = str(p)
        if await self._conn.publish(topic, data, self.config.qos, self.config.retain):
            self.status("green", f"sent {str(p)[:24]}")
        else:
            self.status("red", f"disconnected — {len(self._conn.backlog)} queued")


NODES = [MqttBroker, MqttIn, MqttOut]
