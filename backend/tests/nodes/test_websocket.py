"""Tests for the WebSocket node (wirefly.nodes.websocket): WebSocketNode, encode, decode, WsTable.

- Server mode: `create_app` + FastAPI `TestClient` (ASGI in-process; the app runs in a portal
  thread). Frames are read with `recv()`, which is bounded, because TestClient blocks forever
  when nothing arrives.
- Client mode: a REAL websockets server on 127.0.0.1 (port 0, localhost only, no internet).
- Unit tests use NodeHarness. Server unit tests put fake sockets in `_clients`; client unit
  tests replace the connection loop with a coroutine that never connects (`parked_client_loop`).

RECONNECT_DELAY is shortened to 0.05 s for the whole module, so reconnection tests stay fast.

Checklist (tests/README.md):
1 metadata & schema - section 1
2 config validation - section 2
3 happy path, every mode - sections 3 (encode/decode per output mode) and 10 (server/client per mode)
4 input edge cases - sections 4 (None/missing payload, empty, unicode, bytes, invalid UTF-8)
5 message preservation - section 5 (_msgid, topic, _session, output index, nothing forwarded)
6 errors - section 6
7 status - section 7
8 lifecycle - section 8
9 timing - section 9 (backlog order, reconnection, BACKLOG bound)
10 integration - section 10 (Runtime wired to debug, real servers)
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import PurePosixPath
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from wirefly.fields import validate_config
from wirefly.nodes import websocket as ws_mod
from wirefly.nodes.websocket import WebSocketNode, WsTable, decode, encode, ws_table
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.testing import NodeHarness

REG = default_registry()

CONNECTED = {"color": "green", "text": "connected"}
CONNECTING = {"color": "yellow", "text": "connecting…"}


# ----------------------------------------------------------------- helpers


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_values(rt: Runtime) -> list[Any]:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug"]


def debug_payloads(rt: Runtime) -> list[Any]:
    return [v.get("payload") for v in debug_values(rt)]


def error_messages(rt: Runtime) -> list[str]:
    return [e["value"]["error"]["message"] for e in rt.debug_log if e["kind"] == "error"]


def output_entries(rt: Runtime, node_id: str) -> list[dict[str, Any]]:
    return [e for e in rt.debug_log if e["kind"] == "output" and e["nodeId"] == node_id]


def sanitized(raw: bytes) -> dict[str, Any]:
    """What the debug log shows for bytes (see wirefly.events.sanitize)."""
    return {"$bytes": base64.b64encode(raw).decode(), "size": len(raw)}


async def until(pred: Callable[[], Any], timeout: float = 2.0) -> None:
    """Poll `pred` until it holds. Returns at once when it already holds."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def wait_sync(pred: Callable[[], Any], timeout: float = 2.0) -> None:
    """Synchronous counterpart of `until`, for TestClient tests."""
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


def recv(ws: Any, timeout: float = 2.0) -> dict[str, Any]:
    """The next raw frame the server sent. TestClient would block forever, so the wait is bounded."""
    box: dict[str, Any] = {}

    def wait_for_frame() -> None:
        try:
            box["frame"] = ws.receive()
        except BaseException as exc:  # re-raised in the test thread below
            box["error"] = exc

    worker = threading.Thread(target=wait_for_frame, daemon=True)
    worker.start()
    worker.join(timeout)
    assert not worker.is_alive(), "no frame from the server in time"
    if "error" in box:
        raise box["error"]
    return box["frame"]


def recv_text(ws: Any) -> str:
    frame = recv(ws)
    assert frame["type"] == "websocket.send" and frame.get("text") is not None, frame
    return frame["text"]


def recv_bytes(ws: Any) -> bytes:
    frame = recv(ws)
    assert frame["type"] == "websocket.send" and frame.get("bytes") is not None, frame
    return frame["bytes"]


def put_flow(
    client: TestClient,
    nodes: list[tuple[str, str, dict[str, Any]]],
    edges: list[tuple[str, int, str]] | None = None,
) -> dict[str, Any]:
    """Deploy one tab through the editor API (`edges` are (source, output, target))."""
    body = {
        "tabs": [
            {
                "id": "f1",
                "label": "Flow 1",
                "nodes": [{"id": i, "type": t, "config": c} for i, t, c in nodes],
                "edges": [{"source": s, "output": o, "target": d} for s, o, d in edges or []],
            }
        ]
    }
    r = client.put("/api/flows", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def server_flow(client: TestClient, path: str = "/ws/t", output: str = "auto", echo: bool = False) -> dict[str, Any]:
    """A server-mode node on `path` wired to a debug node. With `echo`, its output also feeds its own input."""
    edges = [("ws", 0, "ws"), ("ws", 0, "dbg")] if echo else [("ws", 0, "dbg")]
    return put_flow(
        client,
        [("ws", "websocket", {"mode": "server", "url": path, "output": output}), ("dbg", "debug", {})],
        edges,
    )


def client_flow(port: int, output: str = "auto", wires: list[list[str]] | None = None) -> list[FlowDef]:
    """A client-mode node on the local test server, wired to a debug node."""
    return flow(
        nd("ws", "websocket", wires if wires is not None else [["dbg"]], mode="client",
           url=f"ws://127.0.0.1:{port}/", output=output),
        nd("dbg", "debug"),
    )


async def start_server(handler: Callable[[ServerConnection], Any], port: int = 0) -> Any:
    """A real websockets server on localhost only."""
    return await serve(handler, "127.0.0.1", port)


def port_of(server: Any) -> int:
    return server.sockets[0].getsockname()[1]


def recording(frames: list[Any], echo: bool = False) -> Callable[[ServerConnection], Any]:
    """Server handler: keeps every frame it receives (optionally echoing it) until the client leaves."""

    async def handler(conn: ServerConnection) -> None:
        async for frame in conn:
            frames.append(frame)
            if echo:
                await conn.send(frame)

    return handler


async def reserve_port() -> int:
    """A localhost port that nothing listens on (a server was started there and closed again)."""
    server = await start_server(recording([]))
    port = port_of(server)
    server.close()
    await server.wait_closed()
    return port


class FakeSocket:
    """Stands in for a starlette WebSocket in unit tests: records what the node sends."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[str, Any]] = []
        self.closed_with: int | None = None

    async def send_text(self, data: str) -> None:
        if self.fail:
            raise RuntimeError("client went away")
        self.sent.append(("text", data))

    async def send_bytes(self, data: bytes) -> None:
        if self.fail:
            raise RuntimeError("client went away")
        self.sent.append(("bytes", data))

    async def close(self, code: int = 1000) -> None:
        self.closed_with = code


class ScriptedSocket:
    """A starlette-like socket that replays the given frames, then a disconnect."""

    def __init__(self, frames: list[dict[str, Any]], on_receive: Callable[[], None] | None = None) -> None:
        self._frames = [*frames, {"type": "websocket.disconnect", "code": 1000}]
        self._on_receive = on_receive
        self.accepted = False

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> dict[str, Any]:
        if self._on_receive:
            self._on_receive()
        return self._frames.pop(0)


class Harness(NodeHarness):
    """NodeHarness for the WebSocket node, with an idempotent stop (so fixtures can always clean up)."""

    def __init__(self, config: dict[str, Any], node_id: str = "n1") -> None:
        super().__init__(WebSocketNode, config, node_id)  # type: ignore[arg-type]
        self.stopped = False

    async def start(self) -> None:
        self.stopped = False
        await super().start()

    async def stop(self) -> None:
        if not self.stopped:
            self.stopped = True
            await super().stop()


@pytest.fixture(autouse=True)
def fast_reconnect(monkeypatch):
    """Reconnect after 0.05 s instead of 3 s, so reconnection tests stay well under 0.2 s of sleeping."""
    monkeypatch.setattr(ws_mod, "RECONNECT_DELAY", 0.05)


@pytest.fixture
def parked_client_loop(monkeypatch):
    """Unit tests of the client queue: the connection loop becomes a coroutine that never connects."""

    async def parked(self: WebSocketNode) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(WebSocketNode, "_client_loop", parked)


@pytest.fixture
async def new_node():
    made: list[Harness] = []

    def factory(config: dict[str, Any], node_id: str = "n1") -> Harness:
        h = Harness(config, node_id)
        made.append(h)
        return h

    yield factory
    for h in made:
        await h.stop()


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


@pytest.fixture
async def make_server():
    """Starts real servers for a test and closes them at teardown."""
    made: list[Any] = []

    async def make(handler: Callable[[ServerConnection], Any], port: int = 0) -> Any:
        server = await start_server(handler, port)
        made.append(server)
        return server

    yield make
    for server in made:
        server.close()
        await server.wait_closed()


@pytest.fixture
def srv(tmp_path):
    """The real app (editor API, WebSocket routes) through TestClient. Yields (client, runtime)."""
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        yield client, app.state.runtime


# ============================================================ 1. metadata & schema


def test_describe_reports_type_category_ports_and_no_widget():
    d = WebSocketNode.describe()
    assert (d["type"], d["label"], d["category"]) == ("websocket", "WebSocket", "network")
    assert (d["inputs"], d["outputs"], d["widget"]) == (1, 1, None)
    assert d["config"] == WebSocketNode.Config.model_json_schema()


def test_every_schema_field_has_a_title_and_a_default():
    props = WebSocketNode.Config.model_json_schema()["properties"]
    assert set(props) == {"name", "mode", "url", "output"}
    for field, prop in props.items():
        assert prop.get("title"), f"{field} has no title"
        assert "default" in prop, f"{field} has no default"


def test_schema_enums_and_defaults_match_the_modes():
    props = WebSocketNode.Config.model_json_schema()["properties"]
    assert props["mode"]["enum"] == ["client", "server"]
    assert props["output"]["enum"] == ["auto", "text", "json", "bytes"]
    assert (props["mode"]["default"], props["url"]["default"], props["output"]["default"]) == (
        "client",
        "ws://localhost:8080",
        "auto",
    )


def test_default_config_is_a_client_on_localhost():
    cfg = WebSocketNode.Config()
    assert (cfg.mode, cfg.url, cfg.output) == ("client", "ws://localhost:8080", "auto")


# ============================================================ 2. config validation


@pytest.mark.parametrize(
    "url", ["ws://localhost:8080", "wss://broker.example.com/socket", "ws://127.0.0.1:9001/path?x=1"]
)
def test_client_accepts_ws_and_wss_urls(url):
    assert WebSocketNode.Config.model_validate({"mode": "client", "url": url}).url == url


@pytest.mark.parametrize("url", ["http://localhost:8080", "https://example.com", "localhost:8080", "/ws/data", "tcp://x:1"])
def test_client_rejects_other_schemes_and_plain_paths(url):
    with pytest.raises(ValidationError, match="ws:// or wss://"):
        WebSocketNode.Config.model_validate({"mode": "client", "url": url})


@pytest.mark.parametrize("mode", ["client", "server"])
def test_empty_url_is_required_in_both_modes(mode):
    # "" was refused before too; the field rule names it "required" (in the editor as well)
    assert validate_config(WebSocketNode, {"mode": mode, "url": ""}) == [{"field": "url", "message": "required"}]


def test_url_is_required_in_the_schema_with_its_hint():
    prop = WebSocketNode.Config.model_json_schema()["properties"]["url"]
    assert prop["x-check"] == ["required"]
    assert prop["x-hint"] == "Client: ws:// or wss:// address. Server: a path such as /ws/data."


@pytest.mark.parametrize("path", ["/ws/data", "ws/data", "/ws/data/", "/a", "/apix", "/api-docs"])
def test_server_accepts_ordinary_paths(path):
    # "/apix" and "/api-docs" are not under /api/, so they are ordinary paths.
    assert WebSocketNode.Config.model_validate({"mode": "server", "url": path}).url == path


@pytest.mark.parametrize("path", ["/", "   ", "/api", "api", "/api/", "/api/ws", "/api/data/x", " /api/ws "])
def test_server_rejects_root_and_the_reserved_api_namespace(path):
    with pytest.raises(ValidationError, match="reserved for Wirefly"):
        WebSocketNode.Config.model_validate({"mode": "server", "url": path})


@pytest.mark.parametrize("url", ["ws://localhost:8080/ws", "http://example.com/ws", "wss://x/ws"])
def test_server_rejects_full_urls(url):
    with pytest.raises(ValidationError, match="not a full URL"):
        WebSocketNode.Config.model_validate({"mode": "server", "url": url})


def test_the_same_url_is_judged_by_the_mode():
    with pytest.raises(ValidationError, match="ws:// or wss://"):
        WebSocketNode.Config.model_validate({"mode": "client", "url": "/ws/data"})
    with pytest.raises(ValidationError, match="not a full URL"):
        WebSocketNode.Config.model_validate({"mode": "server", "url": "ws://localhost/ws/data"})


@pytest.mark.parametrize(("mode", "url"), [("client", "ws://h/"), ("server", "/ws/x")])
def test_mode_accepts_both_modes(mode, url):
    assert WebSocketNode.Config.model_validate({"mode": mode, "url": url}).mode == mode


@pytest.mark.parametrize("mode", ["both", "Server", "", None])
def test_mode_rejects_unknown_values(mode):
    with pytest.raises(ValidationError, match="mode"):
        WebSocketNode.Config.model_validate({"mode": mode, "url": "ws://h/"})


@pytest.mark.parametrize("output", ["auto", "text", "json", "bytes"])
def test_output_accepts_every_mode(output):
    assert WebSocketNode.Config.model_validate({"output": output}).output == output


@pytest.mark.parametrize("output", ["xml", "JSON", "", "binary"])
def test_output_rejects_unknown_values(output):
    with pytest.raises(ValidationError, match="output"):
        WebSocketNode.Config.model_validate({"output": output})


@pytest.mark.parametrize(("cfg", "field"), [({"url": 5}, "url"), ({"mode": 1}, "mode"), ({"output": ["json"]}, "output")])
def test_wrong_types_are_rejected(cfg, field):
    with pytest.raises(ValidationError, match=field):
        WebSocketNode.Config.model_validate(cfg)


def test_unknown_config_keys_are_ignored():
    assert WebSocketNode.Config.model_validate({"bogus": 1}).mode == "client"


async def test_invalid_server_path_is_reported_at_deploy_with_a_red_status(rt):
    res = await rt.deploy(flow(nd("ws", "websocket", mode="server", url="/api/x")))
    assert "ws" in res.errors and "reserved" in res.errors["ws"]
    assert rt.statuses["ws"]["color"] == "red"
    assert "invalid config" in rt.statuses["ws"]["text"]


async def test_invalid_client_url_is_reported_at_deploy_with_a_red_status(rt):
    res = await rt.deploy(flow(nd("ws", "websocket", mode="client", url="http://x/")))
    assert "ws://" in res.errors["ws"]
    assert rt.statuses["ws"]["color"] == "red"


# ============================================================ 3. happy path: encode / decode per mode

DECODE_CASES = [
    ("hello", "text", "hello"),
    ('{"a": 1}', "text", '{"a": 1}'),
    ('{"a": 1}', "json", {"a": 1}),
    ("[1, 2]", "json", [1, 2]),
    ("42", "json", 42),
    ('"quoted"', "json", "quoted"),
    ("null", "json", None),
    ("true", "json", True),
    ('{"a": 1}', "auto", {"a": 1}),
    ("42", "auto", 42),
    ("plain words", "auto", "plain words"),
    ("hello", "bytes", b"hello"),
    ('{"a": 1}', "bytes", b'{"a": 1}'),
    (b"hello", "text", "hello"),
    (b'{"a": 1}', "json", {"a": 1}),
    (b'{"a": 1}', "auto", {"a": 1}),
    (b"hello", "auto", "hello"),
    (b"hello", "bytes", b"hello"),
    (b"\xff\x00", "bytes", b"\xff\x00"),
    (b"\xff\x00", "text", b"\xff\x00"),
    (b"\xff\x00", "auto", b"\xff\x00"),
]


@pytest.mark.parametrize(("data", "mode", "expected"), DECODE_CASES)
def test_decode_returns_the_expected_value_and_type_for_each_mode(data, mode, expected):
    value = decode(data, mode)
    assert value == expected
    assert type(value) is type(expected)  # True must not pass for 1, b"x" must not pass for "x"


ENCODE_CASES = [
    ("hello", "hello"),
    ("", ""),
    (42, "42"),
    (4.5, "4.5"),
    (True, "true"),
    (None, "null"),
    ([1, "a", None], '[1, "a", null]'),
    ({"a": 1}, '{"a": 1}'),
    ({"name": "héllo ✓"}, '{"name": "héllo ✓"}'),  # ensure_ascii=False keeps the characters
    (PurePosixPath("a/b"), '"a/b"'),  # anything else goes through str()
]


@pytest.mark.parametrize(("payload", "frame"), ENCODE_CASES)
def test_encode_turns_payloads_into_text_frames(payload, frame):
    assert encode(payload) == frame


@pytest.mark.parametrize("payload", [b"", b"\x00\x01", b"\xff\xfe", bytearray(b"ab")])
def test_encode_keeps_bytes_as_binary_frames(payload):
    frame = encode(payload)
    assert isinstance(frame, bytes) and frame == bytes(payload)


PAYLOAD = {"n": 1, "list": [1, 2.5, None], "s": "é"}


@pytest.mark.parametrize("mode", ["auto", "json"])
def test_structured_payload_round_trips_in_parsing_modes(mode):
    assert decode(encode(PAYLOAD), mode) == PAYLOAD


def test_text_mode_returns_the_json_text_unchanged():
    assert decode(encode(PAYLOAD), "text") == encode(PAYLOAD)


def test_bytes_mode_returns_the_utf8_of_the_json_text():
    assert decode(encode(PAYLOAD), "bytes") == encode(PAYLOAD).encode()


# ============================================================ 4. input edge cases


@pytest.mark.parametrize(
    ("data", "mode", "expected"),
    [
        ("", "auto", ""),
        (b"", "auto", ""),  # an empty frame is not JSON, so auto keeps it as text
        ("   ", "auto", "   "),
        (b"", "bytes", b""),
        ("", "text", ""),
        ("日本 ✓", "text", "日本 ✓"),
        ("日本 ✓".encode(), "auto", "日本 ✓"),
        ('"日本"', "json", "日本"),
        (b'{"a": "\xc3\xa9"}', "json", {"a": "é"}),
    ],
)
def test_decode_handles_empty_whitespace_and_unicode_frames(data, mode, expected):
    assert decode(data, mode) == expected


@pytest.mark.parametrize("data", ["", b""])
def test_empty_frame_in_json_mode_is_an_error(data):
    with pytest.raises(ValueError):
        decode(data, "json")


@pytest.mark.parametrize(
    ("msg", "frame"),
    [
        ({"topic": "t"}, "null"),  # missing payload
        ({"payload": None}, "null"),
        ({"payload": ""}, ""),
        ({"payload": "日本 ✓"}, "日本 ✓"),
        ({"payload": b"\x00"}, b"\x00"),
    ],
)
async def test_client_queue_encodes_edge_case_payloads(parked_client_loop, new_node, msg, frame):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    await h.input(msg)
    assert list(h.node._backlog) == [frame]


# ============================================================ 5. message preservation


async def test_server_input_is_never_forwarded_downstream(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    h.node._clients["a"] = FakeSocket()
    await h.input({"_msgid": "abc12345", "topic": "t", "payload": "x"})
    assert h.sent == []


async def test_nothing_is_sent_or_reported_when_there_are_no_clients(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    await h.input({"payload": "nobody listens"})
    assert h.sent == [] and h.rt.errors == []


async def test_server_frames_carry_msgid_empty_topic_and_session(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    await h.node.handle(ScriptedSocket([{"type": "websocket.receive", "text": "hi"}]))
    [(out, msg)] = h.sent
    assert out == 0
    assert set(msg) == {"_msgid", "payload", "topic", "_session"}
    assert msg["topic"] == "" and re.fullmatch(r"[0-9a-f]{8}", msg["_msgid"])


@pytest.mark.parametrize(
    ("output", "expected"),
    [("auto", 1), ("text", "1"), ("json", 1), ("bytes", b"1")],
)
async def test_client_frames_are_emitted_on_output_zero_without_session(parked_client_loop, new_node, output, expected):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/", "output": output})
    await h.start()
    await h.node._emit("1", {})  # what the connection loop does with each incoming frame
    [(out, msg)] = h.sent
    assert out == 0 and "_session" not in msg
    assert set(msg) == {"_msgid", "payload", "topic"}
    assert msg["payload"] == expected and type(msg["payload"]) is type(expected)


# ============================================================ 6. errors


@pytest.mark.parametrize("data", ["{nope", "", "[1, 2"])
def test_json_mode_rejects_text_that_is_not_json(data):
    with pytest.raises(ValueError):
        decode(data, "json")


def test_json_mode_rejects_non_utf8_bytes_with_a_clear_message():
    with pytest.raises(ValueError, match="not valid UTF-8"):
        decode(b"\xff\x00", "json")


async def test_json_mode_frame_error_is_reported_and_not_emitted(new_node):
    h = new_node({"mode": "server", "url": "/ws/u", "output": "json"})
    await h.start()
    await h.node.handle(ScriptedSocket([{"type": "websocket.receive", "text": "{oops"}]))
    assert h.sent == []
    [(_node_id, exc, _msg)] = h.rt.errors
    assert isinstance(exc, ValueError)


async def test_server_reply_to_a_closed_session_raises_a_clear_error(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    with pytest.raises(ConnectionError, match="WebSocket session gone is closed"):
        await h.input({"payload": "late", "_session": {"id": "gone"}})


def test_undecodable_frame_in_json_mode_becomes_a_catchable_error_in_the_runtime(srv):
    client, runtime = srv
    put_flow(
        client,
        [
            ("ws", "websocket", {"mode": "server", "url": "/ws/j", "output": "json"}),
            ("c", "catch", {}),
            ("dbg", "debug", {}),
        ],
        [("c", 0, "dbg")],
    )
    with client.websocket_connect("/ws/j") as ws:
        ws.send_text("{nope")
        wait_sync(lambda: any("JSONDecodeError" in m for m in error_messages(runtime)))
    (caught,) = debug_values(runtime)
    assert caught["error"]["source"]["id"] == "ws"
    assert "JSONDecodeError" in caught["error"]["message"]


def test_runtime_error_for_closed_session_names_the_session(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        ws.send_text("hi")
        wait_sync(lambda: len(debug_values(rt)) == 1)
        sid = debug_values(rt)[0]["_session"]["id"]
    wait_sync(lambda: rt.statuses.get("ws") == {"color": "grey", "text": "/ws/t · 0 clients"})
    client.portal.call(rt.inject, "ws", {"payload": "late", "_session": {"id": sid}})
    wait_sync(lambda: error_messages(rt) == [f"ConnectionError: WebSocket session {sid} is closed"])


# ============================================================ 7. status


async def test_client_status_is_connecting_right_after_deploy(rt):
    await rt.deploy(client_flow(port=1))
    assert rt.statuses["ws"] == CONNECTING


async def test_client_status_counts_queued_messages_while_disconnected(parked_client_loop, new_node):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    assert h.status == CONNECTING
    await h.input({"payload": 1})
    assert h.status == {"color": "red", "text": "disconnected — 1 queued"}
    await h.input({"payload": 2})
    assert h.status == {"color": "red", "text": "disconnected — 2 queued"}


async def test_server_status_is_grey_with_zero_clients_on_start(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    assert h.status == {"color": "grey", "text": "/ws/u · 0 clients"}


async def test_server_status_is_green_while_a_client_is_connected(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    seen: list[Any] = []
    await h.node.handle(ScriptedSocket([], on_receive=lambda: seen.append(h.status)))
    assert seen == [{"color": "green", "text": "/ws/u · 1 client"}]
    assert h.status == {"color": "grey", "text": "/ws/u · 0 clients"}


async def test_runtime_clears_the_status_when_the_node_stops(rt):
    # The status lives in the runtime, so the runtime (not the node) clears it on stop.
    await rt.deploy(flow(nd("ws", "websocket", mode="server", url="/ws/u")))
    assert rt.statuses["ws"] == {"color": "grey", "text": "/ws/u · 0 clients"}
    await rt.stop()
    assert "ws" not in rt.statuses


def test_server_status_text_shows_the_client_count_and_updates_on_disconnect(srv):
    client, rt = srv
    server_flow(client, path="/ws/t")
    with client.websocket_connect("/ws/t"):
        with client.websocket_connect("/ws/t"):
            wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 2 clients"})
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 1 client"})
    wait_sync(lambda: rt.statuses.get("ws") == {"color": "grey", "text": "/ws/t · 0 clients"})


def test_duplicate_path_fails_the_second_node_and_the_first_keeps_serving(srv):
    client, rt = srv
    res = put_flow(
        client,
        [
            ("ws1", "websocket", {"mode": "server", "url": "/ws/dup"}),
            ("ws2", "websocket", {"mode": "server", "url": "/ws/dup"}),
        ],
    )
    assert set(res["errors"]) == {"ws2"}
    assert "already registered" in res["errors"]["ws2"]
    assert rt.statuses["ws2"] == {"color": "red", "text": "/ws/dup already used"}
    with client.websocket_connect("/ws/dup"):
        wait_sync(lambda: rt.statuses.get("ws1") == {"color": "green", "text": "/ws/dup · 1 client"})


# ============================================================ 8. lifecycle


async def test_server_node_registers_its_path_and_removes_it_on_stop(new_node):
    h = new_node({"mode": "server", "url": "ws/data/"})
    await h.start()
    assert list(ws_table(h.node).routes) == ["/ws/data"]
    await h.stop()
    assert ws_table(h.node).routes == {}


async def test_stop_closes_every_client_with_going_away(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    a, b = FakeSocket(), FakeSocket()
    h.node._clients = {"a": a, "b": b}
    await h.stop()
    assert (a.closed_with, b.closed_with) == (1001, 1001)
    assert h.node._clients == {}


async def test_duplicate_path_fails_and_leaves_the_owner_running(new_node):
    first = new_node({"mode": "server", "url": "/ws/dup"}, node_id="a")
    second = new_node({"mode": "server", "url": "/ws/dup"}, node_id="b")
    second.rt.services = first.rt.services  # both nodes share the same route table
    await first.start()
    with pytest.raises(ValueError, match="already registered"):
        await second.start()
    assert second.status == {"color": "red", "text": "/ws/dup already used"}
    await second.stop()  # must not remove the first node's route
    assert ws_table(first.node).match("ws/dup") is first.node


async def test_client_loop_task_is_cancelled_on_stop(parked_client_loop, new_node):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    (task,) = h.node._tasks
    await h.stop()
    assert task.cancelled()
    assert h.node._tasks == set()


async def test_messages_queued_before_stop_do_not_reach_a_new_instance(parked_client_loop, new_node):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    await h.input({"payload": "old"})
    await h.stop()
    await h.start()
    assert list(h.node._backlog) == []  # a redeployed node starts with an empty queue


@pytest.mark.parametrize("path", ["/ws/unknown", "/nowhere"])
def test_unknown_path_closes_the_socket_with_4404(srv, path):
    client, _ = srv
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(path):
            pass
    assert exc.value.code == 4404


def test_route_disappears_when_its_node_is_removed_and_returns_with_it(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t"):
        pass
    put_flow(client, [])
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/t"):
            pass
    assert exc.value.code == 4404
    assert "ws" not in rt.statuses

    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        ws.send_text("back")
        wait_sync(lambda: debug_payloads(rt) == ["back"])


def test_editor_socket_still_gets_its_snapshot_with_server_nodes_deployed(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t"):
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 1 client"})
        with client.websocket_connect("/api/ws") as editor:
            snapshot = json.loads(recv_text(editor))
    assert snapshot["t"] == "snapshot"
    assert snapshot["statuses"]["ws"] == {"color": "green", "text": "/ws/t · 1 client"}


def test_stopping_the_runtime_closes_connected_clients_with_1001(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 1 client"})
        client.portal.call(rt.stop)
        frame = recv(ws)
    assert frame["type"] == "websocket.close" and frame.get("code") == 1001


def test_server_node_can_be_stopped_and_deployed_again(srv):
    client, rt = srv
    server_flow(client)
    client.portal.call(rt.stop)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/t"):
            pass
    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        ws.send_text("again")
        wait_sync(lambda: debug_payloads(rt) == ["again"])


async def test_client_can_be_stopped_and_deployed_again(rt, make_server):
    frames: list[Any] = []
    server = await make_server(recording(frames))
    port = port_of(server)
    await rt.deploy(client_flow(port))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    await rt.stop()
    await rt.deploy(client_flow(port))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    rt.inject("ws", {"payload": "back"})
    await until(lambda: frames == ["back"])


# ============================================================ 9. timing (ordering, reconnection, bounds)


async def test_backlog_keeps_only_the_newest_messages_up_to_the_bound(monkeypatch, parked_client_loop, new_node):
    monkeypatch.setattr(ws_mod, "BACKLOG", 3)
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    assert h.node._backlog.maxlen == 3
    for i in range(1, 6):
        await h.input({"payload": f"m{i}"})
    assert list(h.node._backlog) == ["m3", "m4", "m5"]
    assert h.status == {"color": "red", "text": "disconnected — 3 queued"}


async def test_client_shows_connecting_then_connected(rt, make_server):
    server = await make_server(recording([]))
    await rt.deploy(client_flow(port_of(server)))
    assert rt.statuses["ws"] == CONNECTING
    await until(lambda: rt.statuses.get("ws") == CONNECTED)


async def test_client_frames_from_server_are_emitted_with_decoded_payloads(rt, make_server):
    async def handler(conn: ServerConnection) -> None:
        await conn.send("hello")
        await conn.send(b"\xff\x00")  # not UTF-8: auto keeps the bytes (valid UTF-8 bytes would become text)
        await conn.send('{"x": 1}')
        await conn.wait_closed()

    server = await make_server(handler)
    await rt.deploy(client_flow(port_of(server)))
    await until(lambda: len(debug_values(rt)) == 3)
    assert debug_payloads(rt) == ["hello", sanitized(b"\xff\x00"), {"x": 1}]
    assert all(set(v) == {"_msgid", "payload", "topic"} for v in debug_values(rt))


async def test_client_input_is_sent_as_text_binary_or_json(rt, make_server):
    frames: list[Any] = []
    server = await make_server(recording(frames))
    await rt.deploy(client_flow(port_of(server), wires=[]))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    rt.inject("ws", {"payload": "text"})
    rt.inject("ws", {"payload": b"\x00\x01"})
    rt.inject("ws", {"payload": {"n": 1, "s": "é"}})
    await until(lambda: len(frames) == 3)
    assert frames == ["text", b"\x00\x01", '{"n": 1, "s": "é"}']


async def test_message_without_payload_is_sent_as_null(rt, make_server):
    frames: list[Any] = []
    server = await make_server(recording(frames))
    await rt.deploy(client_flow(port_of(server), wires=[]))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    rt.inject("ws", {"topic": "no payload"})
    await until(lambda: frames == ["null"])


async def test_queued_messages_are_flushed_in_order_when_the_server_appears(rt, make_server):
    port = await reserve_port()
    await rt.deploy(client_flow(port, wires=[]))
    rt.inject("ws", {"payload": "m1"})
    rt.inject("ws", {"payload": {"m": 2}})
    await until(lambda: rt.statuses.get("ws") == {"color": "red", "text": "disconnected — 2 queued"})

    frames: list[Any] = []
    await make_server(recording(frames), port=port)
    await until(lambda: rt.statuses.get("ws") == CONNECTED, timeout=1.0)
    rt.inject("ws", {"payload": "m3"})
    await until(lambda: len(frames) == 3)
    assert frames == ["m1", '{"m": 2}', "m3"]


async def test_client_reconnects_after_the_server_drops_the_connection(rt, make_server):
    frames: list[Any] = []
    server = await make_server(recording(frames))
    port = port_of(server)
    await rt.deploy(client_flow(port, wires=[]))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)

    server.close()  # drops the connection and stops listening
    await until(lambda: rt.statuses.get("ws") == {"color": "red", "text": "disconnected"})
    await server.wait_closed()

    await make_server(recording(frames), port=port)
    await until(lambda: rt.statuses.get("ws") == CONNECTED, timeout=1.0)
    rt.inject("ws", {"payload": "again"})
    await until(lambda: frames == ["again"])


async def test_stop_cancels_the_loop_closes_the_socket_and_emits_nothing_after(rt, make_server):
    conns: list[ServerConnection] = []
    left = asyncio.Event()

    async def handler(conn: ServerConnection) -> None:
        conns.append(conn)
        await conn.wait_closed()
        left.set()

    server = await make_server(handler)
    await rt.deploy(client_flow(port_of(server)))
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    node = rt.nodes["ws"]
    tasks = set(node._tasks)

    await rt.stop()
    assert all(t.done() for t in tasks)
    await until(left.is_set)  # the server saw the client go away
    assert "ws" not in rt.statuses

    before = len(rt.debug_log)
    with suppress(ConnectionClosed):
        await conns[0].send("late")
    await asyncio.sleep(0.05)
    assert len(rt.debug_log) == before


async def test_inject_to_client_node_echoed_back_by_the_server_reaches_debug(rt, make_server):
    server = await make_server(recording([], echo=True))
    await rt.deploy(
        flow(
            nd("inj", "inject", [["ws"]], payload='"ping"'),
            nd("ws", "websocket", [["dbg"]], mode="client", url=f"ws://127.0.0.1:{port_of(server)}/"),
            nd("dbg", "debug"),
        )
    )
    await until(lambda: rt.statuses.get("ws") == CONNECTED)
    rt.inject("inj")
    await until(lambda: debug_payloads(rt) == ["ping"])


async def test_unusable_client_url_is_reported_as_disconnected_and_retried(rt):
    await rt.deploy(flow(nd("ws", "websocket", mode="client", url="ws://127.0.0.1:99999/")))
    await until(lambda: rt.statuses.get("ws", {}).get("color") == "red", timeout=0.2)


# ============================================================ 10. integration: server mode through the app


MODE_CASES = [
    # (output, how the client sends, payload sent, expected payload seen in debug)
    ("auto", "text", '{"a": 1}', {"a": 1}),
    ("auto", "text", "plain", "plain"),
    ("auto", "binary", b'{"a": 1}', {"a": 1}),
    ("auto", "binary", b"\xff\x00", sanitized(b"\xff\x00")),
    ("text", "text", '{"a": 1}', '{"a": 1}'),
    ("text", "binary", b"hi", "hi"),
    ("text", "binary", b"\xff\x00", sanitized(b"\xff\x00")),
    ("json", "text", '{"a": 1}', {"a": 1}),
    ("json", "binary", b"[1, 2]", [1, 2]),
    ("bytes", "text", "abc", sanitized(b"abc")),
    ("bytes", "binary", b"\x00\x01", sanitized(b"\x00\x01")),
]


@pytest.mark.parametrize(("output", "kind", "data", "expected"), MODE_CASES)
def test_server_frames_are_decoded_per_output_mode(srv, output, kind, data, expected):
    client, rt = srv
    server_flow(client, path="/ws/m", output=output)
    with client.websocket_connect("/ws/m") as ws:
        if kind == "text":
            ws.send_text(data)
        else:
            ws.send_bytes(data)
        wait_sync(lambda: len(debug_values(rt)) == 1)
    (entry,) = debug_values(rt)
    assert entry["payload"] == expected
    assert re.fullmatch(r"[0-9a-f]{8}", entry["_session"]["id"])


@pytest.mark.parametrize(
    ("kind", "data", "fragment"),
    [("text", "{nope", "JSONDecodeError"), ("text", "", "JSONDecodeError"), ("binary", b"\xff\x00", "not valid UTF-8")],
)
def test_server_json_mode_reports_bad_frames_and_emits_nothing(srv, kind, data, fragment):
    client, rt = srv
    server_flow(client, path="/ws/j", output="json")
    with client.websocket_connect("/ws/j") as ws:
        if kind == "text":
            ws.send_text(data)
        else:
            ws.send_bytes(data)
        wait_sync(lambda: len(error_messages(rt)) == 1)
    assert fragment in error_messages(rt)[0]
    assert debug_values(rt) == []


def test_text_and_binary_frames_are_emitted_with_the_session_id(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        ws.send_text("t1")
        ws.send_bytes(b'{"x": 1}')
        wait_sync(lambda: len(debug_values(rt)) == 2)
    first, second = debug_values(rt)
    assert (first["payload"], second["payload"]) == ("t1", {"x": 1})
    assert first["_session"] == second["_session"]
    assert re.fullmatch(r"[0-9a-f]{8}", first["_session"]["id"])
    assert set(first) == {"_msgid", "payload", "topic", "_session"}


def test_two_clients_get_different_session_ids(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as a, client.websocket_connect("/ws/t") as b:
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 2 clients"})
        a.send_text("from a")
        b.send_text("from b")
        wait_sync(lambda: len(debug_values(rt)) == 2)
    sessions = {v["payload"]: v["_session"]["id"] for v in debug_values(rt)}
    assert sessions["from a"] != sessions["from b"]


def test_reply_goes_only_to_the_sender_when_a_session_is_set(srv):
    client, rt = srv
    server_flow(client, path="/ws/echo", echo=True)
    with client.websocket_connect("/ws/echo") as a, client.websocket_connect("/ws/echo") as b:
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/echo · 2 clients"})
        a.send_text("a1")
        assert recv_text(a) == "a1"
        b.send_text("b1")
        assert recv_text(b) == "b1"  # b did not receive a1 first
        a.send_text("a2")
        assert recv_text(a) == "a2"  # a did not receive b1 in between


def test_broadcast_without_a_session_reaches_every_client(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as a, client.websocket_connect("/ws/t") as b:
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/t · 2 clients"})
        client.portal.call(rt.inject, "ws", {"payload": "to all"})
        assert recv_text(a) == "to all" and recv_text(b) == "to all"
        client.portal.call(rt.inject, "ws", {"payload": {"n": 1}})
        assert recv_text(a) == '{"n": 1}' and recv_text(b) == '{"n": 1}'
        client.portal.call(rt.inject, "ws", {"payload": b"\x01\x02"})
        assert recv_bytes(a) == b"\x01\x02" and recv_bytes(b) == b"\x01\x02"


def test_broadcast_with_no_clients_is_silent(srv):
    client, rt = srv
    server_flow(client)
    client.portal.call(rt.inject, "ws", {"payload": "nobody"})
    client.portal.call(asyncio.sleep, 0.02)
    assert error_messages(rt) == [] and debug_values(rt) == []


def test_server_emits_on_output_zero(srv):
    client, rt = srv
    server_flow(client)
    with client.websocket_connect("/ws/t") as ws:
        ws.send_text("x")
        wait_sync(lambda: len(debug_values(rt)) == 1)
    (out,) = [e["output"] for e in output_entries(rt, "ws")]
    assert out == 0


def test_config_errors_do_not_start_a_server_node(srv):
    client, rt = srv
    res = put_flow(client, [("ws", "websocket", {"mode": "server", "url": "/api/ws"})])
    assert "ws" in res["errors"]
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/api/ws/x"):
            pass
    assert exc.value.code == 4404


def test_removed_server_node_leaves_no_status_behind(srv):
    client, rt = srv
    server_flow(client, path="/ws/g")
    with client.websocket_connect("/ws/g"):
        wait_sync(lambda: rt.statuses.get("ws") == {"color": "green", "text": "/ws/g · 1 client"})
        put_flow(client, [])  # the node is removed while its client is still connected
    # leaving the TestClient context waits for the server-side handler to finish
    assert "ws" not in rt.statuses


# ============================================================ server-side unit tests (fake sockets)


@pytest.mark.parametrize(
    ("payload", "frame"),
    [("hi", ("text", "hi")), ({"n": 1}, ("text", '{"n": 1}')), (b"\x00", ("bytes", b"\x00"))],
)
async def test_broadcast_sends_text_or_binary_frames_to_every_client(new_node, payload, frame):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    a, b = FakeSocket(), FakeSocket()
    h.node._clients = {"a": a, "b": b}
    await h.input({"payload": payload})
    assert a.sent == [frame] and b.sent == [frame]


async def test_session_targets_only_that_client(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    a, b = FakeSocket(), FakeSocket()
    h.node._clients = {"a": a, "b": b}
    await h.input({"payload": "only a", "_session": {"id": "a"}})
    assert a.sent == [("text", "only a")] and b.sent == []


async def test_broadcast_skips_a_client_that_went_away(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    gone, here = FakeSocket(fail=True), FakeSocket()
    h.node._clients = {"gone": gone, "here": here}
    await h.input({"payload": "still delivered"})
    assert here.sent == [("text", "still delivered")] and h.rt.errors == []


async def test_handle_emits_text_and_binary_frames_with_one_session_id(new_node):
    h = new_node({"mode": "server", "url": "/ws/u"})
    await h.start()
    await h.node.handle(
        ScriptedSocket(
            [
                {"type": "websocket.receive", "text": "hi"},
                {"type": "websocket.receive", "bytes": b"\xff\x00"},
                {"type": "websocket.receive"},  # neither text nor bytes: ignored
            ]
        )
    )
    assert [m["payload"] for _, m in h.sent] == ["hi", b"\xff\x00"]
    sids = {m["_session"]["id"] for _, m in h.sent}
    assert len(sids) == 1 and re.fullmatch(r"[0-9a-f]{8}", sids.pop())


def test_wstable_matches_paths_with_or_without_slashes():
    table = WsTable()
    sentinel = object()
    table.routes["/ws/a"] = sentinel  # type: ignore[assignment]
    assert table.match("ws/a") is sentinel
    assert table.match("/ws/a/") is sentinel
    assert table.match("ws/b") is None


# ============================================================ client-side unit tests (queue only)


async def test_queue_keeps_order_and_counts_while_disconnected(parked_client_loop, new_node):
    h = new_node({"mode": "client", "url": "ws://127.0.0.1:1/"})
    await h.start()
    for payload in ["a", {"b": 2}, b"\x03"]:
        await h.input({"payload": payload})
    assert list(h.node._backlog) == ["a", '{"b": 2}', b"\x03"]
    assert h.status == {"color": "red", "text": "disconnected — 3 queued"}


@pytest.mark.parametrize("url", ["WS://host:1", "Wss://host/x"])
def test_client_url_scheme_is_case_insensitive(url: str) -> None:
    assert WebSocketNode.Config(mode="client", url=url).url == url
