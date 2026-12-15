"""The pack catalogue of wirefly.dev, read by Manage palette › Install."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from wirefly import __version__
from wirefly.palette import catalog as catalog_mod
from wirefly.palette.catalog import Catalog, parse, runs_here
from wirefly.server import create_app

URL = "https://catalog.test/packs.json"


def entry(name: str = "docker", **over) -> dict:
    return {
        "name": name,
        "title": name.title(),
        "description": f"The {name} pack",
        "version": "0.1.0",
        "license": "MIT",
        "authors": ["X99"],
        "homepage": f"https://github.com/wirefly-dev/wirefly-{name}",
        "url": f"https://github.com/wirefly-dev/wirefly-{name}.git",
        "ref": "main",
        "wirefly": ">=0.1",
        "category": "network",
        "nodes": [{"type": f"{name}-x", "label": "X"}],
        **over,
    }


class Server:
    """A fake wirefly.dev: counts its requests, answers `body`."""

    def __init__(self, body: object = None, status: int = 200, raw: bytes | None = None) -> None:
        self.body = {"packs": [entry()]} if body is None else body
        self.status = status
        self.raw = raw
        self.calls = 0

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            assert str(request.url) == URL
            if self.raw is not None:
                return httpx.Response(self.status, content=self.raw)
            return httpx.Response(self.status, json=self.body)

        return httpx.MockTransport(handle)


@pytest.fixture(autouse=True)
def _url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WIREFLY_CATALOG_URL", URL)


# ---------------------------------------------------------------- parse


def test_parse_keeps_good_entries_and_leaves_the_others_out() -> None:
    packs = parse(
        {
            "packs": [
                entry("docker"),
                entry("bad name!"),
                entry("ssh", url="ssh://git@example.com/x.git"),  # only https from the internet
                entry("opt", url="https://x y"),
                entry("ref", ref="--upload-pack=evil"),
                entry("spec", wirefly="newest"),
                entry("docker", title="Second docker"),  # the first of a name wins
                "not a dict",
                {"name": "nourl"},
            ]
        }
    )
    assert [(p.name, p.title) for p in packs] == [("docker", "Docker")]


@pytest.mark.parametrize("data", [[], {}, {"packs": "x"}, None, "x"])
def test_parse_refuses_what_is_not_a_catalogue(data) -> None:
    with pytest.raises(ValueError, match="not a pack catalogue"):
        parse(data)


def test_parse_reads_at_most_max_packs(monkeypatch) -> None:
    monkeypatch.setattr(catalog_mod, "MAX_PACKS", 3)
    assert len(parse({"packs": [entry(f"p{i}") for i in range(10)]})) == 3


def test_unknown_keys_are_ignored_and_defaults_fill_in() -> None:
    [p] = parse({"packs": [{"name": "mini", "url": "https://example.com/mini.git", "stars": 5}]})
    assert (p.title, p.ref, p.wirefly, p.nodes) == ("", None, "", [])


@pytest.mark.parametrize(
    ("spec", "version", "ok"),
    [("", "0.1.0", True), (">=0.10", "0.17.0", True), (">=0.18", "0.17.0", False), (">=0.11.0.dev0", "0.11.0.dev3", True)],
)
def test_runs_here(spec, version, ok) -> None:
    assert runs_here(spec, version) is ok


# ---------------------------------------------------------------- reading


async def test_read_and_keep_an_hour(monkeypatch) -> None:
    server = Server()
    cat = Catalog(server.transport())
    clock = [1000.0]
    monkeypatch.setattr(catalog_mod.time, "time", lambda: clock[0])
    assert [p.name for p in await cat.get()] == ["docker"]
    await cat.get()
    assert server.calls == 1
    await cat.get(refresh=True)
    assert server.calls == 2
    clock[0] += catalog_mod.TTL + 1
    await cat.get()
    assert server.calls == 3


async def test_a_failed_read_keeps_the_last_good_one() -> None:
    server = Server()
    cat = Catalog(server.transport())
    await cat.get()
    server.status = 503
    packs = await cat.get(refresh=True)
    assert [p.name for p in packs] == ["docker"]
    assert "cannot read the pack catalogue" in cat.error and "503" in cat.error
    server.status = 200
    await cat.get(refresh=True)
    assert cat.error == ""


@pytest.mark.parametrize(
    ("server", "says"),
    [
        (Server(raw=b"{not json"), "Expecting"),
        (Server(raw=b"x" * (catalog_mod.MAX_BYTES + 10)), "larger than 1 MB"),
        (Server(body={"nope": 1}), "not a pack catalogue"),
        (Server(status=404), "404"),
    ],
)
async def test_bad_answers_say_why(server, says) -> None:
    cat = Catalog(server.transport())
    assert await cat.get() == []
    assert says in cat.error


async def test_network_error_is_said() -> None:
    def fail(request):
        raise httpx.ConnectError("no route to host")

    cat = Catalog(httpx.MockTransport(fail))
    assert await cat.get() == []
    assert "no route to host" in cat.error


async def test_file_catalogue_and_refused_schemes(tmp_path, monkeypatch) -> None:
    f = tmp_path / "packs.json"
    f.write_text(json.dumps({"packs": [entry("postgres")]}))
    monkeypatch.setenv("WIREFLY_CATALOG_URL", f"file://{f}")
    cat = Catalog()
    assert [p.name for p in await cat.get()] == ["postgres"]
    monkeypatch.setenv("WIREFLY_CATALOG_URL", "http://insecure.test/packs.json")
    assert await cat.get() == []  # another address: the old list is not shown as if it were this one
    assert "https:// or file://" in cat.error


async def test_listing_says_installed_other_source_and_runs_here() -> None:
    body = {
        "packs": [
            entry("docker"),
            entry("postgres", wirefly=">=999"),
            entry("voice"),
            entry("apple-home"),
        ]
    }
    cat = Catalog(Server(body).transport())
    out = await cat.listing(
        {
            "docker": "https://github.com/wirefly-dev/wirefly-docker",  # the same repository, without .git
            "voice": "https://example.com/someone-else/voice.git",
            "apple-home": None,  # installed by hand: its source is unknown
        }
    )
    rows = {r["name"]: r for r in out["packs"]}
    assert [r["name"] for r in out["packs"]] == ["apple-home", "docker", "postgres", "voice"]
    assert (rows["docker"]["installed"], rows["docker"]["other_source"]) == (True, False)
    assert (rows["voice"]["installed"], rows["voice"]["other_source"]) == (True, True)
    assert (rows["apple-home"]["installed"], rows["apple-home"]["other_source"]) == (True, False)
    assert (rows["postgres"]["installed"], rows["postgres"]["runs_here"]) == (False, False)
    assert rows["docker"]["runs_here"] is True
    assert out["url"] == URL and out["error"] == "" and out["fetched"]


# ---------------------------------------------------------------- route


def test_route_lists_the_catalogue_with_installed_packs(tmp_path: Path) -> None:
    packs = tmp_path / "nodes" / "packs"
    (packs / "docker").mkdir(parents=True)
    (packs / "packs.yaml").write_text("docker:\n  url: https://github.com/wirefly-dev/wirefly-docker.git\n  commit: abc\n")
    server = Server({"packs": [entry("docker"), entry("postgres")]})
    app = create_app(tmp_path)
    app.state.pack_catalog.transport = server.transport()
    with TestClient(app) as c:
        out = c.get("/api/palette/catalog").json()
        assert {r["name"]: r["installed"] for r in out["packs"]} == {"docker": True, "postgres": False}
        c.get("/api/palette/catalog")
        assert server.calls == 1
        c.get("/api/palette/catalog", params={"refresh": True})
        assert server.calls == 2
    assert __version__  # the version runs_here is computed against


def test_route_answers_200_with_the_error_when_offline(tmp_path: Path) -> None:
    def fail(request):
        raise httpx.ConnectError("offline")

    app = create_app(tmp_path)
    app.state.pack_catalog.transport = httpx.MockTransport(fail)
    with TestClient(app) as c:
        r = c.get("/api/palette/catalog")
        assert r.status_code == 200
        assert r.json()["packs"] == [] and "offline" in r.json()["error"]
