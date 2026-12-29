"""HTTP in / response / request.

`HTTP in` registers a route in the runtime's HTTP table; the server's
middleware dispatches matching requests to it and waits for an
`HTTP response` node to answer (or times out with 504).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import Field, field_validator

from ..jsonutil import dumps
from ..node import Msg, Node, SendFn
from ._retry import retries_field, retry_delay_field, wait_after

RESPONSE_TIMEOUT = 30.0
# HTTP in endpoints need no account: what one caller can make the server hold is bounded
DEFAULT_MAX_BODY = 10 * 1024 * 1024  # bytes of request body (WIREFLY_HTTP_MAX_BODY)
DEFAULT_MAX_PENDING = 256  # requests read or waiting for their answer at once (WIREFLY_HTTP_MAX_PENDING)

log = logging.getLogger("wirefly.http")


def _env_limit(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value <= 0:
        log.warning("%s=%r is not a positive whole number: using %d", name, raw, default)
        return default
    return value


def max_body() -> int:
    """Largest request body an HTTP in endpoint accepts, in bytes; larger ones get 413."""
    return _env_limit("WIREFLY_HTTP_MAX_BODY", DEFAULT_MAX_BODY)


def max_pending() -> int:
    """Most requests HTTP in endpoints hold at once; more get 503."""
    return _env_limit("WIREFLY_HTTP_MAX_PENDING", DEFAULT_MAX_PENDING)


class BodyTooLarge(Exception):
    """The request body exceeds max_body()."""


async def read_body(request: Any, limit: int) -> bytes:
    """Read a request body, refusing it as soon as it exceeds `limit` bytes (never held whole first)."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise BodyTooLarge
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


RETRIED = {408, 429, 500, 502, 503, 504}  # answers that may be better a little later


@dataclass
class HttpReply:
    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


class HttpTable:
    """Routes registered by HTTP in nodes + requests waiting for a response."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], HttpIn] = {}
        self.pending: dict[str, asyncio.Future[HttpReply]] = {}
        self.busy = 0  # requests being read or waiting for their answer (bounded by max_pending())

    def match(self, method: str, path: str) -> HttpIn | None:
        return self.routes.get((method.upper(), path.rstrip("/") or "/"))


def http_table(node: Node) -> HttpTable:
    rt = node._rt
    table = rt.services.get("http")
    if table is None:
        table = rt.services["http"] = HttpTable()

        # a node failing while handling a request answers it now (500), not after the timeout
        def on_error(src: Node, exc: Exception, msg: Msg | None) -> None:
            msgid = (msg or {}).get("_msgid")
            fut = table.pending.get(msgid) if isinstance(msgid, str) else None
            if fut is not None and not fut.done():
                fut.set_result(HttpReply(500, {"error": f"{type(exc).__name__}: {exc}", "node": src.name}))

        rt.error_hooks.append(on_error)
    return table


class HttpIn(Node):
    """Creates an HTTP endpoint.

    Makes the flow answer HTTP requests: each request sends one message into the flow, and the caller
    waits until an **HTTP response** node answers it.

    ### Outputs
    - **Output** — one message per request. `payload` is the request body (see **Details**), and `req`
      holds `method`, `path`, `query` and `headers`. The message keeps its `_msgid`, which is how the answer finds the request.

    ### Configuration
    - **Method** — `GET` (default), `POST`, `PUT` or `DELETE`.
    - **URL** — the path to serve, starting with `/`, e.g. `/hook` (default). Paths under `/api/` are
      reserved for Wirefly and refused.

    ### Details
    - Status under the node: green with the route, e.g. `GET /hook`. A route already used by another node
      (same method and URL) stops the node with a red status.
    - The URL must match exactly (a trailing slash is ignored), and so must the method.
    - Request body: for `GET`, `payload` is the query string as an object. For a JSON body, `payload` is the
      parsed JSON (invalid JSON stays text). For `text/*` and form bodies, it is text. Other bodies are bytes.
    - If no **HTTP response** node answers within 30 seconds, the caller gets `504` with
      `{"error": "no HTTP response node answered in time"}`.
    - If a node fails while handling the request, the caller gets `500` with the error text and the node name.
    - Limits, for every HTTP in endpoint together: a body over 10 MB gets `413`, and while 256 requests are
      already waiting for their answer, a new one gets `503` with `Retry-After`. The environment variables
      `WIREFLY_HTTP_MAX_BODY` (bytes) and `WIREFLY_HTTP_MAX_PENDING` change them.
    - Example: a `POST /hook` with the body `{"temp": 21.5}` gives this message:

    ```json
    {
      "_msgid": "4f1c9a2e",
      "payload": {"temp": 21.5},
      "req": {"method": "POST", "path": "/hook", "query": {}, "headers": {"content-type": "application/json"}}
    }
    ```
    """

    type = "http-in"
    label = "HTTP in"
    category = "network"
    icon = "globe"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        method: Literal["GET", "POST", "PUT", "DELETE"] = Field(default="GET", title="Method")
        url: str = Field(default="/hook", title="URL", description="/api/… is reserved for Wirefly itself.")

        @field_validator("url")
        @classmethod
        def _not_reserved(cls, v: str) -> str:
            path = "/" + v.strip().strip("/")
            if path == "/api" or path.startswith("/api/"):
                raise ValueError("URLs under /api/ are reserved for Wirefly")
            return v.strip()

    def _key(self) -> tuple[str, str]:
        url = "/" + self.config.url.strip().strip("/")
        return (self.config.method, url)

    async def on_start(self) -> None:
        table = http_table(self)
        key = self._key()
        if key in table.routes and table.routes[key] is not self:
            self.status("red", f"{key[0]} {key[1]} already used")
            raise ValueError(f"route {key[0]} {key[1]} already registered")
        table.routes[key] = self
        self.status("green", f"{key[0]} {key[1]}")

    async def on_stop(self) -> None:
        table = http_table(self)
        if table.routes.get(self._key()) is self:
            del table.routes[self._key()]

    async def handle(self, req: dict[str, Any], payload: Any) -> HttpReply:
        """Called by the server middleware."""
        msg = self.new_message(payload, "", req=req)
        fut: asyncio.Future[HttpReply] = asyncio.get_running_loop().create_future()
        table = http_table(self)
        table.pending[msg["_msgid"]] = fut
        try:
            await self.send(msg)
            return await asyncio.wait_for(fut, RESPONSE_TIMEOUT)
        except TimeoutError:
            return HttpReply(504, {"error": "no HTTP response node answered in time"})
        finally:
            table.pending.pop(msg["_msgid"], None)


class HttpResponse(Node):
    """Sends the response to an HTTP in request.

    Answers the request that produced the message it receives. Use it at the end of a flow that starts
    with an **HTTP in** node. The message must keep its `_msgid`.

    ### Inputs
    - `payload` — the response body: text is sent as text, an object or a list as JSON, bytes as they are,
      and numbers, booleans and `null` as JSON.
    - `statusCode` — optional; overrides **Status code** for this response.
    - `headers` — optional object of response headers, e.g. `{"Cache-Control": "no-store"}`.

    ### Configuration
    - **Status code** — HTTP status sent back, from 100 to 599. Default 200.

    ### Details
    - This node has no output: the response goes straight back to the caller.
    - Only one answer is possible per request. A second message for the same request, or a message whose
      request has already timed out (after 30 seconds), is an error (`RuntimeError: no pending HTTP request ...`).
      A Catch node gets the error.
    - A message that does not come from **HTTP in** is an error too.
    - A `statusCode` that is not a number, or not between `100` and `599`, is an error: the caller gets `500`.
    - Example: a **Change** node placed before this node sets `msg.statusCode` to `404` and `msg.payload` to
      `{"error": "unknown sensor"}`, which gives a 404 JSON answer.
    """

    type = "http-response"
    label = "HTTP response"
    category = "network"
    icon = "reply"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        status: int = Field(default=200, title="Status code", ge=100, le=599)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        msgid = msg.get("_msgid")
        fut = http_table(self).pending.get(msgid) if isinstance(msgid, str) else None
        if fut is None or fut.done():
            raise RuntimeError("no pending HTTP request for this message (was it from an HTTP in node?)")
        raw = msg.get("statusCode")
        if raw is None:
            status = self.config.status
        else:
            try:
                status = int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"msg.statusCode must be an HTTP status code, got {raw!r}") from None
            if not 100 <= status <= 599:
                raise ValueError(f"msg.statusCode must be between 100 and 599, got {status}")
        headers = msg.get("headers") if isinstance(msg.get("headers"), dict) else {}
        fut.set_result(HttpReply(status, msg.get("payload"), headers))


class HttpRequest(Node):
    """Calls an HTTP API.

    Sends an HTTP request to a web service and sends the response into the flow. The URL, method, query
    parameters and headers can be changed for each message.

    ### Inputs
    - `payload` — the request body for `POST` and `PUT`: objects, lists and booleans are sent as JSON,
      bytes as they are, other values as text. Ignored for `GET` and `DELETE`.
    - `url`, `method`, `params`, `headers` — optional; they override the settings for this message. `params`
      (an object) is added to the query string, and `headers` (an object) is sent with the request.

    ### Outputs
    - **Output** — the message with `payload` set to the response body (see **Return**), `statusCode` set to
      the HTTP status (e.g. `200`), and `responseHeaders` set to an object of the response headers.

    ### Configuration
    - **Method** — `GET` (default), `POST`, `PUT` or `DELETE`.
    - **URL** — the address of the API. Default: the Open-Meteo forecast API.
    - **Return** — `json` (default) parses the body; if it is not JSON, the text is returned. `text` returns the
      body as text. `bytes` returns the raw bytes.
    - **Timeout (s)** — how long each network step (connecting, reading, writing) may take, in seconds.
      Greater than 0. Default 10.
    - **Retries** — how many more times to try when the service cannot be reached or answers that it is in trouble: `0`
      (default, never) to 10.
    - **First delay (s)** — the wait before the first retry, twice as long before each next one, up to an hour.
      Default 5: 5 s, 10 s, 20 s…

    ### Details
    - Status under the node: blue `requesting…` while waiting, then the HTTP status such as `200 OK`
      (green for a 2xx answer, red otherwise).
    - If no answer is received (connection refused, timeout, DNS failure…), the status shows the error name
      (such as `ConnectTimeout`), no message is sent, and a Catch node gets the error.
    - An error status such as `404` is not an error: the message is sent on the output with `statusCode` set,
      and only the status is red.
    - Redirects are followed.
    - Retried: no answer (refused, timeout, DNS failure…), and the statuses `408`, `429`, `500`, `502`, `503` and `504`. A longer
      wait asked by the service (`Retry-After`) is respected, up to an hour. Any other answer, such as `404`, is final. After the
      last try, the answer or the error is handled as without retries.
    - The next messages wait during the retries. A `POST` whose answer was lost may have been received: retried, it
      is sent twice. Only retry what the service can receive twice.
    - Example: `msg.url` set to `https://api.example.com/items` and `msg.params` set to `{"page": 2}` request
      `https://api.example.com/items?page=2`.
    """

    type = "http-request"
    label = "HTTP request"
    category = "network"
    icon = "arrow-down-up"

    class Config(Node.Config):
        method: Literal["GET", "POST", "PUT", "DELETE"] = Field(default="GET", title="Method")
        url: str = Field(default="https://api.open-meteo.com/v1/forecast", title="URL")
        parse: Literal["json", "text", "bytes"] = Field(default="json", title="Return")
        timeout: float = Field(default=10, title="Timeout (s)", gt=0)
        retries: int = retries_field()
        retry_delay: float = retry_delay_field()

    async def on_start(self) -> None:
        self._client = httpx.AsyncClient(timeout=self.config.timeout, follow_redirects=True)

    async def on_stop(self) -> None:
        await self._client.aclose()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        url = str(msg.get("url") or self.config.url)
        method = str(msg.get("method") or self.config.method).upper()
        kwargs: dict[str, Any] = {}
        if isinstance(msg.get("params"), dict):
            kwargs["params"] = msg["params"]
        if isinstance(msg.get("headers"), dict):
            kwargs["headers"] = msg["headers"]
        if method in ("POST", "PUT"):
            p = msg.get("payload")
            if isinstance(p, dict | list | bool):
                # JSON body (True → true, like MQTT out); nested bytes/NaN handled (see jsonutil)
                kwargs["content"] = dumps(p).encode()
                kwargs.setdefault("headers", {})
                kwargs["headers"] = {"content-type": "application/json", **kwargs["headers"]}
            elif isinstance(p, bytes):
                kwargs["content"] = p
            elif p is not None:
                kwargs["content"] = str(p).encode("utf-8", errors="replace")
        try:
            resp = await self._request(method, url, kwargs)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError) as exc:
            # InvalidURL is not an HTTPError; bad params/headers raise ValueError/TypeError
            self.status("red", type(exc).__name__)
            raise
        if self.config.parse == "json":
            try:
                body: Any = resp.json()
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = resp.text
        elif self.config.parse == "text":
            body = resp.text
        else:
            body = resp.content
        self.status("green" if resp.is_success else "red", f"{resp.status_code} {resp.reason_phrase}")
        msg["payload"] = body
        msg["statusCode"] = resp.status_code
        msg["responseHeaders"] = dict(resp.headers)
        await send(msg)

    async def _request(self, method: str, url: str, kwargs: dict[str, Any]) -> httpx.Response:
        retries = self.config.retries
        for tried in range(1, retries + 2):
            self.status("blue", "requesting…")
            asked = 0.0
            try:
                resp = await self._client.request(method, url, **kwargs)
            except (httpx.UnsupportedProtocol, httpx.LocalProtocolError):
                raise  # the request itself is wrong
            except httpx.TransportError as exc:
                if tried > retries:
                    raise
                problem = type(exc).__name__
            else:
                if tried > retries or resp.status_code not in RETRIED:
                    return resp
                problem = str(resp.status_code)
                after = resp.headers.get("retry-after", "")
                asked = float(after) if after.isascii() and after.isdigit() else 0.0
            delay = wait_after(tried, self.config.retry_delay, asked)
            self.status("yellow", f"{problem}: retry {tried}/{retries} in {delay:g} s")
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")


NODES = [HttpIn, HttpResponse, HttpRequest]
