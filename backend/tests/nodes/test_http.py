"""Tests for the HTTP nodes (wirefly.nodes.http): HttpIn, HttpResponse, HttpRequest.

HttpRequest is unit-tested with `httpx.MockTransport`. HttpIn and HttpResponse are tested
through `create_app` + FastAPI `TestClient` (ASGI in-process, no socket) and through
direct `handle()` calls. No network is ever used.

Sections follow the checklist in tests/README.md:
1 metadata & schema, 2 config validation, 3 happy path per mode, 4 input edge cases,
5 message preservation, 6 errors, 7 status, 8 lifecycle, 9 timing (response timeout),
10 integration through a real Runtime / the HTTP server.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from wirefly.nodes import http as http_mod
from wirefly.nodes.http import HttpIn, HttpReply, HttpRequest, HttpResponse
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app
from wirefly.testing import NodeHarness

REG = default_registry()


# ----------------------------------------------------------------- helpers


class HttpHarness(NodeHarness):
    """NodeHarness that also provides the `services` table the HTTP route table lives in."""

    def __init__(self, cls: type, config: dict[str, Any] | None = None, services: dict[str, Any] | None = None,
                 node_id: str = "n1") -> None:
        super().__init__(cls, config, node_id)  # type: ignore[arg-type]
        self.rt.services = {} if services is None else services
        self.stopped = False

    async def start(self) -> None:
        self.stopped = False
        await super().start()

    async def stop(self) -> None:
        if not self.stopped:
            self.stopped = True
            await super().stop()


@pytest.fixture
async def new_node():
    made: list[HttpHarness] = []

    def factory(cls: type, config: dict[str, Any] | None = None, services: dict[str, Any] | None = None,
                node_id: str = "n1") -> HttpHarness:
        h = HttpHarness(cls, config, services, node_id)
        made.append(h)
        return h

    yield factory
    for h in made:
        await h.stop()


@pytest.fixture(autouse=True)
def safety_response_timeout(monkeypatch):
    """A flow that never answers must not hang the suite. Tests that need a short timeout override it."""
    monkeypatch.setattr(http_mod, "RESPONSE_TIMEOUT", 2.0)


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


async def request_node(new_node: Callable[..., HttpHarness], handler: Callable[[httpx.Request], Any],
                       config: dict[str, Any] | None = None) -> HttpHarness:
    """An HttpRequest node whose HTTP client is replaced by one backed by `httpx.MockTransport`."""
    h = new_node(HttpRequest, config)
    await h.start()
    await h.node._client.aclose()
    # same redirect policy as on_start (follow_redirects=True), only the transport differs
    h.node._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return h


class Recorder:
    """A MockTransport handler that records every request and answers with a fixed response."""

    def __init__(self, status: int = 200, **response_kwargs: Any) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status
        self.kwargs = response_kwargs

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, **self.kwargs)


async def until(pred: Callable[[], Any], timeout: float = 0.5) -> None:
    """Poll `pred` until true. Returns at once when it already holds; only a broken test waits the full timeout."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.001)


def wait_sync(pred: Callable[[], Any], timeout: float = 0.5) -> None:
    """Synchronous counterpart of `until`, for TestClient tests."""
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached in time")
        time.sleep(0.005)


def only_sent(h: NodeHarness) -> tuple[int, dict[str, Any]]:
    assert len(h.sent) == 1, h.sent
    return h.sent[0]


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict[str, Any]]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


def put_flows(client: TestClient, nodes: list[tuple[str, str, dict[str, Any]]],
              edges: list[tuple[str, int, str]] = ()) -> dict[str, Any]:
    """Deploy one tab through the editor API. `edges` are (source, output, target)."""
    body = {
        "tabs": [
            {
                "id": "t1",
                "label": "Tab",
                "nodes": [{"id": i, "type": t, "config": c} for i, t, c in nodes],
                "edges": [{"source": s, "output": o, "target": d} for s, o, d in edges],
            }
        ]
    }
    r = client.put("/api/flows", json=body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def api(tmp_path):
    app = create_app(tmp_path, registry=REG)
    with TestClient(app) as client:
        yield client, app


ROUTE_GET_HELLO = [("in", "http-in", {"method": "GET", "url": "/hello"}), ("out", "http-response", {})]
ROUTE_GET_HELLO_EDGES = [("in", 0, "out")]


# ------------------------------------------------ 1. metadata & schema


def test_http_in_describe() -> None:
    d = HttpIn.describe()
    assert (d["type"], d["label"], d["category"]) == ("http-in", "HTTP in", "network")
    assert (d["inputs"], d["outputs"], d["widget"]) == (0, 1, None)
    assert d["config"] == HttpIn.Config.model_json_schema()


def test_http_response_describe() -> None:
    d = HttpResponse.describe()
    assert (d["type"], d["label"], d["category"]) == ("http-response", "HTTP response", "network")
    assert (d["inputs"], d["outputs"]) == (1, 0)


def test_http_request_describe() -> None:
    d = HttpRequest.describe()
    assert (d["type"], d["label"], d["category"]) == ("http-request", "HTTP request", "network")
    assert (d["inputs"], d["outputs"]) == (1, 1)


@pytest.mark.parametrize("cls", [HttpIn, HttpResponse, HttpRequest])
def test_every_schema_field_has_a_title_and_a_default(cls) -> None:
    props = cls.Config.model_json_schema()["properties"]
    assert "name" in props
    for field, prop in props.items():
        assert prop.get("title"), f"{field} has no title"
        assert "default" in prop, f"{field} has no default"


def test_http_in_defaults() -> None:
    cfg = HttpIn.Config()
    assert (cfg.method, cfg.url) == ("GET", "/hook")


def test_http_request_defaults() -> None:
    cfg = HttpRequest.Config()
    assert (cfg.method, cfg.parse, cfg.timeout) == ("GET", "json", 10)


@pytest.mark.parametrize("cls", [HttpIn, HttpResponse, HttpRequest])
def test_default_config_is_valid(cls) -> None:
    assert cls.Config().name == ""


# ------------------------------------------------ 2. config validation


@pytest.mark.parametrize("method", ["PATCH", "HEAD", "get", ""])
def test_http_in_unknown_method_is_rejected(method) -> None:
    with pytest.raises(ValidationError):
        HttpIn.Config(method=method)


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_http_in_supported_methods_are_accepted(method) -> None:
    assert HttpIn.Config(method=method).method == method


@pytest.mark.parametrize("status", [99, 600, -1, "abc"])
def test_http_response_status_out_of_bounds_is_rejected(status) -> None:
    with pytest.raises(ValidationError):
        HttpResponse.Config(status=status)


@pytest.mark.parametrize("status", [100, 200, 599])
def test_http_response_status_bounds_are_accepted(status) -> None:
    assert HttpResponse.Config(status=status).status == status


@pytest.mark.parametrize("method", ["PATCH", "OPTIONS"])
def test_http_request_unknown_method_is_rejected(method) -> None:
    with pytest.raises(ValidationError):
        HttpRequest.Config(method=method)


@pytest.mark.parametrize("parse", ["xml", "JSON", ""])
def test_http_request_unknown_parse_mode_is_rejected(parse) -> None:
    with pytest.raises(ValidationError):
        HttpRequest.Config(parse=parse)


@pytest.mark.parametrize("parse", ["json", "text", "bytes"])
def test_http_request_parse_modes_are_accepted(parse) -> None:
    assert HttpRequest.Config(parse=parse).parse == parse


@pytest.mark.parametrize("timeout", [0, -1, "abc"])
def test_http_request_timeout_must_be_positive(timeout) -> None:
    with pytest.raises(ValidationError):
        HttpRequest.Config(timeout=timeout)


def test_http_request_tiny_positive_timeout_is_accepted() -> None:
    assert HttpRequest.Config(timeout=0.001).timeout == 0.001


# ------------------------------------------------ 3. happy path: HttpRequest, every mode


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
async def test_config_method_is_used(new_node, method) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": method, "url": "https://api.test/v1", "parse": "text"})
    await h.input({"payload": None})
    assert rec.requests[0].method == method
    assert str(rec.requests[0].url) == "https://api.test/v1"


async def test_msg_method_overrides_config_and_is_case_insensitive(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": "GET", "url": "https://api.test/x", "parse": "text"})
    await h.input({"method": "delete", "payload": None})
    assert rec.requests[0].method == "DELETE"


async def test_msg_url_overrides_config_url(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"url": "https://api.test/config", "parse": "text"})
    await h.input({"url": "https://api.test/from-msg"})
    assert str(rec.requests[0].url) == "https://api.test/from-msg"


async def test_msg_params_become_the_query_string(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"url": "https://api.test/search", "parse": "text"})
    await h.input({"params": {"q": "soup", "n": 2}})
    url = rec.requests[0].url
    assert url.params["q"] == "soup"
    assert url.params["n"] == "2"


async def test_msg_headers_are_sent(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"url": "https://api.test/x", "parse": "text"})
    await h.input({"headers": {"X-Token": "abc"}})
    assert rec.requests[0].headers["x-token"] == "abc"


@pytest.mark.parametrize("method", ["POST", "PUT"])
@pytest.mark.parametrize("payload", [{"sku": 7, "tags": ["a"]}, [1, "two", None]])
async def test_dict_and_list_payloads_are_sent_as_json(new_node, method, payload) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": method, "url": "https://api.test/x", "parse": "text"})
    await h.input({"payload": payload})
    sent = rec.requests[0]
    assert sent.method == method
    assert json.loads(sent.content) == payload
    assert sent.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b"\x00\x01\xff", b"\x00\x01\xff"),  # bytes go out as they are
        ("hello", b"hello"),  # text is UTF-8 encoded
        ("héllo ☃", "héllo ☃".encode()),  # unicode text
        (42, b"42"),
        (1.5, b"1.5"),
        ("", b""),
        (None, b""),  # nothing to send
    ],
)
async def test_non_json_payloads_are_sent_as_the_raw_body(new_node, payload, expected) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": "POST", "url": "https://api.test/x", "parse": "text"})
    await h.input({"payload": payload})
    assert rec.requests[0].content == expected


async def test_get_requests_never_carry_a_body(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": "GET", "url": "https://api.test/x", "parse": "text"})
    await h.input({"payload": {"ignored": True}})
    assert rec.requests[0].content == b""


async def test_redirects_are_followed(new_node) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/old":
            return httpx.Response(302, headers={"location": "https://api.test/new"})
        return httpx.Response(200, json={"at": req.url.path})

    h = await request_node(new_node, handler, {"url": "https://api.test/old"})
    await h.input({"payload": None})
    assert only_sent(h)[1]["payload"] == {"at": "/new"}
    assert only_sent(h)[1]["statusCode"] == 200


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"temp": 21}', {"temp": 21}),
        (b"[1, 2]", [1, 2]),
        (b"42", 42),
        (b"not json", "not json"),  # invalid JSON falls back to text
        (b"", ""),  # empty body (e.g. 204) falls back to text too
    ],
)
async def test_parse_json_returns_parsed_or_text(new_node, body, expected) -> None:
    h = await request_node(new_node, Recorder(200, content=body), {"parse": "json"})
    await h.input({"payload": None})
    assert only_sent(h)[1]["payload"] == expected


async def test_parse_text_returns_the_body_as_a_string(new_node) -> None:
    h = await request_node(new_node, Recorder(200, content='{"temp": 21} température'.encode()), {"parse": "text"})
    await h.input({"payload": None})
    assert only_sent(h)[1]["payload"] == '{"temp": 21} température'


async def test_parse_bytes_returns_the_raw_body(new_node) -> None:
    h = await request_node(new_node, Recorder(200, content=b'{"temp": 21}'), {"parse": "bytes"})
    await h.input({"payload": None})
    assert only_sent(h)[1]["payload"] == b'{"temp": 21}'


async def test_status_and_response_headers_are_stored_on_the_message(new_node) -> None:
    h = await request_node(
        new_node,
        Recorder(201, text="created", headers={"X-Trace": "abc"}),
        {"parse": "text"},
    )
    await h.input({"payload": None})
    _, msg = only_sent(h)
    assert msg["statusCode"] == 201
    assert msg["responseHeaders"]["x-trace"] == "abc"
    assert msg["responseHeaders"]["content-length"] == str(len("created"))


@pytest.mark.parametrize(
    ("code", "color", "text"),
    [(200, "green", "200 OK"), (204, "green", "204 No Content"), (404, "red", "404 Not Found"), (500, "red", "500 Internal Server Error")],
)
async def test_status_is_green_for_2xx_and_red_otherwise(new_node, code, color, text) -> None:
    h = await request_node(new_node, Recorder(code, text=""), {"parse": "text"})
    await h.input({"payload": None})
    assert h.status == {"color": color, "text": text}


async def test_error_status_still_forwards_the_response(new_node) -> None:
    h = await request_node(new_node, Recorder(404, json={"error": "nope"}))
    await h.input({"payload": None})
    _, msg = only_sent(h)
    assert msg["payload"] == {"error": "nope"}
    assert msg["statusCode"] == 404


async def test_status_is_blue_while_the_request_is_in_flight(new_node) -> None:
    seen: list[Any] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(h.status)  # `h` is assigned below, before any request runs
        return httpx.Response(200, text="ok")

    h = await request_node(new_node, handler, {"parse": "text"})
    await h.input({"payload": None})
    assert seen == [{"color": "blue", "text": "requesting…"}]
    assert h.status == {"color": "green", "text": "200 OK"}


# ------------------------------------------------ 4. input edge cases (HttpRequest)


async def test_message_without_payload_sends_a_bodiless_post(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"method": "POST", "url": "https://api.test/x", "parse": "text"})
    await h.input({"topic": "t"})
    assert rec.requests[0].content == b""


async def test_non_dict_params_and_headers_are_ignored(new_node) -> None:
    rec = Recorder(200, text="ok")
    h = await request_node(new_node, rec, {"url": "https://api.test/x", "parse": "text"})
    await h.input({"params": "a=1", "headers": ["X-A: 1"]})
    assert rec.requests[0].url.query == b""
    assert "x-a" not in rec.requests[0].headers


async def test_relative_url_without_a_base_raises_a_clear_error(new_node) -> None:
    # The node's real client is used on purpose: httpx rejects the URL before any I/O happens.
    h = new_node(HttpRequest, {"url": "/relative"})
    await h.start()
    with pytest.raises(httpx.UnsupportedProtocol, match="http"):
        await h.input({"payload": None})
    assert h.sent == []


# ------------------------------------------------ 5. message preservation (HttpRequest)


async def test_request_keeps_msgid_topic_and_extra_keys_on_output_0(new_node) -> None:
    h = await request_node(new_node, Recorder(200, json={"ok": True}), {"url": "https://api.test/x"})
    msg = {"_msgid": "abc12345", "topic": "weather", "payload": {"q": 1}, "extra": {"x": 1}}
    await h.input(msg)
    out, sent = only_sent(h)
    assert out == 0
    assert sent["_msgid"] == "abc12345"
    assert sent["topic"] == "weather"
    assert sent["extra"] == {"x": 1}
    assert sent["payload"] == {"ok": True}


# ------------------------------------------------ 6. errors (HttpRequest)


@pytest.mark.parametrize("exc", [httpx.ConnectError("refused"), httpx.ReadTimeout("too slow")], ids=["connect", "timeout"])
async def test_transport_errors_propagate_and_send_nothing(new_node, exc) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise exc

    h = await request_node(new_node, handler, {"url": "https://api.test/x"})
    with pytest.raises(httpx.HTTPError):
        await h.input({"payload": None})
    assert h.sent == []


async def test_status_turns_red_after_a_transport_error(new_node) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    h = await request_node(new_node, handler, {"url": "https://api.test/x"})
    with pytest.raises(httpx.ConnectError):
        await h.input({"payload": None})
    assert h.status is not None and h.status["color"] == "red"


async def test_parse_json_falls_back_to_text_for_binary_body(new_node) -> None:
    h = await request_node(new_node, Recorder(200, content=b"\xff\xfe\x00"), {"parse": "json"})
    await h.input({"payload": None})
    (_, msg), = h.sent
    assert isinstance(msg["payload"], str)


# ------------------------------------------------ 7. status (HttpRequest) — covered above; blue/green/red


# ------------------------------------------------ 8. lifecycle


async def test_client_gets_the_configured_timeout_and_redirect_policy(new_node) -> None:
    h = new_node(HttpRequest, {"timeout": 3})
    await h.start()
    assert h.node._client.timeout.read == 3
    assert h.node._client.follow_redirects is True
    await h.stop()
    assert h.node._client.is_closed


async def test_start_stop_start_creates_a_fresh_working_client(new_node) -> None:
    h = new_node(HttpRequest, {"url": "https://api.test/x", "parse": "text"})
    await h.start()
    first = h.node._client
    await h.stop()
    assert first.is_closed
    await h.start()
    second = h.node._client
    assert second is not first and not second.is_closed
    rec = Recorder(200, text="again")
    await second.aclose()
    h.node._client = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    await h.input({"payload": None})
    assert only_sent(h)[1]["payload"] == "again"


async def test_no_request_is_possible_after_stop(new_node) -> None:
    h = await request_node(new_node, Recorder(200, text="ok"), {"url": "https://api.test/x"})
    await h.stop()
    with pytest.raises(RuntimeError):
        await h.input({"payload": None})
    assert h.sent == []


# ------------------------------------------------ 9. timing


# HttpRequest has no timers. Its only timing knob is the httpx timeout, which is checked in the
# lifecycle test above. The response timeout of HttpIn is covered in section 9 of the HttpIn tests below.


# ------------------------------------------------ HttpIn (unit): routes


async def test_http_in_registers_its_route_and_shows_green(new_node) -> None:
    services: dict[str, Any] = {}
    h = new_node(HttpIn, {"method": "GET", "url": "/hello"}, services=services)
    await h.start()
    assert services["http"].match("GET", "/hello") is h.node
    assert h.status == {"color": "green", "text": "GET /hello"}


@pytest.mark.parametrize("url", ["/hello", "hello", "/hello/", "hello/"])
async def test_url_is_normalised_to_a_leading_slash_without_trailing_slash(new_node, url) -> None:
    services: dict[str, Any] = {}
    h = new_node(HttpIn, {"url": url}, services=services)
    await h.start()
    assert services["http"].match("GET", "/hello") is h.node
    assert services["http"].match("GET", "/hello/") is h.node


async def test_route_matching_is_by_method_and_exact_path(new_node) -> None:
    services: dict[str, Any] = {}
    h = new_node(HttpIn, {"method": "POST", "url": "/items"}, services=services)
    await h.start()
    table = services["http"]
    assert table.match("post", "/items") is h.node  # method is case-insensitive
    assert table.match("GET", "/items") is None
    assert table.match("POST", "/items/1") is None
    assert table.match("POST", "/ITEMS") is None


async def test_duplicate_route_is_rejected_with_red_status(new_node) -> None:
    services: dict[str, Any] = {}
    a = new_node(HttpIn, {"url": "/dup"}, services=services, node_id="a")
    await a.start()
    b = new_node(HttpIn, {"url": "/dup"}, services=services, node_id="b")
    with pytest.raises(ValueError, match="route GET /dup already registered"):
        await b.start()
    assert b.status == {"color": "red", "text": "GET /dup already used"}
    assert services["http"].match("GET", "/dup") is a.node


async def test_stop_frees_the_route_for_another_node(new_node) -> None:
    services: dict[str, Any] = {}
    a = new_node(HttpIn, {"url": "/hello"}, services=services, node_id="a")
    b = new_node(HttpIn, {"url": "/hello"}, services=services, node_id="b")
    await a.start()
    with pytest.raises(ValueError):
        await b.start()
    await a.stop()
    assert services["http"].match("GET", "/hello") is None
    await b.start()
    assert services["http"].match("GET", "/hello") is b.node


async def test_stopping_a_node_that_never_registered_keeps_the_owners_route(new_node) -> None:
    services: dict[str, Any] = {}
    owner = new_node(HttpIn, {"url": "/hello"}, services=services, node_id="owner")
    loser = new_node(HttpIn, {"url": "/hello"}, services=services, node_id="loser")
    await owner.start()
    with pytest.raises(ValueError):
        await loser.start()
    await loser.stop()
    assert services["http"].match("GET", "/hello") is owner.node


async def test_start_stop_start_registers_again(new_node) -> None:
    services: dict[str, Any] = {}
    h = new_node(HttpIn, {"url": "/hello"}, services=services)
    await h.start()
    await h.stop()
    assert services["http"].match("GET", "/hello") is None
    await h.start()
    assert services["http"].match("GET", "/hello") is h.node


async def test_handle_emits_the_request_on_output_0_and_waits(new_node) -> None:
    services: dict[str, Any] = {}
    ingress = new_node(HttpIn, {"url": "/x"}, services=services, node_id="in")
    responder = new_node(HttpResponse, {}, services=services, node_id="out")
    await ingress.start()
    await responder.start()
    req = {"method": "GET", "path": "/x", "query": {"n": "1"}, "headers": {"accept": "*/*"}}
    task = asyncio.create_task(ingress.node.handle(req, {"a": 1}))
    await until(lambda: ingress.sent)
    out, msg = only_sent(ingress)
    assert out == 0
    assert msg["payload"] == {"a": 1}
    assert msg["req"] == req
    assert len(msg["_msgid"]) == 8
    assert not task.done()
    await responder.input({**msg, "payload": "done"})
    reply = await task
    assert reply.body == "done"


async def test_concurrent_requests_are_paired_with_their_own_responses(new_node) -> None:
    services: dict[str, Any] = {}
    ingress = new_node(HttpIn, {"url": "/pair"}, services=services, node_id="in")
    responder = new_node(HttpResponse, {}, services=services, node_id="out")
    await ingress.start()
    await responder.start()
    req = {"method": "GET", "path": "/pair", "query": {}, "headers": {}}
    t1 = asyncio.create_task(ingress.node.handle(req, "one"))
    t2 = asyncio.create_task(ingress.node.handle(req, "two"))
    await until(lambda: len(ingress.sent) == 2)
    msg_one, msg_two = ingress.sent[0][1], ingress.sent[1][1]
    # answer in reverse order
    await responder.input({**msg_two, "payload": "reply two"})
    await responder.input({**msg_one, "payload": "reply one"})
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1.body == "reply one"
    assert r2.body == "reply two"


async def test_handle_times_out_with_504_and_forgets_the_request(new_node, monkeypatch) -> None:
    monkeypatch.setattr(http_mod, "RESPONSE_TIMEOUT", 0.1)
    services: dict[str, Any] = {}
    ingress = new_node(HttpIn, {"url": "/slow"}, services=services)
    await ingress.start()
    reply = await ingress.node.handle({"method": "GET", "path": "/slow", "query": {}, "headers": {}}, None)
    assert reply.status == 504
    assert "no HTTP response node answered in time" in reply.body["error"]
    assert services["http"].pending == {}


# ------------------------------------------------ HttpResponse (unit)


async def test_response_without_a_pending_request_raises(new_node) -> None:
    h = new_node(HttpResponse, {})
    with pytest.raises(RuntimeError, match="no pending HTTP request"):
        await h.input({"payload": "x"})
    with pytest.raises(RuntimeError, match="no pending HTTP request"):
        await h.input({"_msgid": "unknown", "payload": "x"})
    assert h.sent == []


async def ask(ingress: HttpHarness, responder: HttpHarness, reply_fields: dict[str, Any]) -> HttpReply:
    """Fire one request at `ingress`, answer it from `responder` with `reply_fields`, return the reply."""
    req = {"method": "GET", "path": "/x", "query": {}, "headers": {}}
    task = asyncio.create_task(ingress.node.handle(req, "request"))
    await until(lambda: ingress.sent)
    _, request_msg = ingress.sent[-1]
    await responder.input({**request_msg, **reply_fields})
    return await task


@pytest.fixture
async def pair(new_node):
    services: dict[str, Any] = {}
    ingress = new_node(HttpIn, {"url": "/x"}, services=services, node_id="in")
    await ingress.start()

    def make_responder(config: dict[str, Any] | None = None) -> HttpHarness:
        return new_node(HttpResponse, config, services=services, node_id="out")

    return ingress, make_responder


@pytest.mark.parametrize(
    ("config", "reply_fields", "expected"),
    [
        ({}, {}, 200),
        ({"status": 404}, {}, 404),
        ({"status": 404}, {"statusCode": 201}, 201),  # message overrides config
        ({}, {"statusCode": "202"}, 202),  # numeric strings are accepted
    ],
)
async def test_status_comes_from_message_or_config(pair, config, reply_fields, expected) -> None:
    ingress, make_responder = pair
    responder = make_responder(config)
    await responder.start()
    reply = await ask(ingress, responder, {"payload": "x", **reply_fields})
    assert reply.status == expected


async def test_headers_from_message_are_forwarded(pair) -> None:
    ingress, make_responder = pair
    responder = make_responder()
    await responder.start()
    reply = await ask(ingress, responder, {"payload": "x", "headers": {"X-A": "1"}})
    assert reply.headers == {"X-A": "1"}


async def test_non_dict_headers_are_replaced_by_an_empty_mapping(pair) -> None:
    ingress, make_responder = pair
    responder = make_responder()
    await responder.start()
    reply = await ask(ingress, responder, {"payload": "x", "headers": "X-A: 1"})
    assert reply.headers == {}


@pytest.mark.parametrize("payload", [{"ok": True}, "text", b"\x00\x01", None])
async def test_body_is_the_message_payload(pair, payload) -> None:
    ingress, make_responder = pair
    responder = make_responder()
    await responder.start()
    reply = await ask(ingress, responder, {"payload": payload})
    assert reply.body == payload


async def test_response_node_has_no_output(pair) -> None:
    ingress, make_responder = pair
    responder = make_responder()
    await responder.start()
    await ask(ingress, responder, {"payload": "x"})
    assert responder.sent == []


async def test_answering_the_same_request_twice_raises(pair) -> None:
    ingress, make_responder = pair
    responder = make_responder()
    await responder.start()
    req = {"method": "GET", "path": "/x", "query": {}, "headers": {}}
    task = asyncio.create_task(ingress.node.handle(req, "request"))
    await until(lambda: ingress.sent)
    _, request_msg = ingress.sent[-1]
    await responder.input({**request_msg, "payload": "first"})
    await task
    with pytest.raises(RuntimeError, match="no pending HTTP request"):
        await responder.input({**request_msg, "payload": "second"})


# ------------------------------------------------ 10. integration


async def test_http_request_in_a_runtime_feeds_the_debug_node(rt: Runtime) -> None:
    await rt.deploy(
        flow(
            nd("req", "http-request", [["dbg"]], url="https://api.test/x", parse="json"),
            nd("dbg", "debug"),
        )
    )
    node = rt.nodes["req"]
    await node._client.aclose()
    node._client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"path": r.url.path, "m": r.method}))
    )
    assert rt.inject("req", {"_msgid": "m1", "payload": {"q": 1}, "method": "POST"}) is True
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert entry["value"]["payload"] == {"path": "/x", "m": "POST"}
    assert entry["value"]["statusCode"] == 200
    assert rt.statuses["req"] == {"color": "green", "text": "200 OK"}


async def test_http_request_failure_in_a_runtime_is_logged_as_error(rt: Runtime) -> None:
    await rt.deploy(flow(nd("req", "http-request", [["dbg"]], url="https://api.test/x"), nd("dbg", "debug")))
    node = rt.nodes["req"]
    await node._client.aclose()

    def handler(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    node._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    rt.inject("req", {"_msgid": "m1", "payload": None})
    await until(lambda: any(e["kind"] == "error" for e in rt.debug_log))
    err = next(e for e in rt.debug_log if e["kind"] == "error")
    assert err["nodeId"] == "req"
    assert "ConnectError" in err["value"]["error"]["message"]
    assert debug_entries(rt) == []


def test_http_in_through_the_server_and_response_node(api) -> None:
    client, _ = api
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    r = client.get("/hello", params={"name": "Ada", "n": "2"})
    assert r.status_code == 200
    assert r.json() == {"name": "Ada", "n": "2"}


def test_post_json_body_becomes_the_parsed_payload(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {"method": "POST", "url": "/items"}), ("out", "http-response", {})], [("in", 0, "out")])
    r = client.post("/items", json={"sku": 7, "tags": ["a"]})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.json() == {"sku": 7, "tags": ["a"]}


def test_post_text_body_becomes_a_string_payload(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {"method": "POST", "url": "/items"}), ("out", "http-response", {})], [("in", 0, "out")])
    r = client.post("/items", content="héllo ☃", headers={"content-type": "text/plain; charset=utf-8"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.text == "héllo ☃"


def test_post_binary_body_stays_bytes_end_to_end(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {"method": "POST", "url": "/items"}), ("out", "http-response", {})], [("in", 0, "out")])
    data = bytes(range(256))
    r = client.post("/items", content=data, headers={"content-type": "application/octet-stream"})
    assert r.status_code == 200
    assert r.content == data


def test_invalid_json_body_falls_back_to_text(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {"method": "POST", "url": "/items"}), ("out", "http-response", {})], [("in", 0, "out")])
    r = client.post("/items", content=b"{oops", headers={"content-type": "application/json"})
    assert r.status_code == 200
    assert r.text == "{oops"


def test_request_details_are_available_to_the_flow_as_msg_req(api) -> None:
    client, _ = api
    code = 'async def on_message(msg, send):\n    msg["payload"] = msg["req"]["method"] + " " + msg["req"]["path"] + " " + msg["req"]["query"]["q"]\n    await send(msg)\n'
    put_flows(
        client,
        [("in", "http-in", {"method": "POST", "url": "/items"}), ("fn", "function", {"code": code}), ("out", "http-response", {})],
        [("in", 0, "fn"), ("fn", 0, "out")],
    )
    r = client.post("/items?q=1", content=b"x", headers={"content-type": "application/octet-stream"})
    assert r.text == "POST /items 1"


def test_flow_can_set_status_code_and_headers_on_the_response(api) -> None:
    client, _ = api
    code = (
        "async def on_message(msg, send):\n"
        '    msg["statusCode"] = 201\n'
        '    msg["headers"] = {"X-Reply": "yes"}\n'
        '    msg["payload"] = {"created": True}\n'
        "    await send(msg)\n"
    )
    put_flows(
        client,
        [("in", "http-in", {"url": "/hello"}), ("fn", "function", {"code": code}), ("out", "http-response", {"status": 200})],
        [("in", 0, "fn"), ("fn", 0, "out")],
    )
    r = client.get("/hello")
    assert r.status_code == 201
    assert r.headers["x-reply"] == "yes"
    assert r.json() == {"created": True}


def test_response_node_status_from_config_is_used(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {"url": "/gone"}), ("out", "http-response", {"status": 404})], [("in", 0, "out")])
    r = client.get("/gone")
    assert r.status_code == 404


def test_trailing_slash_matches_the_route(api) -> None:
    client, _ = api
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    assert client.get("/hello/").status_code == 200


def test_other_methods_and_unknown_paths_are_not_matched(api) -> None:
    client, _ = api
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    assert client.post("/hello").status_code == 404
    assert client.get("/nope").status_code == 404


def test_duplicate_route_is_reported_and_the_first_one_keeps_answering(api) -> None:
    client, app = api
    res = put_flows(
        client,
        [
            ("a", "http-in", {"url": "/dup"}),
            ("ra", "http-response", {}),
            ("b", "http-in", {"url": "/dup"}),
            ("rb", "http-response", {"status": 409}),
        ],
        [("a", 0, "ra"), ("b", 0, "rb")],
    )
    assert set(res["errors"]) == {"b"}
    assert "already registered" in res["errors"]["b"]
    assert app.state.runtime.statuses["b"]["color"] == "red"
    assert client.get("/dup").status_code == 200


def test_route_disappears_when_its_node_is_removed_and_returns_when_restored(api) -> None:
    client, _ = api
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    assert client.get("/hello").status_code == 200
    put_flows(client, [("c", "comment", {"text": "nothing here"})])
    assert client.get("/hello").status_code == 404
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    assert client.get("/hello").status_code == 200


def test_unanswered_request_times_out_with_504(api, monkeypatch) -> None:
    monkeypatch.setattr(http_mod, "RESPONSE_TIMEOUT", 0.1)
    client, app = api
    put_flows(client, [("in", "http-in", {"url": "/slow"})])
    start = time.monotonic()
    r = client.get("/slow")
    elapsed = time.monotonic() - start
    assert r.status_code == 504
    assert "no HTTP response node answered in time" in r.json()["error"]
    assert elapsed < 2.0
    assert app.state.runtime.services["http"].pending == {}


def test_response_node_fed_without_a_request_reports_a_runtime_error(api) -> None:
    client, app = api
    put_flows(
        client,
        [("inj", "inject", {"payload": '"orphan"', "repeat": "none"}), ("out", "http-response", {})],
        [("inj", 0, "out")],
    )
    assert client.post("/api/nodes/inj/inject").status_code == 200
    rt = app.state.runtime
    wait_sync(lambda: any(e["kind"] == "error" for e in rt.debug_log))
    err = next(e for e in rt.debug_log if e["kind"] == "error")
    assert "no pending HTTP request" in err["value"]["error"]["message"]


def test_default_url_is_reachable(api) -> None:
    client, _ = api
    put_flows(client, [("in", "http-in", {}), ("out", "http-response", {})], [("in", 0, "out")])
    r = client.get("/hook", params={"x": "1"})
    assert r.status_code == 200
    assert r.json() == {"x": "1"}


@pytest.mark.parametrize("url", ["/api", "/api/hook", "api/x", "/api/"])
def test_urls_under_api_are_reserved(url: str) -> None:
    with pytest.raises(ValidationError, match="reserved"):
        HttpIn.Config(url=url)


@pytest.mark.parametrize("url", ["/apis", "/hook/api", "/my-api/x"])
def test_urls_that_only_look_like_api_are_allowed(url: str) -> None:
    assert HttpIn.Config(url=url).url == url


def test_pipeline_error_answers_500_without_waiting_for_the_timeout(api, monkeypatch) -> None:
    monkeypatch.setattr(http_mod, "RESPONSE_TIMEOUT", 0.1)
    client, _ = api
    code = 'def on_message(msg, send):\n    raise ValueError("boom")\n'
    put_flows(
        client,
        [("in", "http-in", {"url": "/boom"}), ("fn", "function", {"code": code}), ("out", "http-response", {})],
        [("in", 0, "fn"), ("fn", 0, "out")],
    )
    r = client.get("/boom")
    assert r.status_code == 500
    assert "boom" in r.text


# --- regressions found while writing the node help -------------------------------------------


def test_http_in_url_with_surrounding_spaces_is_normalised() -> None:
    cfg = HttpIn.Config(url="  /hook  ")
    assert cfg.url == "/hook"


@pytest.mark.parametrize("bad", [0, 99, 600, "abc", 12.5e3])
async def test_http_response_rejects_invalid_status_codes(bad) -> None:
    h = NodeHarness(HttpResponse)
    table = http_mod.http_table(h.node)
    fut = asyncio.get_running_loop().create_future()
    table.pending["m1"] = fut
    with pytest.raises(ValueError, match="statusCode"):
        await h.input({"_msgid": "m1", "payload": "x", "statusCode": bad})
    assert not fut.done()


async def test_http_request_sends_booleans_as_json() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["type"] = request.headers.get("content-type")
        return httpx.Response(200, json={})

    h = NodeHarness(HttpRequest, {"method": "POST", "url": "http://x/y"})
    await h.start()
    await h.node._client.aclose()
    h.node._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await h.input({"payload": True})
    await h.stop()
    assert seen == {"body": b"true", "type": "application/json"}


# ------------------------------------------------ review regressions


async def test_an_invalid_url_updates_the_status_and_raises():
    h = NodeHarness(HttpRequest, {"url": "http://[::1"})
    await h.start()
    with pytest.raises(httpx.InvalidURL):
        await h.input({"payload": None})
    assert h.status == {"color": "red", "text": "InvalidURL"}  # not stuck on "requesting…"
    await h.stop()


# ------------------------------------------------ limits (audit): body size, requests held at once

ROUTE_POST_ECHO = [("in", "http-in", {"method": "POST", "url": "/echo"}), ("out", "http-response", {})]
ROUTE_POST_ECHO_EDGES = [("in", 0, "out")]


def http_busy(app) -> int:
    return app.state.runtime.services["http"].busy


def test_body_under_the_limit_is_accepted(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "16")
    put_flows(client, ROUTE_POST_ECHO, ROUTE_POST_ECHO_EDGES)
    r = client.post("/echo", content=b"x" * 16, headers={"content-type": "text/plain"})
    assert r.status_code == 200
    assert r.text == "x" * 16


def test_body_over_the_limit_gets_413_from_its_content_length(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "16")
    put_flows(client, ROUTE_POST_ECHO, ROUTE_POST_ECHO_EDGES)
    r = client.post("/echo", content=b"x" * 17, headers={"content-type": "text/plain"})
    assert r.status_code == 413
    assert "larger than 16 bytes" in r.json()["error"]
    assert debug_entries(app.state.runtime) == []
    assert http_busy(app) == 0


def test_streamed_body_over_the_limit_gets_413_without_a_content_length(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "16")
    put_flows(client, ROUTE_POST_ECHO, ROUTE_POST_ECHO_EDGES)

    def chunks():
        for _ in range(10):
            yield b"x" * 8

    r = client.post("/echo", content=chunks(), headers={"content-type": "text/plain"})
    assert r.status_code == 413
    assert http_busy(app) == 0


def test_a_lying_content_length_does_not_get_past_the_limit(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "16")
    put_flows(client, ROUTE_POST_ECHO, ROUTE_POST_ECHO_EDGES)

    def chunks():
        yield b"x" * 40

    r = client.post("/echo", content=chunks(), headers={"content-type": "text/plain", "content-length": "4"})
    assert r.status_code in (400, 413)  # refused either way, never handed to the flow
    assert debug_entries(app.state.runtime) == []


def test_requests_beyond_the_pending_limit_get_503(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_PENDING", "2")
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)
    app.state.runtime.services["http"].busy = 2  # two requests already waiting for their answer
    try:
        r = client.get("/hello")
        assert r.status_code == 503
        assert r.headers["retry-after"] == "5"
    finally:
        app.state.runtime.services["http"].busy = 0
    assert client.get("/hello").status_code == 200  # room again


def test_requests_waiting_at_once_are_counted_and_released(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setattr(http_mod, "RESPONSE_TIMEOUT", 0.5)
    monkeypatch.setenv("WIREFLY_HTTP_MAX_PENDING", "1")
    put_flows(client, [("in", "http-in", {"method": "GET", "url": "/slow"})])  # nobody answers: 504
    first: list[int] = []
    t = threading.Thread(target=lambda: first.append(client.get("/slow").status_code))
    t.start()
    wait_sync(lambda: http_busy(app) == 1, timeout=2)
    assert client.get("/slow").status_code == 503  # the first one holds the only place
    t.join(5)
    assert first == [504]
    assert http_busy(app) == 0


def test_api_routes_are_not_subject_to_the_http_in_limits(api, monkeypatch) -> None:
    client, app = api
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "1")
    put_flows(client, ROUTE_GET_HELLO, ROUTE_GET_HELLO_EDGES)  # a PUT /api/flows body far over 1 byte


@pytest.mark.parametrize("raw", ["", "abc", "0", "-5", "1.5"])
def test_invalid_limits_fall_back_to_the_defaults(monkeypatch, raw: str) -> None:
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", raw)
    monkeypatch.setenv("WIREFLY_HTTP_MAX_PENDING", raw)
    assert http_mod.max_body() == http_mod.DEFAULT_MAX_BODY
    assert http_mod.max_pending() == http_mod.DEFAULT_MAX_PENDING


def test_valid_limits_are_read_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("WIREFLY_HTTP_MAX_BODY", "2048")
    monkeypatch.setenv("WIREFLY_HTTP_MAX_PENDING", "7")
    assert (http_mod.max_body(), http_mod.max_pending()) == (2048, 7)


# ----------------------------------------------------------------- HttpRequest: retries

RETRY = {"retries": 2, "retry_delay": 0.01}


class Script:
    """Answers one after the other: a status, a response, or an error to raise. The last one repeats."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.bodies: list[bytes] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(request.content)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, httpx.Response) else httpx.Response(a, text="x")


def test_retry_config_is_off_by_default_bounded_and_last():
    c = HttpRequest.Config()
    assert (c.retries, c.retry_delay) == (0, 5)
    assert list(HttpRequest.describe()["config"]["properties"])[-2:] == ["retries", "retry_delay"]
    for bad in ({"retries": -1}, {"retries": 11}, {"retries": 1.5}, {"retry_delay": 0}, {"retry_delay": 3601}):
        with pytest.raises(ValidationError):
            HttpRequest.Config.model_validate(bad)


def test_the_waits_double_up_to_an_hour():
    from wirefly.nodes._retry import wait_after

    assert [wait_after(n, 5) for n in (1, 2, 3, 10)] == [5, 10, 20, 2560]
    assert wait_after(10, 60) == 3600
    assert (wait_after(1, 5, at_least=30), wait_after(1, 5, at_least=1e9)) == (30, 3600)


async def test_without_retries_one_failure_is_final(new_node):
    script = Script(503, 200)
    h = await request_node(new_node, script)
    await h.input({"payload": 1})
    assert len(script.bodies) == 1 and only_sent(h)[1]["statusCode"] == 503


@pytest.mark.parametrize("failure", [408, 429, 500, 502, 503, 504, httpx.ConnectError("no"), httpx.ReadTimeout("late")])
async def test_retries_until_it_answers_with_the_same_body(new_node, failure):
    script = Script(failure, failure, 200)
    h = await request_node(new_node, script, {**RETRY, "method": "POST"})
    await h.input({"payload": {"a": 1}})
    assert only_sent(h)[1]["statusCode"] == 200
    assert len(script.bodies) == 3 and len(set(script.bodies)) == 1
    assert h.status["color"] == "green"


async def test_after_the_last_retry_the_answer_or_the_error(new_node):
    script = Script(503)
    h = await request_node(new_node, script, RETRY)
    await h.input({})
    assert len(script.bodies) == 3 and only_sent(h)[1]["statusCode"] == 503
    script = Script(httpx.ConnectError("no"))
    h = await request_node(new_node, script, RETRY)
    with pytest.raises(httpx.ConnectError):
        await h.input({})
    assert len(script.bodies) == 3 and h.sent == [] and h.status == {"color": "red", "text": "ConnectError"}


@pytest.mark.parametrize("answer", [200, 201, 400, 401, 404, 501, httpx.UnsupportedProtocol("ftp"), httpx.InvalidURL("bad")])
async def test_a_final_answer_is_not_retried(new_node, answer):
    script = Script(answer)
    h = await request_node(new_node, script, RETRY)
    try:
        await h.input({})
    except (httpx.UnsupportedProtocol, httpx.InvalidURL):
        pass
    assert len(script.bodies) == 1


@pytest.mark.parametrize(("after", "shown"), [("0.5", "0.01 s"), ("7", "7 s"), ("999999999", "3600 s"), ("-3", "0.01 s"), ("Wed, 21 Oct 2026 07:28:00 GMT", "0.01 s"), ("²", "0.01 s")])
async def test_retry_after_is_respected(new_node, after, shown):
    seen: list[str] = []
    script = Script(httpx.Response(503, headers=[(b"retry-after", after.encode())]), 200)
    h = await request_node(new_node, script, RETRY)
    keep = h.rt.set_status
    h.rt.set_status = lambda id, status: (seen.append((status or {}).get("text", "")), keep(id, status))
    task = asyncio.create_task(h.input({}))
    await until(lambda: any("retry" in t for t in seen))
    assert next(t for t in seen if "retry" in t) == f"503: retry 1/2 in {shown}"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
