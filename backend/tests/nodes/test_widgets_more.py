"""Tests for the widget nodes Thermostat, Form, Heatmap, Status and Image (nodes/widgets.py).

Same checklist as tests/nodes/test_widgets.py: what the widget shows is the node's widget value, what it does
comes back through `on_widget`. The Image's picture is not a widget value: the browser reads it from
/api/widgets/<id>/image (tested at the end against the server).
"""

from __future__ import annotations

import asyncio
import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from wirefly.nodes import widgets as w
from wirefly.nodes.widgets import UiFile, UiForm, UiHeatmap, UiImage, UiStatus, UiThermostat, jpeg_frames, parse_fields
from wirefly.testing import NodeHarness
from wirefly.widgets import BUILTIN_DIR

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 10 + b"\xff\xd9"


def value(h: NodeHarness) -> Any:
    return h.rt.widget_values.get(h.node.id)


@pytest.mark.parametrize(
    ("cls", "type_", "widget", "outputs"),
    [
        (UiThermostat, "ui-thermostat", "html:wirefly/thermostat", 1),
        (UiForm, "ui-form", "html:wirefly/form", 1),
        (UiHeatmap, "ui-heatmap", "html:wirefly/heatmap", 1),
        (UiStatus, "ui-status", "html:wirefly/status", 1),
        (UiImage, "ui-image", "image", 0),
        (UiFile, "ui-file", "file", 1),
    ],
)
def test_metadata(cls: Any, type_: str, widget: str, outputs: int) -> None:
    assert (cls.type, cls.widget, cls.category, cls.outputs) == (type_, widget, "dashboard", outputs)
    cls.Config()  # the defaults are valid
    if widget.startswith("html:wirefly/"):
        assert (BUILTIN_DIR / f"{widget.split('/')[1]}.html").is_file()


# ------------------------------------------------------------------ Thermostat


async def test_thermostat_shows_what_it_receives() -> None:
    h = NodeHarness(UiThermostat)
    await h.start()
    assert value(h)["target"] is None and value(h)["modes"] == ["off", "heat", "cool", "auto"]
    assert h.status is None
    await h.input({"payload": 19.5})  # a number: the room temperature
    await h.input({"payload": {"target": 21, "mode": "heat"}})
    v = value(h)
    assert (v["current"], v["target"], v["mode"], v["min"], v["max"]) == (19.5, 21, "heat", 10, 30)
    assert "heat" in h.status["text"] and "21" in h.status["text"]
    assert not h.sent  # what comes in is shown, not sent on


async def test_thermostat_takes_an_lg_or_homekit_state_as_it_is() -> None:
    h = NodeHarness(UiThermostat)
    await h.start()
    await h.input({"payload": {"current": 20, "target": 22.5, "mode": "cool", "humidity": 40}})
    assert value(h)["target"] == 22.5


async def test_thermostat_widget_orders_go_out_clamped_and_stepped() -> None:
    h = NodeHarness(UiThermostat, {"min": 16, "max": 28, "step": 0.5, "topic": "bedroom"})
    await h.start()
    await h.widget({"topic": "target", "payload": 21.3})
    await h.widget({"topic": "target", "payload": 99})
    await h.widget({"topic": "mode", "payload": "cool"})
    await h.widget({"topic": "mode", "payload": "turbo"})  # not one of the modes: ignored
    await h.widget({"topic": "target", "payload": "hot"})  # not a number: ignored
    await h.widget("nonsense")
    assert [m["payload"] for _, m in h.sent] == [{"target": 21.5}, {"target": 28}, {"mode": "cool"}]
    assert all(m["topic"] == "bedroom" for _, m in h.sent)
    assert value(h)["target"] == 28 and value(h)["mode"] == "cool"


@pytest.mark.parametrize("payload", ["warm", None, True, float("nan"), {"mode": 3}, {"colour": "red"}, [1]])
async def test_thermostat_bad_input(payload: Any) -> None:
    h = NodeHarness(UiThermostat)
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": payload})


def test_thermostat_bad_config() -> None:
    with pytest.raises(ValidationError):
        UiThermostat.Config(min=30, max=10)


# ------------------------------------------------------------------ Form


def test_fields_parsed() -> None:
    fields = parse_fields("name | Name\nage | Age | number\nroom | Room | select | kitchen, bedroom\n\nok | | checkbox")
    assert [(f["key"], f["label"], f["type"]) for f in fields] == [
        ("name", "Name", "text"),
        ("age", "Age", "number"),
        ("room", "Room", "select"),
        ("ok", "ok", "checkbox"),
    ]
    assert fields[2]["options"] == ["kitchen", "bedroom"]


@pytest.mark.parametrize(
    "text",
    ["", "a | A | colour", "a\na", "bad key! | x", "room | Room | select", "\n".join(f"k{i}" for i in range(41))],
)
def test_bad_fields(text: str) -> None:
    with pytest.raises((ValueError, ValidationError)):
        UiForm.Config(fields=text)


async def test_form_submit_sends_typed_values() -> None:
    h = NodeHarness(UiForm, {"fields": "name\nage | Age | number\nroom | Room | select | kitchen, bedroom\nok | OK | checkbox", "topic": "f"})
    await h.start()
    await h.widget({"topic": "submit", "payload": {"name": "Ada", "age": "36", "room": "kitchen", "ok": True}})
    await h.widget({"topic": "submit", "payload": {"name": "", "age": "", "room": "", "ok": False}})
    assert [m["payload"] for _, m in h.sent] == [
        {"name": "Ada", "age": 36, "room": "kitchen", "ok": True},
        {"name": None, "age": None, "room": None, "ok": False},
    ]
    assert h.sent[0][1]["topic"] == "f" and h.status["color"] == "green"


async def test_form_refuses_a_bad_submit_without_sending() -> None:
    h = NodeHarness(UiForm, {"fields": "age | Age | number\nroom | Room | select | a, b"})
    await h.start()
    await h.widget({"topic": "submit", "payload": {"age": "old"}})
    await h.widget({"topic": "submit", "payload": {"room": "c"}})
    await h.widget({"topic": "other"})
    assert not h.sent and h.status["color"] == "red"


async def test_form_values_from_the_flow_fill_it() -> None:
    h = NodeHarness(UiForm, {"fields": "name\nage | Age | number", "clear": True})
    await h.start()
    seq = value(h)["seq"]
    await h.input({"payload": {"name": "Bob"}})
    assert value(h)["values"] == {"name": "Bob"} and value(h)["seq"] > seq
    with pytest.raises(ValueError, match="no field 'colour'"):
        await h.input({"payload": {"colour": "red"}})
    with pytest.raises(ValueError, match="a number"):
        await h.input({"payload": {"age": "x"}})
    with pytest.raises(ValueError, match="an object"):
        await h.input({"payload": "Bob"})
    await h.widget({"topic": "submit", "payload": {"name": "Bob", "age": 3}})
    assert value(h)["values"] == {}  # Clear after sending
    await h.input({"payload": {"name": "x"}})
    await h.input({"reset": True})
    assert value(h)["values"] == {}


# ------------------------------------------------------------------ Heatmap


def today() -> str:
    return datetime.date.today().isoformat()


async def test_heatmap_aggregates_today(tmp_path: Path, monkeypatch) -> None:
    for agg, want in (("sum", 6), ("max", 3), ("min", 1), ("last", 2), ("avg", 2), ("count", 3)):
        h = NodeHarness(UiHeatmap, {"aggregate": agg, "persist": False})
        await h.start()
        for x in (1, 3, 2):
            await h.input({"payload": x})
        assert value(h)["days"] == {today(): want}, agg


async def test_heatmap_count_takes_any_message() -> None:
    h = NodeHarness(UiHeatmap, {"aggregate": "count", "persist": False})
    await h.start()
    await h.input({"payload": None})
    await h.input({"payload": None})
    assert value(h)["days"][today()] == 2


async def test_heatmap_history_and_window() -> None:
    h = NodeHarness(UiHeatmap, {"days": 7, "persist": False, "unit": "kWh"})
    await h.start()
    old = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    future = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    yesterday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    await h.input({"payload": {old: 1, yesterday: 4.5, future: 9}})
    await h.input({"topic": today(), "payload": 2})
    assert value(h)["days"] == {yesterday: 4.5, today(): 2}
    assert h.status == {"color": "green", "text": "today 2 kWh"}
    await h.widget({"topic": "day", "payload": yesterday})
    await h.widget({"topic": "day", "payload": old})
    assert [m["value"] for _, m in h.sent] == [4.5, None]
    await h.input({"reset": True})
    assert value(h)["days"] == {}


@pytest.mark.parametrize("msg", [{"payload": "x"}, {"payload": {"2026-02-30": 1}}, {"payload": {"tomorrow": 1}}, {"payload": float("inf")}])
async def test_heatmap_bad_input(msg: dict) -> None:
    h = NodeHarness(UiHeatmap, {"persist": False})
    await h.start()
    with pytest.raises(ValueError):
        await h.input(msg)


async def test_heatmap_kept_after_restart(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(UiHeatmap, "SAVE_EVERY", 0.01)
    h = NodeHarness(UiHeatmap)
    monkeypatch.setattr(h.node, "data_dir", lambda name: tmp_path)
    await h.start()
    await h.input({"payload": 5})
    await asyncio.sleep(0.1)
    await h.stop()
    h2 = NodeHarness(UiHeatmap)
    monkeypatch.setattr(h2.node, "data_dir", lambda name: tmp_path)
    await h2.start()
    assert value(h2)["days"] == {today(): 5}
    (tmp_path / f"{h2.node.id}.json").write_text("{broken")
    h3 = NodeHarness(UiHeatmap)
    monkeypatch.setattr(h3.node, "data_dir", lambda name: tmp_path)
    await h3.start()  # a broken file is not fatal
    assert value(h3)["days"] == {}


# ------------------------------------------------------------------ Status


async def test_status_from_pings_and_payloads() -> None:
    h = NodeHarness(UiStatus)
    await h.start()
    await h.input({"payload": 12.3, "ok": True, "host": "router"})
    await h.input({"payload": "nas", "ok": False, "host": "nas"})
    await h.input({"payload": "online", "topic": "printer"})
    items = {i["name"]: i for i in value(h)["items"]}
    assert items["router"]["up"] and items["router"]["detail"] == "12.3 ms"
    assert not items["nas"]["up"] and items["printer"]["up"]
    assert h.status == {"color": "red", "text": "1 down: nas"}
    assert not h.sent  # first states: no change
    await h.input({"payload": "nas", "ok": True, "host": "nas"})
    [(_, m)] = h.sent
    assert (m["topic"], m["payload"]) == ("nas", "up")
    assert h.status == {"color": "green", "text": "3 up"}


@pytest.mark.parametrize("payload", ["maybe", None, [1], float("nan")])
async def test_status_bad_input(payload: Any) -> None:
    h = NodeHarness(UiStatus)
    await h.start()
    with pytest.raises(ValueError):
        await h.input({"payload": payload, "topic": "x"})


def test_uptime_over_the_last_day() -> None:
    day = w.DAY_MS
    now = 10 * day
    # up since 2 days, down for the last 6 hours
    item = {"up": False, "first": now - 2 * day, "changes": [[now - 2 * day, True], [now - day // 4, False]]}
    assert UiStatus.uptime(item, now) == 75.0
    # new item, up for 10 s, down for 10 s
    item = {"up": False, "first": now - 20_000, "changes": [[now - 20_000, True], [now - 10_000, False]]}
    assert UiStatus.uptime(item, now) == 50.0


async def test_status_too_many_items_and_reset(monkeypatch) -> None:
    monkeypatch.setattr(UiStatus, "MAX_ITEMS", 2)
    h = NodeHarness(UiStatus)
    await h.start()
    await h.input({"payload": True, "topic": "a"})
    await h.input({"payload": True, "topic": "b"})
    with pytest.raises(ValueError, match="at most 2"):
        await h.input({"payload": True, "topic": "c"})
    await h.input({"reset": True})
    assert value(h)["items"] == [] and h.status is None


# ------------------------------------------------------------------ Image


def test_image_types() -> None:
    assert w.image_type(PNG) == "image/png"
    assert w.image_type(JPEG) == "image/jpeg"
    assert w.image_type(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
    assert w.image_type(b"RIFF\0\0\0\0WAVEfmt ") is None
    assert w.image_type(b"  <svg xmlns='x'/>") == "image/svg+xml"
    assert w.image_type(b"hello") is None


def test_jpeg_frames_from_a_stream() -> None:
    buf = bytearray(b"--frame\r\n" + JPEG + b"\r\n--frame\r\n" + JPEG[:6])
    assert jpeg_frames(buf) == [JPEG]
    assert bytes(buf) == JPEG[:6]  # the frame not yet whole stays
    buf += JPEG[6:]
    assert jpeg_frames(buf) == [JPEG]


async def test_image_from_the_flow() -> None:
    h = NodeHarness(UiImage)
    await h.start()
    assert value(h)["at"] is None
    await h.input({"payload": PNG})
    assert h.node.image == (PNG, "image/png") and value(h)["at"]
    with pytest.raises(ValueError, match="not an image"):
        await h.input({"payload": b"hello"})
    with pytest.raises(ValueError, match="or set a URL"):
        await h.input({"payload": "snap"})
    assert h.node.image == (PNG, "image/png")  # a bad image keeps the last good one
    await h.stop()


async def test_image_snapshot_from_a_camera_and_its_failures() -> None:
    answers = [httpx.Response(200, content=JPEG), httpx.Response(500), httpx.Response(200, content=b"<html>")]
    h = NodeHarness(UiImage, {"url": "http://camera/snap.jpg", "refresh": 3600})
    h.node._watch = lambda: asyncio.sleep(0)  # no background polling here
    await h.start()
    await h.node._http.aclose()
    h.node._http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: answers.pop(0)))
    await h.input({"payload": "snap"})
    assert h.node.image[1] == "image/jpeg"
    with pytest.raises(ConnectionError, match="HTTP 500"):
        await h.input({})
    with pytest.raises(ValueError, match="not an image"):
        await h.input({})
    await h.stop()


async def test_image_watch_reads_an_mjpeg_stream() -> None:
    stream = b"--f\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG + b"\r\n--f\r\n" + JPEG

    def answer(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=stream, headers={"content-type": "multipart/x-mixed-replace; boundary=f"})

    h = NodeHarness(UiImage, {"url": "http://camera/video", "refresh": 0.2})
    original = httpx.AsyncClient
    httpx_client = lambda **kw: original(transport=httpx.MockTransport(answer), **kw)  # noqa: E731
    w.httpx.AsyncClient, saved = httpx_client, w.httpx.AsyncClient
    try:
        await h.start()
        for _ in range(50):
            if h.node.image:
                break
            await asyncio.sleep(0.02)
    finally:
        w.httpx.AsyncClient = saved
    assert h.node.image == (JPEG, "image/jpeg")
    await h.stop()


def test_image_bad_url() -> None:
    with pytest.raises(ValidationError):
        UiImage.Config(url="file:///etc/passwd")


def test_image_served_to_the_dashboard(tmp_path: Path) -> None:
    from wirefly.server import create_app

    tabs = [{"id": "t", "label": "T", "nodes": [{"id": "img", "type": "ui-image", "config": {}}], "edges": []}]
    with TestClient(create_app(tmp_path)) as client:
        assert client.put("/api/flows", json={"tabs": tabs}).status_code == 200
        assert client.get("/api/widgets/img/image").status_code == 404
        assert client.get("/api/widgets/nope/image").status_code in (403, 404)
        node = client.app.state.runtime.nodes["img"]
        node.image = (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/svg+xml")
        r = client.get("/api/widgets/img/image")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert "sandbox" in r.headers["content-security-policy"]


@pytest.mark.parametrize("page", sorted(BUILTIN_DIR.glob("*.html")), ids=lambda p: p.stem)
def test_no_widget_relies_on_a_form_submit(page: Path) -> None:
    """The widgets' frame has no allow-forms: the browser drops a submit before its event."""
    html = page.read_text()
    assert "onsubmit" not in html and 'type="submit"' not in html
