"""WebSocket node — server endpoint on the runtime, or client of a remote server.

Server mode: `ws://<runtime>/<path>`. Every message received from a client is
emitted with `msg["_session"] = {"id": ...}`; an incoming message is sent back
to that session if `_session` is set, otherwise broadcast to every client.

Client mode: connects to `url`, reconnects automatically, queues outgoing
messages while disconnected (like MQTT out).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import deque
from typing import Any, Literal

from pydantic import model_validator
from starlette.websockets import WebSocket as StarletteWebSocket
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import ClientConnection, connect

from ..jsonutil import dumps
from ..node import Field, Msg, Node, SendFn

RECONNECT_DELAY = 3.0
BACKLOG = 100


def encode(payload: Any) -> str | bytes:
    """bytes as a binary frame, str as-is, anything else as JSON text."""
    if isinstance(payload, bytes | bytearray):
        return bytes(payload)
    if isinstance(payload, str):
        return payload
    return dumps(payload)


def decode(data: str | bytes, mode: str) -> Any:
    if mode == "bytes":
        return data if isinstance(data, bytes) else data.encode()
    if isinstance(data, bytes):
        try:
            data = data.decode()
        except UnicodeDecodeError:
            if mode == "json":
                raise ValueError("frame is not valid UTF-8, so it cannot be JSON") from None
            return data
    if mode == "text":
        return data
    try:
        return json.loads(data)
    except ValueError:
        if mode == "json":
            raise
        return data


class WsTable:
    """Paths served by WebSocket nodes in server mode."""

    def __init__(self) -> None:
        self.routes: dict[str, WebSocketNode] = {}

    def match(self, path: str) -> WebSocketNode | None:
        return self.routes.get("/" + path.strip("/"))


def ws_table(node: Node) -> WsTable:
    return node._rt.services.setdefault("ws", WsTable())


class WebSocketNode(Node):
    """Connects to or serves a WebSocket.

    **Client** mode connects to a WebSocket server, such as a device or another service. **Server** mode
    opens a WebSocket endpoint on Wirefly that other clients connect to. Messages flow both ways.

    ### Inputs
    - `payload` — sent to the peer: text as a text frame, bytes as a binary frame, other values as JSON.
      In **server** mode, a message carrying `_session` (copied from an incoming message) goes to that
      client only; without it, the message goes to every connected client.

    ### Outputs
    - **Output** — one message per received frame, with `payload` decoded as set by **Output**. In
      **server** mode, `_session` holds the `id` of the client, so a reply can be sent back to it.

    ### Configuration
    - **Mode** — `client` (default) or `server`.
    - **URL** — required. In client mode, the `ws://` or `wss://` address of the server, e.g. `ws://192.168.1.20:8080/stream`.
      In server mode, the path to serve, e.g. `/ws/data`; clients connect to `ws://<Wirefly>/ws/data`.
      The path `/` and paths under `/api/` are reserved.
    - **Output** — how received frames are decoded: `auto` (default) parses JSON when valid, else text, and
      keeps bytes when the frame is not UTF-8; `text` text; `json` parsed JSON; `bytes` the raw bytes.

    ### Details
    - Client status: yellow `connecting…`, green `connected`, red `disconnected — N queued`. A new attempt
      is made every 3 seconds.
    - In client mode, outgoing messages are queued while disconnected (the last 100; the oldest are dropped
      first) and sent in order when the connection is back.
    - Server status: grey `/ws/data · 0 clients`, or green when clients are connected (`· 2 clients`).
    - In server mode, a message without `_session` is dropped when no client is connected; nothing is queued.
    - In server mode, a reply to a session that has disconnected is an error (a Catch node gets it).
    - In `json` mode, a frame that is not valid JSON is an error and is dropped.
    - Example (server mode, path `/ws/data`): a client sends `{"cmd": "ping"}`, and the node emits `payload`
      `{"cmd": "ping"}` with `_session` `{"id": "a1b2c3d4"}`. A reply that keeps this `_session` goes back to that client only.
    """

    type = "websocket"
    label = "WebSocket"
    category = "network"
    icon = "cable"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        mode: Literal["client", "server"] = Field(default="client", title="Mode")
        url: str = Field(
            default="ws://localhost:8080",
            title="URL",
            check="required",
            hint="Client: ws:// or wss:// address. Server: a path such as /ws/data.",
        )
        output: Literal["auto", "text", "json", "bytes"] = Field(default="auto", title="Output")

        @model_validator(mode="after")
        def _check_url(self) -> WebSocketNode.Config:
            url = self.url.strip()
            if self.mode == "client":
                if not url.lower().startswith(("ws://", "wss://")):
                    raise ValueError("client URL must start with ws:// or wss://")
            else:
                path = "/" + url.strip("/")
                if "://" in url:
                    raise ValueError("server mode expects a path such as /ws/data, not a full URL")
                if path == "/" or path == "/api" or path.startswith("/api/"):
                    raise ValueError("server path must not be / or under /api/ (reserved for Wirefly)")
            return self

    # ---------------------------------------------------------------- start/stop

    async def on_start(self) -> None:
        self._clients: dict[str, StarletteWebSocket] = {}
        self._stopped = False
        self._conn: ClientConnection | None = None
        self._backlog: deque[str | bytes] = deque(maxlen=BACKLOG)
        if self.config.mode == "server":
            table = ws_table(self)
            path = self.path
            if path in table.routes and table.routes[path] is not self:
                self.status("red", f"{path} already used")
                raise ValueError(f"WebSocket path {path} already registered")
            table.routes[path] = self
            self._show_clients()
        else:
            self.status("yellow", "connecting…")
            self.create_task(self._client_loop())

    async def on_stop(self) -> None:
        self._stopped = True
        if self.config.mode == "server":
            table = ws_table(self)
            if table.routes.get(self.path) is self:
                del table.routes[self.path]
            for ws in list(self._clients.values()):
                try:
                    await ws.close(code=1001)
                except Exception:  # noqa: BLE001 - already gone
                    pass
            self._clients.clear()
        elif self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def path(self) -> str:
        return "/" + self.config.url.strip().strip("/")

    # -------------------------------------------------------------- server mode

    async def handle(self, socket: StarletteWebSocket) -> None:
        """Called by the server for each connection on our path."""
        await socket.accept()
        sid = uuid.uuid4().hex[:8]
        self._clients[sid] = socket
        self._show_clients()
        try:
            while True:
                frame = await socket.receive()
                if frame["type"] == "websocket.disconnect":
                    break
                data = frame.get("text") if frame.get("text") is not None else frame.get("bytes")
                if data is None:
                    continue
                await self._emit(data, {"_session": {"id": sid}})
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.pop(sid, None)
            if not self._stopped:  # a removed node must not bring its status back
                self._show_clients()

    def _show_clients(self) -> None:
        n = len(self._clients)
        self.status("green" if n else "grey", f"{self.path} · {n} client{'s' if n != 1 else ''}")

    # -------------------------------------------------------------- client mode

    async def _client_loop(self) -> None:
        while True:
            try:
                async with connect(self.config.url, open_timeout=10) as conn:
                    while self._backlog:  # flush in order before accepting new sends
                        await conn.send(self._backlog[0])
                        self._backlog.popleft()
                    self._conn = conn
                    self.status("green", "connected")
                    try:
                        async for data in conn:
                            await self._emit(data, {})
                    finally:
                        self._conn = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - OSError, WebSocketException, ValueError (bad port)…
                self.log.info("websocket %s: %s", self.config.url, exc)
            self.status("red", f"disconnected{f' — {len(self._backlog)} queued' if self._backlog else ''}")
            await asyncio.sleep(RECONNECT_DELAY)

    # ---------------------------------------------------------------- messages

    async def _emit(self, data: str | bytes, extra: dict[str, Any]) -> None:
        try:
            payload = decode(data, self.config.output)
        except ValueError as exc:
            self._rt.report_error(self, exc, None)
            return
        await self.send(self.new_message(payload, "", **extra))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        data = encode(msg.get("payload"))
        if self.config.mode == "client":
            if self._conn is None:
                self._backlog.append(data)
                self.status("red", f"disconnected — {len(self._backlog)} queued")
                return
            await self._conn.send(data)
            return
        session = msg.get("_session")
        sid = session.get("id") if isinstance(session, dict) else None
        if sid is not None:
            ws = self._clients.get(sid)
            if ws is None:
                raise ConnectionError(f"WebSocket session {sid} is closed")
            targets = [ws]
        else:
            targets = list(self._clients.values())
        for ws in targets:
            try:
                if isinstance(data, bytes):
                    await ws.send_bytes(data)
                else:
                    await ws.send_text(data)
            except Exception:  # noqa: BLE001 - client went away between check and send
                continue


NODES = [WebSocketNode]
