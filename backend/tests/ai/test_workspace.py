"""The AI workspace: the AI's changes to its own tabs, refused changes, the history, undo, and bus events."""

import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from wirefly.ai.workspace import AiConflict, AiError, from_api_tab, layout
from wirefly.nodes.mqtt import BrokerConnection
from wirefly.registry import default_registry
from wirefly.server import create_app

REG = default_registry()

# the user's own tab: an AI change must never touch it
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


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """The MQTT broker node would connect at start: its connection is never started here."""
    monkeypatch.setattr(BrokerConnection, "start", lambda self: None)


def call(client: TestClient, fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Run one of the workspace's coroutines on the app's own event loop."""
    return client.portal.call(lambda: fn(*args, **kwargs))


def tabs_of(client: TestClient) -> dict[str, dict]:
    return {t["id"]: t for t in client.get("/api/flows").json()["tabs"]}


def put_user_tabs(client: TestClient, tabs: list[dict] = USER_TABS) -> None:
    r = client.put("/api/flows", json={"tabs": tabs})
    assert r.status_code == 200, r.text


def wait_for(pred, timeout: float = 2.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_create_deploys_an_ai_tab(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        assert res.errors == {} and res.field_errors == {}
        tab = tabs_of(client)[res.tab_id]
        assert tab["owner"] == "ai" and tab["label"] == "Blink"
        assert yaml.safe_load((tmp_path / "flows" / f"{res.tab_id}.yaml").read_text())["owner"] == "ai"

        client.post("/api/nodes/tick/inject")
        runtime = client.app.state.runtime
        assert wait_for(lambda: any(e["kind"] == "debug" and e["value"].get("payload") == 21 for e in runtime.debug_log))


def test_update_replaces_content_and_label(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        call(client, ai.update, res.tab_id, [{"id": "only", "type": "debug"}], label="Quiet")
        tab = tabs_of(client)[res.tab_id]
        assert tab["label"] == "Quiet" and [n["id"] for n in tab["nodes"]] == ["only"]

        call(client, ai.update, res.tab_id, BLINK)  # no label given: the label stays
        tab = tabs_of(client)[res.tab_id]
        assert tab["label"] == "Quiet" and [n["id"] for n in tab["nodes"]] == ["tick", "show"]


def test_delete_removes_the_tab(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        call(client, ai.delete, res.tab_id)
        assert res.tab_id not in tabs_of(client)


def test_user_tabs_are_refused(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        put_user_tabs(client)
        with pytest.raises(AiError, match="not an AI tab"):
            call(client, ai.update, "home", BLINK)
        with pytest.raises(AiError, match="not an AI tab"):
            call(client, ai.delete, "home")
        with pytest.raises(AiError, match="not an AI tab"):
            ai.ai_tab("home")
        assert [n["id"] for n in tabs_of(client)["home"]["nodes"]] == ["inj", "dbg"]


def test_create_refuses_ids_used_elsewhere(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        put_user_tabs(client)
        rev = client.get("/api/flows").json()["rev"]
        with pytest.raises(AiError, match='node id "inj" is already used in tab "Living room": pick another id'):
            call(client, ai.create, "Mine", [{"id": "inj", "type": "debug"}])
        assert client.get("/api/flows").json()["rev"] == rev  # nothing deployed
        assert set(tabs_of(client)) == {"home"}

        res = call(client, ai.create, "Blink", BLINK)
        with pytest.raises(AiError, match='node id "dbg" is already used in tab "Living room"'):
            call(client, ai.update, res.tab_id, [{"id": "dbg", "type": "debug"}])


def test_wires_must_stay_in_the_tab(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        put_user_tabs(client)
        rev = client.get("/api/flows").json()["rev"]
        with pytest.raises(AiError, match='"ghost", which is not a node of this flow'):
            call(client, ai.create, "Bad", [{"id": "a", "type": "inject", "wires": [["ghost"]]}])
        with pytest.raises(AiError, match='"dbg", which is not a node of this flow'):
            call(client, ai.create, "Bad", [{"id": "a", "type": "inject", "wires": [["dbg"]]}])
        assert client.get("/api/flows").json()["rev"] == rev


def test_server_ref_reuses_a_user_server(tmp_path: Path) -> None:
    broker_tab = [
        {"id": "home", "label": "Home", "nodes": [{"id": "mq", "type": "mqtt-broker", "config": {"address": "mqtt.local:1883"}}]}
    ]
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        put_user_tabs(client, broker_tab)
        res = call(
            client,
            ai.create,
            "Sensors",
            [
                {"id": "ref", "type": "server-ref", "config": {"server": "mq"}},
                {"id": "sub", "type": "mqtt-in", "config": {"topic": "sensors/#"}, "uses": {"broker": "ref"}},
            ],
        )
        assert res.errors == {} and res.field_errors == {}
        runtime = client.app.state.runtime
        assert runtime.resolve_server("ref") == "mq"
        assert runtime.defs["sub"].uses == {"broker": "ref"}

        # a server of another flow is not reachable without a server-ref: refused, not silently dropped
        with pytest.raises(AiError, match='uses "broker" points to "mq", which is not a node of this flow'):
            call(client, ai.create, "Direct", [{"id": "sub2", "type": "mqtt-in", "config": {"topic": "x"}, "uses": {"broker": "mq"}}])


def test_layout_fills_missing_positions() -> None:
    chain = [
        {"id": "a", "type": "debug", "wires": [["b"]]},
        {"id": "b", "type": "debug", "wires": [["c"]]},
        {"id": "c", "type": "debug"},
    ]
    layout(chain)
    assert [(n["x"], n["y"]) for n in chain] == [(0, 0), (250, 0), (500, 0)]

    # fan-out: the column is the longest distance from a root; given positions are kept
    fan = [
        {"id": "s", "type": "inject", "wires": [["x", "y"]]},
        {"id": "x", "type": "debug"},
        {"id": "y", "type": "debug", "wires": [["z"]]},
        {"id": "z", "type": "debug"},
        {"id": "keep", "type": "debug", "x": 7, "y": 9},
    ]
    layout(fan)
    assert [(n["id"], n["x"], n["y"]) for n in fan] == [
        ("s", 0, 0),
        ("x", 250, 0),
        ("y", 250, 100),
        ("z", 500, 0),
        ("keep", 7, 9),
    ]


def test_ai_change_moves_rev_so_editor_deploy_conflicts(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        editor_copy = client.get("/api/flows").json()  # what the editor has, before the AI's change
        base = editor_copy["rev"]
        call(client, ai.create, "Blink", BLINK)
        r = client.put(f"/api/flows?base={base}", json=editor_copy)
        assert r.status_code == 409 and "another editor" in r.json()["detail"]
        assert len(tabs_of(client)) == 1  # the editor's stale copy did not overwrite the AI's tab


def test_undo_create_update_delete(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        c1 = call(client, ai.create, "Blink", BLINK)
        c2 = call(client, ai.update, c1.tab_id, [{"id": "only", "type": "debug"}], label="Renamed")
        c3 = call(client, ai.delete, c1.tab_id)
        assert c1.tab_id not in tabs_of(client)

        rev = call(client, ai.undo, c3.change_id)  # the deleted tab comes back as it was
        assert rev > c3.rev
        tab = tabs_of(client)[c1.tab_id]
        assert tab["label"] == "Renamed" and [n["id"] for n in tab["nodes"]] == ["only"]

        call(client, ai.undo, c2.change_id)  # back to the first version
        tab = tabs_of(client)[c1.tab_id]
        assert tab["label"] == "Blink" and [n["id"] for n in tab["nodes"]] == ["tick", "show"]

        call(client, ai.undo, c1.change_id)  # the created tab is removed
        assert c1.tab_id not in tabs_of(client)


def test_undo_only_latest_change_of_a_tab(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        c1 = call(client, ai.create, "Blink", BLINK)
        c2 = call(client, ai.update, c1.tab_id, BLINK, label="Second")
        other = call(client, ai.create, "Other", [{"id": "tick2", "type": "debug"}])  # another tab does not block
        with pytest.raises(AiConflict, match="not the latest change"):
            call(client, ai.undo, c1.change_id)
        call(client, ai.undo, c2.change_id)
        call(client, ai.undo, c1.change_id)
        assert set(tabs_of(client)) == {other.tab_id}


def test_undo_refused_after_keep_as_my_flow(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        flows = client.get("/api/flows").json()  # the editor's "Keep as my flow" on the tab
        for t in flows["tabs"]:
            if t["id"] == res.tab_id:
                t["owner"] = ""
        assert client.put("/api/flows", json=flows).status_code == 200
        with pytest.raises(AiConflict, match="no longer an AI tab"):
            call(client, ai.undo, res.change_id)
        assert tabs_of(client)[res.tab_id]["owner"] == ""


def test_undo_refused_when_tab_changed_since(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        flows = client.get("/api/flows").json()  # the user edits the AI tab
        for t in flows["tabs"]:
            if t["id"] == res.tab_id:
                t["nodes"][0]["config"]["payload"] = "99"
        assert client.put("/api/flows", json=flows).status_code == 200
        with pytest.raises(AiConflict, match="changed since"):
            call(client, ai.undo, res.change_id)
        assert tabs_of(client)[res.tab_id]["nodes"][0]["config"]["payload"] == "99"  # the user's edit is kept


def test_undo_route_status_codes(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        c1 = call(client, ai.create, "Blink", BLINK)
        c2 = call(client, ai.update, c1.tab_id, BLINK, label="Second")
        assert client.post("/api/ai/undo/nope").status_code == 404

        r = client.post(f"/api/ai/undo/{c1.change_id}")  # not the latest change of its tab
        assert r.status_code == 409 and "not the latest change" in r.json()["detail"]

        r = client.post(f"/api/ai/undo/{c2.change_id}")
        assert r.status_code == 200 and isinstance(r.json()["rev"], int)
        assert client.post(f"/api/ai/undo/{c2.change_id}").status_code == 404  # undone: gone from the history


def test_bus_event_on_each_change(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        queue = client.app.state.runtime.bus.subscribe()
        c1 = call(client, ai.create, "Blink", BLINK)
        c2 = call(client, ai.update, c1.tab_id, BLINK)
        call(client, ai.undo, c2.change_id)
        c3 = call(client, ai.delete, c1.tab_id)
        call(client, ai.undo, c3.change_id)

        events = []
        while not queue.empty():
            event = queue.get_nowait()
            if event["t"] == "ai-change":
                events.append(event)
        assert [(e["action"], e["id"], e["tab"], e["label"], e["undo"]) for e in events] == [
            ("created", c1.change_id, c1.tab_id, "Blink", False),
            ("updated", c2.change_id, c1.tab_id, "Blink", False),
            ("updated", c2.change_id, c1.tab_id, "Blink", True),  # the undo of the update
            ("deleted", c3.change_id, c1.tab_id, "Blink", False),
            ("created", c3.change_id, c1.tab_id, "Blink", True),  # the undo of the delete
        ]


def test_bad_input_is_an_ai_error_and_deploys_nothing(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        rev = client.get("/api/flows").json()["rev"]
        with pytest.raises(AiError, match="unknown field wire"):
            call(client, ai.create, "X", [{"id": "a", "type": "inject", "wire": [["b"]]}])
        with pytest.raises(AiError, match='node "bad/id"'):
            call(client, ai.create, "X", [{"id": "bad/id", "type": "debug"}])
        with pytest.raises(AiError, match="label"):
            call(client, ai.create, "x" * 300, BLINK)
        assert client.get("/api/flows").json()["rev"] == rev
        assert tabs_of(client) == {}


def test_from_api_tab_gives_the_file_shape(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path, registry=REG)) as client:
        ai = client.app.state.ai
        res = call(client, ai.create, "Blink", BLINK)
        nodes = {n["id"]: n for n in from_api_tab(ai.ai_tab(res.tab_id))}
        assert nodes["tick"]["wires"] == [["show"]] and "uses" not in nodes["tick"]
        assert "wires" not in nodes["show"]
        assert nodes["tick"]["x"] == 0 and nodes["show"]["x"] == 250  # laid out by the workspace


async def test_ai_change_and_editor_deploy_at_once_keep_both(tmp_path: Path) -> None:
    """An editor deploy in flight when the AI changes its tab: the AI's change is built after it, not on stale flows."""
    import asyncio

    import httpx

    app = create_app(tmp_path, registry=REG)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            put = asyncio.ensure_future(client.put("/api/flows", json={"tabs": USER_TABS}))
            # the editor's deploy holds the deploy lock (the workspace shares it): the AI comes in meanwhile
            async with asyncio.timeout(2):
                while not app.state.ai._lock.locked():
                    await asyncio.sleep(0)
            change = await app.state.ai.create("Blink", BLINK)
            res = await put
            assert res.status_code == 200
            tabs = {t["id"]: t for t in (await client.get("/api/flows")).json()["tabs"]}
            assert "home" in tabs and change.tab_id in tabs
