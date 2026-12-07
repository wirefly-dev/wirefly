"""Regressions from the code review: one broken node, value or request must not take Wirefly down."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import field_validator
from starlette.websockets import WebSocketDisconnect

from wirefly import project as project_module
from wirefly import runtime as runtime_module
from wirefly.events import MAX_INT, sanitize
from wirefly.node import Node, Server
from wirefly.project import Project, write_file
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app, event_json, same_origin
from wirefly.studio import service as studio_service
from wirefly.studio.service import Studio, call_worker

# ------------------------------------------------------------------ helper nodes


class BadInit(Node):
    """Fails in its constructor."""

    type = "t-bad-init"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise KeyError("boom in __init__")


class BadValidator(Node):
    """A validator with a bug (not a ValueError)."""

    type = "t-bad-validator"

    class Config(Node.Config):
        x: int = 0

        @field_validator("x")
        @classmethod
        def _check(cls, value: int) -> int:
            raise TypeError("validator bug")


ORDER: list[str] = []


class OrderServer(Server):
    """Records when it stops."""

    type = "t-order-server"
    provides = "order"

    async def on_stop(self) -> None:
        ORDER.append(f"server:{self.id}")


class OrderUser(Node):
    """Uses the server's connection until it stops."""

    type = "t-order-user"
    uses = {"conn": "order"}  # noqa: RUF012

    async def on_stop(self) -> None:
        await asyncio.sleep(0.02)  # still talking to the server while stopping
        ORDER.append(f"user:{self.id}")


def registry() -> Any:
    reg = default_registry()
    reg.register_all([BadInit, BadValidator, OrderServer, OrderUser])
    return reg


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, uses: dict[str, str] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [], uses=uses or {})


# ------------------------------------------------------------------ deploy


async def test_a_node_failing_in_its_constructor_does_not_abort_the_deploy() -> None:
    rt = Runtime(registry())
    res = await rt.deploy(flow(nd("bad", "t-bad-init"), nd("inj", "inject", [["dbg"]]), nd("dbg", "debug")))
    assert sorted(rt.nodes) == ["dbg", "inj"]  # the others run
    assert "boom in __init__" in res.errors["bad"]
    assert rt.statuses["bad"]["color"] == "red" and "failed to start" in rt.statuses["bad"]["text"]
    assert res.started == 2
    await rt.stop()


async def test_a_validator_raising_an_unexpected_error_is_an_invalid_config() -> None:
    rt = Runtime(registry())
    res = await rt.deploy(flow(nd("bad", "t-bad-validator", x=3), nd("dbg", "debug")))
    assert "validator bug" in res.errors["bad"]
    assert rt.statuses["bad"]["text"].startswith("invalid config")
    assert "dbg" in rt.nodes
    # and comparing it on the next deploy does not crash either
    res = await rt.deploy(flow(nd("bad", "t-bad-validator", x=4), nd("dbg", "debug")))
    assert "bad" in res.errors
    await rt.stop()


async def test_status_nodes_are_not_left_muted_when_a_start_blows_up(monkeypatch: pytest.MonkeyPatch) -> None:
    rt = Runtime(registry())

    async def explode(d: NodeDef) -> str | None:
        raise MemoryError("out of memory")  # not a node failure: escapes the deploy

    monkeypatch.setattr(rt, "_start_node", explode)
    with pytest.raises(MemoryError):
        await rt.deploy(flow(nd("st", "status")))
    assert rt._held_status_nodes == set()


async def test_servers_stop_after_the_nodes_using_them() -> None:
    ORDER.clear()
    rt = Runtime(registry())
    await rt.deploy(flow(nd("srv", "t-order-server"), nd("u1", "t-order-user", uses={"conn": "srv"}), nd("u2", "t-order-user", uses={"conn": "srv"})))
    await rt.stop()
    assert ORDER[-1] == "server:srv" and sorted(ORDER[:2]) == ["user:u1", "user:u2"]
    # the same on a redeploy that restarts the server
    ORDER.clear()
    rt = Runtime(registry())
    await rt.deploy(flow(nd("srv", "t-order-server", name="a"), nd("u1", "t-order-user", uses={"conn": "srv"})))
    await rt.deploy(flow(nd("srv", "t-order-server", name="b"), nd("u1", "t-order-user", uses={"conn": "srv"})))
    assert ORDER == ["user:u1", "server:srv"]
    await rt.stop()


async def test_a_routed_message_is_sanitized_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    real = runtime_module.sanitize

    def counting(value: Any, depth: int = 0) -> Any:
        nonlocal calls
        if depth == 0:
            calls += 1
        return real(value, depth)

    monkeypatch.setattr(runtime_module, "sanitize", counting)
    rt = Runtime(registry())
    await rt.deploy(flow(nd("fn", "function", [["a", "b"]], code="def on_message(msg, send):\n    return msg\n"), nd("a", "debug"), nd("b", "debug")))
    calls = 0
    await rt.route(rt.nodes["fn"], {"payload": {"k": [1, 2, 3]}}, 0)
    assert calls == 1  # the log entry and both wire events share it
    await rt.stop()


# ------------------------------------------------------------------ JSON-safe events


def test_sanitize_integers() -> None:
    assert sanitize(MAX_INT) == MAX_INT and sanitize(-MAX_INT) == -MAX_INT
    assert sanitize(1_700_000_000_000) == 1_700_000_000_000  # timestamps stay numbers
    assert sanitize(MAX_INT + 1) == str(MAX_INT + 1)  # exact, as text
    huge = sanitize(10**5000)
    assert isinstance(huge, str) and "5001 digits" in huge  # Python refuses to print it
    json.dumps(sanitize({"n": 10**5000, "m": -(10**6000)}))
    assert sanitize(True) is True


def test_sanitize_survives_hostile_objects() -> None:
    class NoRepr:
        def __repr__(self) -> str:
            raise RuntimeError("no repr")

    class LongRepr:
        def __repr__(self) -> str:
            return "x" * 100_000

    assert sanitize(NoRepr()) == "<NoRepr>"
    assert len(sanitize(LongRepr())) < 5000
    out = sanitize({NoRepr(): 1, "k" * 1000: 2, 3: 4, (1, 2): 5})
    assert all(isinstance(k, str) and len(k) <= 201 for k in out)
    json.dumps(out)


async def test_snapshot_stays_serialisable_whatever_nodes_report() -> None:
    rt = Runtime(registry())
    await rt.deploy(flow(nd("d", "debug")))
    node = rt.nodes["d"]
    rt.debug(node, {"payload": 10**5000})
    node.status("green", b"raw bytes")  # type: ignore[arg-type]
    json.dumps(rt.snapshot(), allow_nan=False)
    assert rt.statuses["d"] == {"color": "green", "text": "raw bytes"}
    node.status("purple", {"a": 1})  # type: ignore[arg-type]
    assert rt.statuses["d"] == {"color": "grey", "text": "{'a': 1}"}
    node.status("red", "x" * 5000)
    assert len(rt.statuses["d"]["text"]) == 300 and rt.statuses["d"]["text"].endswith("…")
    node.status("red", 10**5000)  # type: ignore[arg-type]
    assert rt.statuses["d"]["text"] == "<int>"
    json.dumps(rt.snapshot(), allow_nan=False)
    await rt.stop()


async def test_toast_text_is_always_text() -> None:
    rt = Runtime(registry())
    queue = rt.bus.subscribe()
    rt.toast(b"bytes", level=3)  # type: ignore[arg-type]
    event = queue.get_nowait()
    assert event["text"] == "bytes" and event["level"] == "3"
    json.dumps(event)


def test_event_json_never_fails() -> None:
    assert json.loads(event_json({"t": "x", "v": 1})) == {"t": "x", "v": 1}
    text = event_json({"t": "x", "obj": object(), "nan": float("nan"), "set": {1}, "keep": list(range(500))})
    data = json.loads(text)
    assert data["t"] == "x" and isinstance(data["obj"], str)
    loop: dict[str, Any] = {}
    loop["self"] = loop
    json.loads(event_json({"t": "x", "loop": loop}))


# ------------------------------------------------------------------ same origin


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({}, True),  # curl, scripts
        ({"host": "localhost:1890"}, True),
        ({"origin": "http://localhost:1890", "host": "localhost:1890"}, True),
        ({"origin": "http://pi.local:1890", "host": "pi.local:1890"}, True),
        ({"origin": "http://localhost:5173", "host": "localhost:1890"}, True),  # UI dev server
        ({"origin": "http://127.0.0.1:1234", "host": "localhost:1890"}, True),
        ({"origin": "http://[::1]:5173", "host": "[::1]:1890"}, True),
        ({"origin": "https://evil.example", "host": "localhost:1890"}, False),
        ({"origin": "http://localhost.evil.example", "host": "localhost:1890"}, False),
        ({"origin": "http://evil.example:1890", "host": "pi.local:1890"}, False),
        ({"origin": "null", "host": "localhost:1890"}, False),  # sandboxed page, file://
        ({"origin": "http://localhost:1890", "host": "pi.local:1890"}, False),  # a local page → a remote Wirefly
    ],
)
def test_same_origin(headers: dict[str, str], allowed: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WIREFLY_ALLOWED_ORIGINS", raising=False)
    assert same_origin(headers) is allowed


def test_allowed_origins_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WIREFLY_ALLOWED_ORIGINS", "https://home.example.org, https://other.example/")
    assert same_origin({"origin": "https://home.example.org", "host": "wirefly:1890"})
    assert same_origin({"origin": "https://other.example", "host": "wirefly:1890"})
    assert not same_origin({"origin": "https://evil.example", "host": "wirefly:1890"})


def test_cross_site_requests_to_the_api_are_refused(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        evil = {"origin": "https://evil.example"}
        assert client.post("/api/nodes/x/inject", headers=evil).status_code == 403
        assert client.get("/api/flows", headers=evil).status_code == 403
        assert client.put("/api/flows", json={"tabs": []}, headers=evil).status_code == 403
        # no Origin (scripts) and the page itself still work
        assert client.post("/api/nodes/x/inject").status_code == 404
        assert client.get("/api/flows", headers={"origin": "http://testserver"}).status_code == 200


def test_cross_site_websocket_is_refused(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("/api/ws", headers={"origin": "https://evil.example"}):
            pass
        assert exc.value.code == 4403
        with client.websocket_connect("/api/ws", headers={"origin": "http://testserver"}) as ws:
            assert ws.receive_json()["t"] == "snapshot"
        with client.websocket_connect("/api/ws") as ws:
            assert ws.receive_json()["t"] == "snapshot"


def test_user_http_endpoints_stay_open_to_other_sites(tmp_path: Path) -> None:
    tab = {
        "id": "f1",
        "label": "F",
        "nodes": [
            {"id": "in", "type": "http-in", "config": {"path": "/hook", "method": "POST"}},
            {"id": "out", "type": "http-response", "config": {}},
        ],
        "edges": [{"source": "in", "output": 0, "target": "out"}],
    }
    with TestClient(create_app(tmp_path)) as client:
        assert client.put("/api/flows", json={"tabs": [tab]}).status_code == 200
        r = client.post("/hook", json={"a": 1}, headers={"origin": "https://other.example"})
        assert r.status_code == 200  # a webhook is the user's own API


def test_the_websocket_survives_an_unserialisable_snapshot(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    with TestClient(app) as client:
        rt = app.state.runtime
        rt.statuses["ghost"] = {"color": "green", "text": object()}  # put there behind set_status' back
        rt.widget_series["w"] = {"": [{"t": 1.0, "v": float("nan")}]}
        with client.websocket_connect("/api/ws") as ws:
            snap = ws.receive_json()
            assert snap["t"] == "snapshot" and isinstance(snap["statuses"]["ghost"]["text"], str)


# ------------------------------------------------------------------ project files


def test_write_file_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "flow.yaml"
    write_file(target, "old")
    assert target.read_text() == "old" and [p.name for p in tmp_path.iterdir()] == ["flow.yaml"]

    def crash(src: Any, dst: Any) -> None:
        raise OSError("power cut")

    monkeypatch.setattr(project_module.os, "replace", crash)
    with pytest.raises(OSError, match="power cut"):
        write_file(target, "new content, half written")
    assert target.read_text() == "old"  # never a truncated file


def test_write_file_mode(tmp_path: Path) -> None:
    target = tmp_path / "secrets.yaml"
    write_file(target, "x", 0o600)
    assert target.stat().st_mode & 0o777 == 0o600


def test_saving_cleans_temp_files_left_by_an_interrupted_save(tmp_path: Path) -> None:
    proj = Project(tmp_path, default_registry())
    flows = [FlowDef("f1", "F", [NodeDef("fn", "function", "f1", {"code": "def on_message(msg, send):\n    return msg\n"})])]
    proj.save_flows(flows, [])
    (tmp_path / "flows" / ".f1.yaml.tmp").write_text("half")
    (tmp_path / "flows" / "f1" / ".fn.py.tmp").write_text("half")
    proj.save_flows(flows, [])
    left = sorted(p.name for p in (tmp_path / "flows").rglob("*") if p.is_file())
    assert left == ["f1.yaml", "fn.py"]
    assert proj.load_flows()[0].nodes[0].config["code"].startswith("def on_message")


def test_a_code_reference_cannot_read_outside_the_project(tmp_path: Path) -> None:
    secret = tmp_path / "outside.txt"
    secret.write_text("TOP SECRET")
    root = tmp_path / "proj"
    (root / "flows").mkdir(parents=True)
    (root / "flows" / "f1.yaml").write_text(
        "id: f1\nlabel: F\nnodes:\n"
        "- {id: a, type: function, config: {code: {$file: ../../outside.txt}}}\n"
        "- {id: b, type: function, config: {code: {$file: /etc/hostname}}}\n"
        "- {id: c, type: function, config: {code: {$file: f1}}}\n"  # a directory
    )
    nodes = Project(root, default_registry()).load_flows()[0].nodes
    assert [n.config["code"] for n in nodes] == ["", "", ""]


# ------------------------------------------------------------------ Node Studio worker

LOOP = "from wirefly.node import Node\n\n\nclass Loop(Node):\n    \"\"\"Loops.\"\"\"\n\n    type = 'loop'\n\n    async def on_start(self):\n        while True:\n            pass\n"


async def test_a_cancelled_studio_run_does_not_leave_a_worker_behind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    procs: list[asyncio.subprocess.Process] = []
    real = asyncio.create_subprocess_exec

    async def spy(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        proc = await real(*args, **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(studio_service.asyncio, "create_subprocess_exec", spy)
    task = asyncio.create_task(call_worker({"action": "run", "code": LOOP, "filename": "loop.py", "steps": []}, timeout=30, cwd=tmp_path))
    for _ in range(200):
        if procs:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.3)  # the worker is spinning
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert procs[0].returncode is not None  # killed and reaped


async def test_studio_run_times_out_cleanly(tmp_path: Path) -> None:
    report = await call_worker({"action": "run", "code": LOOP, "filename": "loop.py", "steps": []}, timeout=1, cwd=tmp_path)
    assert report["ok"] is False and report["timeout"] is True


async def test_studio_report_is_strict_json_even_with_nan_points(tmp_path: Path) -> None:
    code = (
        "from wirefly.node import Node\n\n\nclass Odd(Node):\n    \"\"\"Odd values.\"\"\"\n\n    type = 'odd'\n\n"
        "    async def on_message(self, msg, send):\n"
        "        self.ui.append(float('nan'))\n"
        "        self.status('green', b'bytes')\n"
        "        self._rt.toast(object())\n"
        "        await send({'payload': 10 ** 5000})\n"
    )
    studio = Studio(tmp_path, default_registry(), Runtime(default_registry()).bus)
    report = await studio.run("odd", code, None, {}, [{"input": {"payload": 1}}])
    json.dumps(report, allow_nan=False)  # what the HTTP response needs
    kinds = [e["kind"] for e in report["events"]]
    assert {"point", "status", "toast", "output"} <= set(kinds)
    assert not any(e["kind"] == "error" for e in report["events"])


def test_environment_is_clean() -> None:
    assert "WIREFLY_ALLOWED_ORIGINS" not in os.environ


# ------------------------------------------------------------------ two editors


def test_get_flows_tells_which_deploy_they_come_from(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        rev = client.get("/api/flows").json()["rev"]
        res = client.put("/api/flows", json={"tabs": []}).json()
        assert res["rev"] == rev + 1 and client.get("/api/flows").json()["rev"] == rev + 1


def test_a_deploy_based_on_old_flows_is_refused(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        base = client.get("/api/flows").json()["rev"]
        tab = {"id": "f1", "label": "F", "nodes": [], "edges": []}
        assert client.put(f"/api/flows?base={base}", json={"tabs": [tab]}).status_code == 200  # editor A
        r = client.put(f"/api/flows?base={base}", json={"tabs": []})  # editor B, still on the old flows
        assert r.status_code == 409 and "another editor" in r.json()["detail"]
        assert [t["id"] for t in client.get("/api/flows").json()["tabs"]] == ["f1"]  # A's work kept
        assert client.put("/api/flows", json={"tabs": [tab]}).status_code == 200  # no base: scripts still work


def test_the_import_runs_off_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from wirefly import server

    seen: list[str] = []
    real = server.convert_node_red

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "convert_node_red", spy)
    with TestClient(create_app(tmp_path)) as client:
        r = client.post("/api/import/node-red", json={"flows": [{"id": "t", "type": "tab", "label": "T"}, {"id": "i", "type": "inject", "z": "t", "wires": [[]]}]})
        assert r.status_code == 200
    assert seen and seen[0].startswith("asyncio_")  # asyncio's default executor, not the loop's thread


# ------------------------------------------------------------------ config validation


def test_validate_endpoint(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        res = client.post("/api/node-types/http-in/validate", json={"config": {"url": "/api/x"}})
        assert res.status_code == 200
        [error] = res.json()["errors"]
        assert error["field"] == "url" and "reserved" in error["message"]
        assert client.post("/api/node-types/no-such-node/validate", json={"config": {}}).status_code == 404
        # placeholders are not checked here: deploy checks them once expanded
        assert client.post("/api/node-types/http-in/validate", json={"config": {"url": "${X}"}}).json() == {"errors": []}
        assert client.post("/api/node-types/http-in/validate", json={"config": {"method": "${M}"}}).json() == {"errors": []}


def test_validate_endpoint_waits_for_a_model_level_placeholder(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as client:
        url = "/api/node-types/websocket/validate"
        assert client.post(url, json={"config": {"mode": "client", "url": "${WS_URL}"}}).json() == {"errors": []}
        [error] = client.post(url, json={"config": {"mode": "client", "url": "http://x"}}).json()["errors"]
        assert error == {"field": "", "message": "client URL must start with ws:// or wss://"}
