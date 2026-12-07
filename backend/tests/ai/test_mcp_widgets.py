"""The MCP widget tools: an AI writes dashboard widgets, and changes only its own."""

from __future__ import annotations

from pathlib import Path

from mcp.client import Client

from wirefly.widgets import AI_MARKER

from .test_mcp import call, fails, running


async def test_ai_writes_and_reads_its_widget(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        events = app.state.runtime.bus.subscribe()
        async with Client(app.state.mcp) as c:
            info = await call(c, "write_widget", name="plan", html="<svg/>")
            assert info["owner"] == "ai" and "warning" not in info
            got = await call(c, "get_widget", name="plan")
            assert got["html"] == f"{AI_MARKER}\n<svg/>" and got["owner"] == "ai"
            assert (tmp_path / "widgets" / "plan.html").read_text().startswith(AI_MARKER)
            await call(c, "delete_widget", name="plan")
        names = []
        while not events.empty():
            e = events.get_nowait()
            if e.get("t") == "widget-file":
                names.append(e["name"])
        assert names == ["plan", "plan"]


async def test_ai_cannot_change_or_delete_users_widget(tmp_path: Path) -> None:
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "mine.html").write_text("<p>mine</p>")
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            assert "user" in await fails(c, "write_widget", name="mine", html="<b>")
            assert "user" in await fails(c, "delete_widget", name="mine")
            assert (await call(c, "get_widget", name="mine"))["html"] == "<p>mine</p>"  # reading is fine
    assert (tmp_path / "widgets" / "mine.html").read_text() == "<p>mine</p>"


async def test_ai_cannot_write_pack_widget_or_bad_name(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            await fails(c, "write_widget", name="voice/meter", html="x")
            await fails(c, "write_widget", name="../x", html="x")
            await fails(c, "get_widget", name="nope")


async def test_list_shows_owner_and_big_widget_warns(tmp_path: Path) -> None:
    (tmp_path / "widgets").mkdir()
    (tmp_path / "widgets" / "mine.html").write_text("<p>")
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            info = await call(c, "write_widget", name="big", html="x" * (600 * 1024))
            assert "warning" in info
            listed = {w["name"]: w["owner"] for w in await call(c, "list_widgets")}
            assert listed == {"big": "ai", "mine": ""}


async def test_tool_descriptions_teach_the_api(tmp_path: Path) -> None:
    async with running(tmp_path) as app:
        async with Client(app.state.mcp) as c:
            tools = {t.name: t.description or "" for t in (await c.list_tools()).tools}
    doc = tools["write_widget"]
    for word in ("wirefly.onValue", "wirefly.send", "wirefly.set", "--bn-accent", "2 MB", "ui-html", "network"):
        assert word in doc, word
