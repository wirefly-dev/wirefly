"""The MCP server at /mcp: the tools an AI client calls, the AI-tab rules seen through them, the HTTP endpoint."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.client import Client

from wirefly.registry import default_registry
from wirefly.server import create_app

REG = default_registry()

USER_TABS = [
    {
        "id": "home",
        "label": "Living room",
        "nodes": [{"id": "inj", "type": "inject", "config": {"payload": "21"}}, {"id": "dbg", "type": "debug"}],
        "edges": [{"source": "inj", "target": "dbg"}],
    }
]
BLINK = [
    {"id": "tick", "type": "inject", "config": {"payload": "21"}, "wires": [["show"]]},
    {"id": "show", "type": "debug"},
]
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@asynccontextmanager
async def running(tmp_path: Path) -> AsyncIterator[Any]:
    """The app, started, with the user's tab deployed (a context manager: the lifespan stays in one task)."""
    app = create_app(tmp_path, registry=REG)
    async with app.router.lifespan_context(app):
        async with http(app) as client:
            assert (await client.put("/api/flows", json={"tabs": USER_TABS})).status_code == 200
        yield app


def http(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def call(client: Client, tool: str, **args: Any) -> Any:
    res = await client.call_tool(tool, args)
    assert not res.is_error, res.content
    data = res.structured_content
    return data["result"] if isinstance(data, dict) and set(data) == {"result"} else data


async def fails(client: Client, tool: str, **args: Any) -> str:
    res = await client.call_tool(tool, args)
    assert res.is_error
    return res.content[0].text


async def test_lists_the_fourteen_tools(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            names = {t.name for t in (await c.list_tools()).tools}
        assert names == {
            "list_node_types", "get_node_type", "list_flows", "get_flow", "validate_node",
            "create_flow", "update_flow", "delete_flow", "inject", "read_debug",
            "list_widgets", "get_widget", "write_widget", "delete_widget",
        }  # fmt: skip



async def test_node_types_and_validation(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            types = await call(c, "list_node_types")
            assert {"type": "debug"}.items() <= next(t for t in types if t["type"] == "debug").items()
            one = await call(c, "get_node_type", type="change")
            assert "### Configuration" in one["help"] and "properties" in one["config_schema"]
            assert "unknown node type" in await fails(c, "get_node_type", type="nope")
            assert (await call(c, "validate_node", type="debug", config={}))["errors"] == []
            assert (await call(c, "validate_node", type="delay", config={"seconds": -1}))["errors"]



async def test_build_run_and_read_a_flow(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            made = await call(c, "create_flow", label="Blink", nodes=BLINK)
            assert made["ok"] and made["tab_id"].startswith("ai-")
            tabs = {t["id"]: t for t in (await call(c, "list_flows"))["tabs"]}
            assert tabs[made["tab_id"]]["owner"] == "ai" and tabs["home"]["owner"] == ""
            flow = await call(c, "get_flow", tab_id=made["tab_id"])
            assert [n["id"] for n in flow["nodes"]] == ["tick", "show"]

            before = await call(c, "read_debug", tab_id=made["tab_id"])
            assert await call(c, "inject", node_id="tick") == {"ok": True}
            await asyncio.sleep(0.1)
            since = before["entries"][-1]["id"] if before["entries"] else None
            out = await call(c, "read_debug", tab_id=made["tab_id"], since=since)
            assert [e["value"]["payload"] for e in out["entries"]] == [21]
            assert out["entries"][0]["node"] == {"id": "show", "name": "Debug", "type": "debug"}
            assert (await call(c, "read_debug", tab_id=made["tab_id"], since=out["entries"][-1]["id"]))["entries"] == []

            # a message sent to any node of the AI tab
            await call(c, "inject", node_id="show", payload={"x": 1})
            await asyncio.sleep(0.1)
            assert (await call(c, "read_debug", tab_id=made["tab_id"], limit=1))["entries"][0]["value"]["payload"] == {"x": 1}

            changed = await call(c, "update_flow", tab_id=made["tab_id"], nodes=BLINK[:1] + [{"id": "show", "type": "debug"}], label="Blink 2")
            assert changed["ok"]
            assert (await call(c, "delete_flow", tab_id=made["tab_id"]))["tab_id"] == made["tab_id"]
            assert made["tab_id"] not in {t["id"] for t in (await call(c, "list_flows"))["tabs"]}



async def test_user_tabs_are_off_limits(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            assert (await call(c, "get_flow", tab_id="home"))["owner"] == ""  # reading is fine
            assert "AI" in await fails(c, "update_flow", tab_id="home", nodes=BLINK)
            assert "AI" in await fails(c, "delete_flow", tab_id="home")
            assert "your tabs" in await fails(c, "inject", node_id="inj")
            assert "already used" in await fails(c, "create_flow", label="Clash", nodes=[{"id": "inj", "type": "debug"}])



async def test_config_errors_come_back(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            made = await call(c, "create_flow", label="Bad", nodes=[{"id": "slow", "type": "delay", "config": {"seconds": -5}}])
        assert not made["ok"] and made["config_errors"].get("slow")



async def test_http_endpoint_with_and_without_slash(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with http(app) as client:
            for path in ("/mcp", "/mcp/"):
                res = await client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
                assert res.status_code == 200
                assert res.json()["result"]["serverInfo"]["name"] == "Wirefly"



async def test_token_is_required_when_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WIREFLY_MCP_TOKEN", "s3cret")
    app = create_app(tmp_path, registry=REG)
    async with app.router.lifespan_context(app), http(app) as client:
        assert (await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)).status_code == 401
        wrong = {**MCP_HEADERS, "Authorization": "Bearer nope"}
        assert (await client.post("/mcp", json=INITIALIZE, headers=wrong)).status_code == 401
        right = {**MCP_HEADERS, "Authorization": "Bearer s3cret"}
        assert (await client.post("/mcp", json=INITIALIZE, headers=right)).status_code == 200
        assert (await client.get("/api/info")).status_code == 200  # the REST API is not affected


async def test_other_websites_cannot_call_it(tmp_path: Path) -> None:
    """A page of another site, in the user's browser, cannot drive the MCP server (as for the REST API)."""
    async with running(tmp_path) as app, http(app) as client:
        evil = {**MCP_HEADERS, "Origin": "https://evil.example"}
        assert (await client.post("/mcp", json=INITIALIZE, headers=evil)).status_code == 403
        assert (await client.post("/mcp/", json=INITIALIZE, headers=evil)).status_code == 403


async def test_get_flow_masks_the_users_secrets(tmp_path: Path) -> None:
    tabs = [{
        "id": "home", "label": "Living room", "edges": [],
        "nodes": [
            {"id": "vars", "type": "env", "config": {"vars": [
                {"name": "KEY", "value": "sk-123", "secret": True}, {"name": "HOST", "value": "h"}]}},
            {"id": "broker", "type": "mqtt-broker", "config": {"address": "x:1883", "password": "pw"}},
        ],
    }]
    app = create_app(tmp_path, registry=REG)
    async with app.router.lifespan_context(app):
        async with http(app) as client:
            assert (await client.put("/api/flows", json={"tabs": tabs})).status_code == 200
        async with Client(app.state.mcp) as c:
            nodes = {n["id"]: n for n in (await call(c, "get_flow", tab_id="home"))["nodes"]}
    assert nodes["vars"]["config"]["vars"] == [
        {"name": "KEY", "value": "", "secret": True}, {"name": "HOST", "value": "h"}]
    assert nodes["broker"]["config"]["password"] == ""
