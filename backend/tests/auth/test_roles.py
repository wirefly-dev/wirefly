"""Roles: admin, dashboard (uses the widgets), view (read only)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from wirefly import server as server_mod

from wirefly.auth.roles import allowed, visible

from .test_auth import PASSWORD, app_for, login, run_cli, setup_first

ORIGIN = "http://testserver"

FLOWS = {
    "tabs": [
        {
            "id": "home",
            "label": "Home",
            "nodes": [
                {"id": "btn", "type": "ui-button", "config": {"label": "Lights", "payload": "on"}},
                {"id": "fn", "type": "function", "config": {"code": "return msg  # secret logic"}},
                {"id": "dbg", "type": "debug", "config": {}},
            ],
            "edges": [{"source": "btn", "output": 0, "target": "fn"}, {"source": "fn", "output": 0, "target": "dbg"}],
        }
    ]
}


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(app_for(tmp_path), headers={"origin": ORIGIN}) as c:
        setup_first(c)
        assert c.put("/api/flows", json=FLOWS).status_code == 200
        for name, role in (("kitchen", "dashboard"), ("guest", "view")):
            r = c.post("/api/users", json={"name": name, "password": PASSWORD, "role": role})
            assert r.status_code == 200, r.text
        yield c


def as_user(c: TestClient, name: str) -> None:
    """Sign in as `name` in this client (its first password changed)."""
    c.cookies.clear()
    assert login(c, name).status_code == 200
    r = c.put("/api/account/password", json={"current": PASSWORD, "new": PASSWORD + "!"})
    assert r.status_code == 200, r.text
    c.cookies.clear()
    assert login(c, name, PASSWORD + "!").status_code == 200


def test_policy_table() -> None:
    for role in ("dashboard", "view"):
        assert allowed(role, "GET", "/api/flows")
        assert allowed(role, "GET", "/api/html-widgets/plan")
        assert allowed(role, "WS", "/api/ws")
        assert allowed(role, "GET", "/api/account")
        assert allowed(role, "POST", "/api/account/totp/start")
        assert allowed(role, "DELETE", "/api/account/passkeys/abc")
        assert not allowed(role, "POST", "/api/account/tokens")
        assert not allowed(role, "DELETE", "/api/account/tokens/abc")
        assert not allowed(role, "PUT", "/api/flows")
        assert not allowed(role, "PUT", "/api/dashboard")
        assert not allowed(role, "GET", "/api/users")
        assert not allowed(role, "GET", "/api/settings")
        assert not allowed(role, "POST", "/api/nodes/x/inject")
        assert not allowed(role, "GET", "/api/studio/nodes")
        assert not allowed(role, "POST", "/mcp")
        assert not allowed(role, "GET", "/api/flowsx")
    assert allowed("dashboard", "POST", "/api/widgets/btn")
    assert allowed("dashboard", "POST", "/api/widgets/btn/state")
    assert allowed("dashboard", "POST", "/api/widgets/up/file")
    assert not allowed("view", "POST", "/api/widgets/btn")
    assert not allowed("view", "POST", "/api/widgets/btn/state")
    assert not allowed("view", "POST", "/api/widgets/up/file")
    assert allowed("admin", "PUT", "/api/flows")


def test_events_filter() -> None:
    w = {"btn"}
    assert visible({"t": "log", "entry": {}}, w) is None
    assert visible({"t": "wire", "edge": "a->b", "msg": {}}, w) is None
    assert visible({"t": "ai-change"}, w) is None
    assert visible({"t": "settings"}, w) is None
    assert visible({"t": "pack-updates"}, w) is None
    assert visible({"t": "value", "node": "btn", "value": 1}, w) is not None
    assert visible({"t": "value", "node": "fn", "value": 1}, w) is None
    assert visible({"t": "status", "node": "fn", "status": {}}, w) is None
    assert visible({"t": "toast", "text": "door open"}, w) is not None
    assert visible({"t": "toast", "text": "froze", "admins": True}, w) is None
    batch = visible({"t": "batch", "events": [{"t": "log"}, {"t": "point", "node": "btn"}]}, w)
    assert batch == {"t": "batch", "events": [{"t": "point", "node": "btn"}]}
    assert visible({"t": "batch", "events": [{"t": "log"}]}, w) is None
    snap = visible({"t": "snapshot", "rev": 3, "statuses": {"btn": 1, "fn": 2}, "values": {"fn": 1}, "series": {}, "log": [1]}, w)
    assert snap == {"t": "snapshot", "rev": 3, "statuses": {"btn": 1}, "values": {}, "series": {}, "log": []}


def test_dashboard_account_sees_widgets_only(client: TestClient) -> None:
    as_user(client, "kitchen")
    status = client.get("/api/auth/status").json()
    assert status["role"] == "dashboard" and status["user"] == "kitchen"
    flows = client.get("/api/flows").json()
    assert [n["id"] for n in flows["tabs"][0]["nodes"]] == ["btn"]
    assert flows["tabs"][0]["edges"] == [] and flows["subflows"] == []
    assert client.get("/api/dashboard").status_code == 200
    assert client.get("/api/node-types").status_code == 200
    for method, path in (
        ("put", "/api/flows"),
        ("put", "/api/dashboard"),
        ("get", "/api/users"),
        ("get", "/api/settings"),
        ("post", "/api/nodes/btn/inject"),
        ("get", "/api/palette/packs"),
    ):
        r = getattr(client, method)(path, **({"json": {}} if method in ("put", "post") else {}))
        assert r.status_code == 403, (method, path, r.text)
        assert r.json()["role"] == "dashboard"
    assert client.post("/api/account/tokens", json={"name": "x"}).status_code == 403


def test_dashboard_account_uses_widgets(client: TestClient) -> None:
    as_user(client, "kitchen")
    assert client.post("/api/widgets/btn", json={"value": True}).status_code == 200
    # a node that is not a widget, through the widget route: refused
    assert client.post("/api/widgets/fn", json={"value": True}).status_code == 403
    assert client.post("/api/widgets/fn/state", json={"topic": None, "value": 1}).status_code == 403
    assert client.post("/api/widgets/fn/file", content=b"x").status_code == 403


def test_view_account_reads_only(client: TestClient) -> None:
    as_user(client, "guest")
    assert client.get("/api/flows").status_code == 200
    assert client.post("/api/widgets/btn", json={"value": True}).status_code == 403
    assert client.post("/api/widgets/btn/state", json={"topic": None, "value": 1}).status_code == 403
    # its own account: yes
    assert client.get("/api/account").json()["role"] == "view"
    assert client.post("/api/account/totp/start").status_code == 200


def test_live_connection_filtered(client: TestClient) -> None:
    rt = client.app.state.runtime
    as_user(client, "kitchen")
    with client.websocket_connect("/api/ws") as ws:
        snap = ws.receive_json()
        assert snap["t"] == "snapshot" and snap["log"] == []
        rt.bus.emit({"t": "log", "entry": {"secret": 1}})
        rt.bus.emit({"t": "wire", "edge": "btn->fn", "msg": {}})
        rt.set_widget_value("btn", "pressed")
        frame = ws.receive_json()
        assert frame == {"t": "batch", "events": [{"t": "value", "node": "btn", "value": "pressed"}]}


def test_admin_live_connection_unfiltered(client: TestClient) -> None:
    rt = client.app.state.runtime
    with client.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        rt.bus.emit({"t": "log", "entry": {"x": 1}})
        frame = ws.receive_json()
        assert frame["events"][0]["t"] == "log"


def test_roles_managed_by_admins(client: TestClient) -> None:
    users = {u["name"]: u["role"] for u in client.get("/api/users").json()}
    assert users == {"x99": "admin", "kitchen": "dashboard", "guest": "view"}
    assert client.post("/api/users", json={"name": "bad", "password": PASSWORD, "role": "boss"}).status_code == 400
    assert client.put("/api/users/guest/role", json={"role": "dashboard"}).status_code == 200
    # the last admin stays admin, and stays
    r = client.put("/api/users/x99/role", json={"role": "view"})
    assert r.status_code == 409 and "last admin" in r.json()["detail"]
    assert client.delete("/api/users/x99").status_code == 409
    assert client.put("/api/users/kitchen/role", json={"role": "admin"}).status_code == 200
    assert client.put("/api/users/x99/role", json={"role": "view"}).status_code == 200
    # x99 is a viewer now: its own session follows at once
    assert client.get("/api/users").status_code == 403


def test_demoted_admin_loses_its_tokens(client: TestClient) -> None:
    token = client.post("/api/account/tokens", json={"name": "script"}).json()["token"]
    bearer = {"authorization": f"Bearer {token}"}
    client.post("/api/users", json={"name": "other", "password": PASSWORD, "role": "admin"})
    assert client.get("/api/info", headers=bearer).status_code == 200
    assert client.put("/api/users/x99/role", json={"role": "dashboard"}).status_code == 200
    client.cookies.clear()
    assert client.get("/api/info", headers=bearer).status_code == 401
    assert client.app.state.auth.store.tokens == {}


def test_role_from_the_command_line(client: TestClient, tmp_path: Path) -> None:
    assert run_cli("user", "add", "tablet", str(tmp_path), "--role", "view", stdin=PASSWORD + "\n").returncode == 0
    assert "tablet  view" in run_cli("user", "list", str(tmp_path)).stdout
    assert run_cli("user", "role", "tablet", "dashboard", str(tmp_path)).returncode == 0
    assert "tablet  dashboard" in run_cli("user", "list", str(tmp_path)).stdout
    bad = run_cli("user", "role", "x99", "view", str(tmp_path))
    assert bad.returncode == 1 and "last admin" in bad.stderr


def test_unknown_role_in_file_grants_least(client: TestClient) -> None:
    auth = client.app.state.auth
    auth.store.users["guest"]["role"] = "superuser"
    assert auth.role_of("guest") == "view"
    assert auth.role_of("x99") == "admin"
    del auth.store.users["kitchen"]["role"]  # accounts made before roles
    assert auth.role_of("kitchen") == "admin"


# ------------------------------------------- the live connection follows the account


def signed_in_as(client: TestClient, name: str, role: str) -> TestClient:
    """Another browser, signed in as a new account `name` of this role."""
    r = client.post("/api/users", json={"name": name, "password": PASSWORD, "role": role})
    assert r.status_code == 200, r.text
    other = TestClient(client.app, headers={"origin": ORIGIN})
    as_user(other, name)
    return other


def closed_with(ws, rt) -> int:  # noqa: ANN001 - a TestClient WebSocket session
    """The close code the live connection gets at its next frame."""
    rt.bus.emit({"t": "log", "entry": {"secret": "not for them"}})
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_json()
    return exc.value.code


def test_live_connection_of_a_demoted_admin_closes(client: TestClient) -> None:
    rt = client.app.state.runtime
    ops = signed_in_as(client, "ops", "admin")
    with ops.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert client.put("/api/users/ops/role", json={"role": "view"}).status_code == 200
        assert closed_with(ws, rt) == 4403  # not one more debug entry
    with ops.websocket_connect("/api/ws") as ws:  # back, as what it is now
        assert ws.receive_json()["log"] == []


def test_live_connection_of_a_promoted_account_closes_to_get_more(client: TestClient) -> None:
    rt = client.app.state.runtime
    guest = signed_in_as(client, "visitor", "view")
    with guest.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert client.put("/api/users/visitor/role", json={"role": "admin"}).status_code == 200
        assert closed_with(ws, rt) == 4403


def test_live_connection_of_a_removed_account_closes(client: TestClient) -> None:
    rt = client.app.state.runtime
    ops = signed_in_as(client, "ops", "admin")
    with ops.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert client.delete("/api/users/ops").status_code == 200
        assert closed_with(ws, rt) == 4401


def test_live_connection_closes_at_sign_out(client: TestClient) -> None:
    rt = client.app.state.runtime
    ops = signed_in_as(client, "ops", "admin")
    with ops.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert ops.post("/api/auth/logout").status_code == 200
        assert closed_with(ws, rt) == 4401


def test_live_connection_of_another_session_closes_when_the_password_changes(client: TestClient) -> None:
    rt = client.app.state.runtime
    intruder = signed_in_as(client, "ops", "admin")
    owner = TestClient(client.app, headers={"origin": ORIGIN})
    assert login(owner, "ops", PASSWORD + "!").status_code == 200
    with intruder.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        r = owner.put("/api/account/password", json={"current": PASSWORD + "!", "new": PASSWORD + "?"})
        assert r.status_code == 200, r.text
        assert closed_with(ws, rt) == 4401


def test_an_idle_live_connection_is_checked_too(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(server_mod, "LIVE_RECHECK", 0.05)
    ops = signed_in_as(client, "ops", "admin")
    with ops.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert client.put("/api/users/ops/role", json={"role": "dashboard"}).status_code == 200
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()  # no event at all: the periodic check closes it
        assert exc.value.code == 4403


def test_live_connection_of_an_unchanged_account_stays_open(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(server_mod, "LIVE_RECHECK", 0.05)
    rt = client.app.state.runtime
    with client.websocket_connect("/api/ws") as ws:
        ws.receive_json()
        assert client.put("/api/users/guest/role", json={"role": "dashboard"}).status_code == 200  # someone else
        rt.bus.emit({"t": "log", "entry": {"x": 1}})
        assert ws.receive_json()["events"][0]["t"] == "log"
