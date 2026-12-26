"""The File widget: a file sent from the dashboard, through POST /api/widgets/<id>/file."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from wirefly.nodes.widgets import UiFile, file_name, parse_accept
from wirefly.server import create_app
from wirefly.testing import NodeHarness

BLOB = bytes(range(256)) * 4


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("WIREFLY_AUTH", "off")
    nodes = [
        {"id": "up", "type": "ui-file", "config": {"accept": ".torrent, CSV", "max_mb": 1, "topic": "t"}},
        {"id": "any", "type": "ui-file", "config": {}},
        {"id": "btn", "type": "ui-button", "config": {}},
    ]
    with TestClient(create_app(tmp_path)) as c:
        r = c.put("/api/flows", json={"tabs": [{"id": "t", "label": "T", "nodes": nodes, "edges": []}]})
        assert r.status_code == 200
        yield c


def spy(client: TestClient, node_id: str) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def send(msg: Any, output: int = 0) -> None:
        sent.append(msg)

    client.app.state.runtime.nodes[node_id].send = send
    return sent


def post(client: TestClient, node_id: str, name: str, content: bytes = BLOB, **headers: str) -> Any:
    return client.post(f"/api/widgets/{node_id}/file", content=content, headers={"X-Filename": quote(name), **headers})


def test_the_file_reaches_the_flow_untouched(client) -> None:
    sent = spy(client, "up")
    r = post(client, "up", "été 1.torrent", **{"Content-Type": "application/x-bittorrent"})
    assert r.status_code == 200
    assert sent == [{"topic": "t", "payload": BLOB, "filename": "été 1.torrent", "type": "application/x-bittorrent"}]
    # a form or JSON type changes nothing: the body is never parsed
    for media_type in ("application/json", "application/x-www-form-urlencoded", "text/csv"):
        assert post(client, "up", "a.CSV", **{"Content-Type": media_type}).status_code == 200
        assert sent[-1]["payload"] == BLOB
    assert client.app.state.runtime.statuses["up"]["text"] == "a.CSV · 1.0 kB"


def test_no_name_no_type_and_empty(client) -> None:
    sent = spy(client, "any")
    assert client.post("/api/widgets/any/file", content=b"").status_code == 200
    assert (sent[0]["filename"], sent[0]["type"], sent[0]["payload"]) == ("file", "application/octet-stream", b"")


def test_refused(client) -> None:
    sent = spy(client, "up")
    assert post(client, "up", "a.exe").status_code == 415
    assert post(client, "up", "torrent").status_code == 415
    r = post(client, "up", "a.csv", b"x" * 1_000_001)
    assert r.status_code == 413 and r.json()["detail"] == "larger than 1 MB"
    assert post(client, "up", "a.csv", b"x" * 1_000_000).status_code == 200
    assert post(client, "btn", "a.csv").status_code == post(client, "nope", "a.csv").status_code == 404
    assert post(client, "up", "a.csv", **{"Origin": "https://evil.example"}).status_code == 403
    assert len(sent) == 1


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\a\\b.csv", "b.csv"),
        ("..", "file"),
        ("a/", "file"),
        ("a\n\x00b.csv", "ab.csv"),
        ("x" * 300 + ".csv", "x" * 196 + ".csv"),
    ],
)
def test_the_name_is_never_a_path(given: str, kept: str) -> None:
    assert file_name(given) == kept


def test_config() -> None:
    assert parse_accept(".csv, TXT *.tar.gz") == [".csv", ".txt", ".tar.gz"]
    assert parse_accept("Image/*, application/pdf") == ["image/*", "application/pdf"]
    for bad in ("a/b/c", "../x", ".", "*", "*/*"):
        with pytest.raises(ValidationError):
            UiFile.Config(accept=bad)
    for bad in (0, 101):
        with pytest.raises(ValidationError):
            UiFile.Config(max_mb=bad)
        with pytest.raises(ValidationError):
            UiFile.Config(max_files=bad)


@pytest.mark.parametrize(
    ("accept", "name", "media_type", "taken"),
    [
        ("image/*, .csv", "a.HEIC", "image/heic", True),
        ("image/*, .csv", "a.csv", "application/octet-stream", True),
        ("image/*, .csv", "a.pdf", "application/pdf", False),
        ("image/*", "image/a", "imagery/x", False),
        ("application/pdf", "a", "Application/PDF; x=1", True),
        ("application/pdf", "a.pdf", "application/octet-stream", False),
        ("", "a", "", True),
    ],
)
async def test_accepted_files(accept: str, name: str, media_type: str, taken: bool) -> None:
    assert NodeHarness(UiFile, {"accept": accept}).node.takes(name, media_type) is taken


async def test_the_node_alone() -> None:
    h = NodeHarness(UiFile, {})
    await h.start()
    await h.node.on_file("a.bin", "application/octet-stream", b"x" * 2_500_000)
    await asyncio.sleep(0)
    assert h.status == {"color": "green", "text": "a.bin · 2.5 MB"} and len(h.sent) == 1
