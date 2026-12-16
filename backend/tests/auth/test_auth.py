"""Sign-in over the API: the gate, the first account, sessions, access tokens, TOTP, recovery codes, passkeys."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from wirefly.auth import AuthConfig
from wirefly.auth import totp
from wirefly.auth.service import BROWSER_IDLE, REMEMBER_IDLE, SESSION_COOKIE
from wirefly.server import create_app

from .softkey import SoftKey

ORIGIN = "http://testserver"
PASSWORD = "correct horse battery"


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


def app_for(tmp_path: Path, clock: Clock | None = None, **config: Any):
    app = create_app(tmp_path, auth=AuthConfig(**config))
    if clock:
        app.state.auth.clock = clock
    return app


@pytest.fixture
def client(tmp_path: Path, clock: Clock):
    with TestClient(app_for(tmp_path, clock), headers={"origin": ORIGIN}) as c:
        yield c


def setup_first(c: TestClient, name: str = "x99", password: str = PASSWORD) -> None:
    r = c.post("/api/auth/setup", json={"code": c.app.state.auth.setup_code, "name": name, "password": password})
    assert r.status_code == 200, r.text


def fresh(c: TestClient) -> TestClient:
    """Another browser on the same server: no cookie."""
    other = TestClient(c.app, headers={"origin": ORIGIN})
    return other


def login(c: TestClient, name: str = "x99", password: str = PASSWORD, remember: bool = True):
    return c.post("/api/auth/login", json={"name": name, "password": password, "remember": remember})


# ------------------------------------------------------------- the gate


def test_everything_closed_before_the_first_account(client: TestClient) -> None:
    r = client.get("/api/flows")
    assert r.status_code == 401 and r.json()["setup"] is True
    assert client.get("/api/info").status_code == 401
    assert client.post("/mcp", json={}).status_code == 401
    assert client.get("/api/health").json() == {"ok": True}
    status = client.get("/api/auth/status").json()
    assert status == {"enabled": True, "setup": True, "signed_in": False, "user": None, "local": False, "must_change": False, "role": None}


def test_the_live_connection_needs_a_session(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws") as ws:
            ws.receive_json()
    setup_first(client)
    with client.websocket_connect("/api/ws") as ws:
        assert ws.receive_json()["t"] == "snapshot"


def test_flow_endpoints_stay_public(client: TestClient) -> None:
    setup_first(client)
    nodes = [{"id": "in", "type": "http-in", "config": {"method": "GET", "url": "/hello"}}, {"id": "out", "type": "http-response", "config": {}}]
    body = {"tabs": [{"id": "t1", "label": "Tab", "nodes": nodes, "edges": [{"source": "in", "output": 0, "target": "out"}]}]}
    assert client.put("/api/flows", json=body).status_code == 200
    client.cookies.clear()  # a stranger (the same client: the runtime answers on its event loop)
    assert client.get("/hello").status_code == 200  # the flow's own endpoint
    assert client.get("/api/flows").status_code == 401


def test_sign_in_off_leaves_everything_open(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:  # what tests and embedding get
        assert c.get("/api/flows").status_code == 200
        assert c.get("/api/auth/status").json()["signed_in"] is True
    with TestClient(app_for(tmp_path, enabled=False)) as c:  # WIREFLY_AUTH=off
        assert c.get("/api/flows").status_code == 200
    assert not (tmp_path / "auth.yaml").exists()


def test_the_desktop_window_needs_no_sign_in(tmp_path: Path) -> None:
    app = app_for(tmp_path, trust_loopback=True)
    with TestClient(app, base_url="http://127.0.0.1:1890", client=("127.0.0.1", 5000)) as here:
        assert here.get("/api/flows").status_code == 200
        assert here.get("/api/auth/status").json()["local"] is True
        assert here.get("/api/account").status_code == 409  # no account is used here
        assert here.post("/api/users", json={"name": "phone", "password": PASSWORD}).status_code == 200  # for other devices
        lan = TestClient(app, client=("192.168.1.30", 5000), headers={"origin": ORIGIN})
        assert lan.get("/api/flows").status_code == 401
        assert login(lan, "phone").status_code == 200


@pytest.mark.parametrize("host", ["evil.example:1890", "evil.example", "192.168.1.20:1890", ""])
def test_a_site_rebound_to_127_0_0_1_is_not_the_desktop_window(tmp_path: Path, host: str) -> None:
    """DNS rebinding: the request comes from this computer, but the page's own name is its Host."""
    app = app_for(tmp_path, trust_loopback=True)
    with TestClient(app, client=("127.0.0.1", 5000)) as here:
        headers = {"host": host, "origin": f"http://{host}"} if host else {"host": ""}
        assert here.get("/api/flows", headers=headers).status_code == 401
        assert here.put("/api/flows", json={"flows": []}, headers=headers).status_code in (401, 403)


@pytest.mark.parametrize("host", ["127.0.0.1:1890", "localhost:1890", "[::1]:1890", "LOCALHOST"])
def test_the_desktop_window_on_every_local_name(tmp_path: Path, host: str) -> None:
    app = app_for(tmp_path, trust_loopback=True)
    with TestClient(app, client=("127.0.0.1", 5000)) as here:
        assert here.get("/api/flows", headers={"host": host}).status_code == 200


def test_other_sites_cannot_sign_in(client: TestClient) -> None:
    setup_first(client)
    r = client.post("/api/auth/login", json={"name": "x99", "password": PASSWORD}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


# ------------------------------------------------------------- the first account


def test_the_first_account_needs_the_setup_code(client: TestClient, tmp_path: Path) -> None:
    bad = client.post("/api/auth/setup", json={"code": "AAAA-BBBB-CCCC", "name": "x99", "password": PASSWORD})
    assert bad.status_code == 403
    code = client.app.state.auth.setup_code
    assert client.post("/api/auth/setup", json={"code": code, "name": "X 99", "password": PASSWORD}).status_code == 400
    assert client.post("/api/auth/setup", json={"code": code, "name": "x99", "password": "short"}).status_code == 400
    r = client.post("/api/auth/setup", json={"code": code.lower().replace("-", " "), "name": "X99", "password": PASSWORD})
    assert r.status_code == 200 and r.json() == {"done": True, "user": "x99"}
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=lax" in r.headers["set-cookie"].lower()
    assert client.get("/api/flows").status_code == 200
    again = fresh(client).post("/api/auth/setup", json={"code": code, "name": "eve", "password": PASSWORD})
    assert again.status_code == 409
    f = tmp_path / "auth.yaml"
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert "/auth.yaml" in (tmp_path / ".gitignore").read_text().splitlines()
    assert PASSWORD not in f.read_text()


def test_the_setup_code_is_throttled(client: TestClient) -> None:
    for _ in range(5):
        client.post("/api/auth/setup", json={"code": "AAAA-BBBB-CCCC", "name": "x99", "password": PASSWORD})
    r = client.post("/api/auth/setup", json={"code": client.app.state.auth.setup_code, "name": "x99", "password": PASSWORD})
    assert r.status_code == 429


# ------------------------------------------------------------- password sign-in, sessions


def test_sign_in_and_out(client: TestClient) -> None:
    setup_first(client)
    other = fresh(client)
    assert login(other, password="wrong password").status_code == 401
    unknown = login(other, name="nobody")
    assert unknown.status_code == 401 and unknown.json()["detail"] == "wrong name or password"  # same answer
    r = login(other)
    assert r.status_code == 200 and r.json()["done"]
    assert other.get("/api/flows").status_code == 200
    assert other.get("/api/auth/status").json()["user"] == "x99"
    assert other.post("/api/auth/logout").status_code == 200
    assert other.get("/api/flows").status_code == 401


def test_failures_make_the_next_attempts_wait(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    other = fresh(client)
    for _ in range(5):
        assert login(other, password="wrong password").status_code == 401
    r = login(other)
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    clock.now += 2
    assert login(other).status_code == 200  # a success resets the count
    assert login(other, password="wrong password").status_code == 401


def test_sessions_expire_without_use(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    kept, short = fresh(client), fresh(client)
    login(kept, remember=True)
    r = login(short, remember=False)
    assert "max-age" not in r.headers["set-cookie"].lower()  # the cookie ends with the browser
    clock.now += BROWSER_IDLE + 1
    assert short.get("/api/flows").status_code == 401
    assert kept.get("/api/flows").status_code == 200
    clock.now += REMEMBER_IDLE - 10
    assert kept.get("/api/flows").status_code == 200  # used: 30 more days
    clock.now += REMEMBER_IDLE + 1
    assert kept.get("/api/flows").status_code == 401


def test_sessions_listed_and_ended(client: TestClient) -> None:
    setup_first(client)
    phone = fresh(client)
    login(phone)
    sessions = client.get("/api/account").json()["sessions"]
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    theirs = next(s for s in sessions if not s["current"])
    assert client.delete(f"/api/account/sessions/{theirs['id']}").status_code == 200
    assert phone.get("/api/flows").status_code == 401
    login(phone)
    assert client.post("/api/account/sessions/others/end").json() == {"ended": 1}
    assert phone.get("/api/flows").status_code == 401 and client.get("/api/flows").status_code == 200


def test_a_new_password_ends_the_other_sessions(client: TestClient) -> None:
    setup_first(client)
    phone = fresh(client)
    login(phone)
    assert client.put("/api/account/password", json={"current": "not it at all", "new": "another long one"}).status_code == 403
    assert client.put("/api/account/password", json={"current": PASSWORD, "new": "another long one"}).status_code == 200
    assert client.get("/api/flows").status_code == 200
    assert phone.get("/api/flows").status_code == 401
    assert login(phone).status_code == 401 and login(phone, password="another long one").status_code == 200


# ------------------------------------------------------------- accounts


def test_accounts_added_by_another_change_their_first_password(client: TestClient) -> None:
    setup_first(client)
    assert client.post("/api/users", json={"name": "Sam", "password": "first password"}).status_code == 200
    assert client.post("/api/users", json={"name": "sam", "password": "first password"}).status_code == 409
    sam = fresh(client)
    assert login(sam, "sam", "first password").status_code == 200
    assert sam.get("/api/auth/status").json()["must_change"] is True
    r = sam.get("/api/flows")
    assert r.status_code == 403 and r.json()["must_change"]
    assert sam.put("/api/account/password", json={"current": "first password", "new": "sam's own password"}).status_code == 200
    assert sam.get("/api/flows").status_code == 200
    names = [u["name"] for u in client.get("/api/users").json()]
    assert names == ["sam", "x99"]


def test_the_last_account_stays(client: TestClient) -> None:
    setup_first(client)
    assert client.delete("/api/users/x99").status_code == 409
    client.post("/api/users", json={"name": "sam", "password": "first password"})
    sam = fresh(client)
    login(sam, "sam", "first password")
    assert client.delete("/api/users/sam").status_code == 200
    assert sam.get("/api/flows").status_code == 401  # its sessions went with it
    assert client.delete("/api/users/nobody").status_code == 404


def test_the_file_is_read_again_when_changed(client: TestClient, tmp_path: Path) -> None:
    setup_first(client)
    from wirefly.auth import Auth

    import asyncio

    outside = Auth(tmp_path / "auth.yaml", AuthConfig(enabled=False))  # what `wirefly user add` does
    asyncio.run(outside.add_user("cli", "made by the cli", must_change=False))
    assert login(fresh(client), "cli", "made by the cli").status_code == 200


# ------------------------------------------------------------- access tokens


def test_access_tokens(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    made = client.post("/api/account/tokens", json={"name": "backup script", "expires": "30d"}).json()
    token = made["token"]
    assert token.startswith("wfy_") and len(token) == 47
    script = TestClient(client.app, headers={"authorization": f"Bearer {token}"})
    assert script.get("/api/flows").status_code == 200
    assert script.post("/mcp", json={}).status_code != 401
    listed = client.get("/api/account").json()["tokens"]
    assert [t["name"] for t in listed] == ["backup script"] and "token" not in listed[0]
    assert token not in (Path(client.app.state.auth.store.path)).read_text()
    clock.now += 31 * 86400
    assert script.get("/api/flows").status_code == 401  # expired
    login(client)  # its own session ended too, 30 days without use
    forever = client.post("/api/account/tokens", json={"name": "ci", "expires": "never"}).json()
    other = TestClient(client.app, headers={"authorization": f"Bearer {forever['token']}"})
    assert other.get("/api/flows").status_code == 200
    assert client.delete(f"/api/account/tokens/{forever['id']}").status_code == 200
    assert other.get("/api/flows").status_code == 401
    assert client.post("/api/account/tokens", json={"name": "x", "expires": "2w"}).status_code == 400
    assert TestClient(client.app, headers={"authorization": "Bearer wfy_madeup"}).get("/api/flows").status_code == 401


def test_the_mcp_token_still_opens_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WIREFLY_MCP_TOKEN", "mcp-secret")
    with TestClient(app_for(tmp_path)) as c:
        assert c.post("/mcp", json={}).status_code == 401
        assert c.post("/mcp", json={}, headers={"authorization": "Bearer mcp-secret"}).status_code != 401
        assert c.get("/api/flows", headers={"authorization": "Bearer mcp-secret"}).status_code == 401  # MCP only


# ------------------------------------------------------------- TOTP


def test_totp_matches_rfc_6238() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
    assert totp.code_at(secret, totp.step_of(59), digits=8) == "94287082"
    assert totp.code_at(secret, totp.step_of(1111111109), digits=8) == "07081804"
    assert totp.code_at(secret, totp.step_of(1234567890), digits=8) == "89005924"
    assert totp.code_at(secret, totp.step_of(20000000000), digits=8) == "65353130"


def enable_totp(c: TestClient, clock: Clock) -> tuple[str, list[str]]:
    started = c.post("/api/account/totp/start").json()
    assert started["uri"].startswith("otpauth://totp/Wirefly%3Ax99?secret=")
    assert c.post("/api/account/totp/confirm", json={"code": "000000"}).status_code == 400
    code = totp.code_at(started["secret"], totp.step_of(clock.now))
    codes = c.post("/api/account/totp/confirm", json={"code": code}).json()["recovery_codes"]
    return started["secret"], codes


def test_two_factor_sign_in(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    secret, codes = enable_totp(client, clock)
    assert len(codes) == 10 and all(len(c) == 9 and c[4] == "-" for c in codes)
    other = fresh(client)
    r = login(other)
    assert r.json()["done"] is False and r.json()["methods"] == ["totp", "recovery"]
    ticket = r.json()["ticket"]
    assert other.get("/api/flows").status_code == 401  # the password alone is not enough
    assert other.post("/api/auth/login/code", json={"ticket": ticket, "code": "123456"}).status_code == 401
    clock.now += 30
    code = totp.code_at(secret, totp.step_of(clock.now))
    assert other.post("/api/auth/login/code", json={"ticket": ticket, "code": code}).status_code == 200
    assert other.get("/api/flows").status_code == 200
    # the same code a second time: refused
    third = fresh(client)
    again = login(third).json()["ticket"]
    assert third.post("/api/auth/login/code", json={"ticket": again, "code": code}).status_code == 401
    # a recovery code, once
    assert third.post("/api/auth/login/code", json={"ticket": again, "code": codes[0].upper()}).status_code == 200
    fourth = fresh(client)
    t4 = login(fourth).json()["ticket"]
    assert fourth.post("/api/auth/login/code", json={"ticket": t4, "code": codes[0]}).status_code == 401
    assert client.get("/api/account").json()["recovery_left"] == 9


def test_the_second_step_expires(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    secret, _ = enable_totp(client, clock)
    other = fresh(client)
    ticket = login(other).json()["ticket"]
    clock.now += 301
    code = totp.code_at(secret, totp.step_of(clock.now))
    assert other.post("/api/auth/login/code", json={"ticket": ticket, "code": code}).status_code == 401


def test_turning_two_factor_off_asks_the_password(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    enable_totp(client, clock)
    assert client.post("/api/account/totp/start").status_code == 409  # on already
    assert client.post("/api/account/recovery-codes", json={"password": PASSWORD}).status_code == 200
    assert client.post("/api/account/totp/off", json={"password": "not the password"}).status_code == 403
    assert client.post("/api/account/totp/off", json={"password": PASSWORD}).status_code == 200
    assert login(fresh(client)).json()["done"] is True


def test_reset_two_factor_of_another_account(client: TestClient, clock: Clock) -> None:
    setup_first(client)
    enable_totp(client, clock)
    client.post("/api/users", json={"name": "sam", "password": "first password"})
    sam = fresh(client)
    login(sam, "sam", "first password")
    sam.put("/api/account/password", json={"current": "first password", "new": "sam's own password"})
    assert sam.post("/api/users/x99/reset-2fa").status_code == 200
    assert login(fresh(client)).json()["done"] is True


# ------------------------------------------------------------- passkeys


def add_passkey(c: TestClient, key: SoftKey, name: str = "Laptop") -> dict[str, Any]:
    options = c.post("/api/account/passkeys/options").json()
    assert options["rp"]["id"] == "testserver"
    assert options["authenticatorSelection"]["residentKey"] == "required"
    r = c.post("/api/account/passkeys", json={"name": name, "credential": key.create(options, ORIGIN)})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_passkey_signs_in_alone(client: TestClient) -> None:
    setup_first(client)
    key = SoftKey()
    added = add_passkey(client, key)
    assert added["rp_id"] == "testserver" and added["name"] == "Laptop"
    other = fresh(client)
    start = other.post("/api/auth/passkey/options", json={"remember": True}).json()
    assert start["options"]["allowCredentials"] == []  # any account's passkey
    r = other.post("/api/auth/passkey/login", json={"ticket": start["ticket"], "credential": key.get(start["options"], ORIGIN)})
    assert r.status_code == 200 and r.json()["user"] == "x99"
    assert other.get("/api/flows").status_code == 200
    listed = client.get("/api/account").json()["passkeys"]
    assert listed[0]["last_used"] is not None and "public_key" not in listed[0]


def test_a_passkey_is_a_second_step(client: TestClient) -> None:
    setup_first(client)
    key = SoftKey()
    add_passkey(client, key)
    other = fresh(client)
    r = login(other).json()
    assert r["methods"] == ["passkey"]
    start = other.post("/api/auth/passkey/options", json={"ticket": r["ticket"]}).json()
    assert len(start["options"]["allowCredentials"]) == 1
    assert other.post("/api/auth/passkey/login", json={"ticket": start["ticket"], "credential": key.get(start["options"], ORIGIN)}).status_code == 200


def test_passkeys_refused(client: TestClient) -> None:
    setup_first(client)
    key = SoftKey()
    add_passkey(client, key)
    other = fresh(client)

    def attempt(credential_of) -> int:  # noqa: ANN001
        start = other.post("/api/auth/passkey/options", json={}).json()
        return other.post("/api/auth/passkey/login", json={"ticket": start["ticket"], "credential": credential_of(start["options"])}).status_code

    assert attempt(lambda o: SoftKey().get(o, ORIGIN)) == 401  # a key nobody registered
    assert attempt(lambda o: key.get(o, "http://evil.example")) == 401  # signed for another page
    assert attempt(lambda o: key.get(o, ORIGIN, rp_id="evil.example")) == 401  # for another site
    assert attempt(lambda o: key.get(o, ORIGIN, verified=False)) == 401  # no fingerprint, no PIN
    good = other.post("/api/auth/passkey/options", json={}).json()
    response = key.get(good["options"], ORIGIN)
    assert other.post("/api/auth/passkey/login", json={"ticket": good["ticket"], "credential": response}).status_code == 200
    assert other.post("/api/auth/passkey/login", json={"ticket": good["ticket"], "credential": response}).status_code == 401  # replayed


def test_passkeys_listed_and_removed(client: TestClient) -> None:
    setup_first(client)
    key = SoftKey()
    added = add_passkey(client, key)
    options = client.post("/api/account/passkeys/options").json()
    assert len(options["excludeCredentials"]) == 1  # the browser will not make a second one on that key
    assert client.post("/api/account/passkeys", json={"name": "again", "credential": key.create(options, ORIGIN)}).status_code == 409
    assert client.delete(f"/api/account/passkeys/{added['id']}").status_code == 200
    assert client.get("/api/account").json()["passkeys"] == []
    other = fresh(client)
    start = other.post("/api/auth/passkey/options", json={}).json()
    assert other.post("/api/auth/passkey/login", json={"ticket": start["ticket"], "credential": key.get(start["options"], ORIGIN)}).status_code == 401


def test_a_passkey_needs_user_verification_when_made(client: TestClient) -> None:
    setup_first(client)
    options = client.post("/api/account/passkeys/options").json()
    r = client.post("/api/account/passkeys", json={"name": "x", "credential": SoftKey().create(options, ORIGIN, verified=False)})
    assert r.status_code == 400


# ------------------------------------------------------------- command line


def run_cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "wirefly.cli", *args], input=stdin, capture_output=True, text=True, env={**os.environ})


def test_command_line(client: TestClient, tmp_path: Path, clock: Clock) -> None:
    setup_first(client)
    enable_totp(client, clock)
    assert run_cli("user", "add", "Sam", str(tmp_path), stdin="sam's password here\n").returncode == 0
    listed = run_cli("user", "list", str(tmp_path)).stdout
    assert "sam  admin  (password only)" in listed and "x99  admin  (totp, recovery)" in listed
    assert run_cli("user", "password", "x99", str(tmp_path), stdin="a brand new password\n").returncode == 0
    assert client.get("/api/flows").status_code == 401  # signed out everywhere
    assert run_cli("user", "reset-2fa", "x99", str(tmp_path)).returncode == 0
    assert login(client, password="a brand new password").json()["done"] is True
    bad = run_cli("user", "add", "x", str(tmp_path), stdin="short\n")
    assert bad.returncode == 1 and "10 characters" in bad.stderr
    assert run_cli("user", "remove", "sam", str(tmp_path)).returncode == 0
    data = yaml.safe_load((tmp_path / "auth.yaml").read_text())
    assert list(data["users"]) == ["x99"]


def test_wirefly_run_prints_the_setup_link(tmp_path: Path) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "wirefly.cli", "run", str(tmp_path), "--port", "18917", "--host", "127.0.0.1"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        lines = [proc.stdout.readline() for _ in range(3)]  # type: ignore[union-attr]
    finally:
        proc.terminate()
        proc.wait(10)
    assert any("No account yet: create the first one at http://localhost:18917/#/setup?code=" in line for line in lines), lines
    assert SESSION_COOKIE == "wirefly_session"


def test_sign_in_routes_answer_beside_the_ui(tmp_path: Path) -> None:
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<html>Wirefly</html>")
    project = tmp_path / "project"
    project.mkdir()
    with TestClient(create_app(project, ui, auth=AuthConfig())) as c:
        assert c.get("/api/auth/status").json()["setup"] is True  # not swallowed by the UI's mount at "/"
        assert c.get("/api/health").status_code == 200
        assert c.get("/").status_code == 200  # the page itself is public
        assert c.get("/api/flows").status_code == 401


def test_a_deleted_account_file_gives_a_new_setup_code(client: TestClient, tmp_path: Path) -> None:
    setup_first(client)
    (tmp_path / "auth.yaml").unlink()
    status = client.get("/api/auth/status").json()
    assert status["setup"] is True and status["signed_in"] is False
    assert client.app.state.auth.setup_code  # printed in the log, usable at once
    setup_first(client, "again")
