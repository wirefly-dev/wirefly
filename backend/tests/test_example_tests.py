"""The project examples/tests checks the nodes end to end: every Assert of its flows must pass.

Each check is a small flow: an inject marked Test input, the node(s) under test, a Function comparing
the result with what is expected (status "as expected" when it matches), an Assert giving the verdict
and a Light on the "Tests" dashboard page; the tab Summary counts them. Here they run as the editor's
Tests tab runs them. Open the project to see them: `uv run python scripts/node_tests/run.py`, then
Tests › Run all (with an MQTT broker on localhost:1883 for the tab MQTT, which run.py starts).

The project is generated: edit backend/scripts/node_tests/cases.py, then run
`uv run python scripts/node_tests/build.py`.

Here the project is served for real (HTTP request and WebSocket nodes call endpoints of the same
server), files go to a temporary folder, and a tiny in-memory MQTT broker stands in for Mosquitto.
"""

from __future__ import annotations

import asyncio
import shutil
import socket
import sys
from pathlib import Path

import pytest
import uvicorn

from wirefly.flowtests import tests_of as flow_tests_of  # not named test*: pytest would collect it
from wirefly.registry import default_registry
from wirefly.server import create_app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "node_tests"))
from mqtt_broker import MiniBroker, _matches  # noqa: E402 - next to the generator of the project

PROJECT = Path(__file__).resolve().parents[2] / "examples" / "tests"
TIMEOUT = 20.0  # seconds; the slowest checks wait about 2 s


def _can_ping() -> bool:
    """Ping uses unprivileged ICMP sockets: some machines (containers, CI) do not allow them."""
    try:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP).close()
    except OSError:
        return False
    return True


def test_mini_broker_topic_matching() -> None:
    assert _matches("a/+/c", "a/b/c") and not _matches("a/+/c", "a/b/d")
    assert _matches("a/#", "a/b/c") and _matches("a/b", "a/b")
    assert not _matches("a/b", "a/b/c") and not _matches("a/b/c", "a/b")


# ------------------------------------------------------------------ the test


async def test_every_check_of_the_test_project_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = tmp_path / "tests"
    shutil.copytree(PROJECT, project)  # the app saves the project: keep the repository's copy as it is
    broker = MiniBroker()
    await broker.start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(64)  # requests sent before uvicorn accepts wait in the backlog
    monkeypatch.setenv("WIREFLY_PORT", str(sock.getsockname()[1]))
    monkeypatch.setenv("WIREFLY_TEST_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("MQTT_TEST_BROKER", f"127.0.0.1:{broker.port}")

    app = create_app(project, registry=default_registry())
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            assert not serving.done(), serving.exception()
            await asyncio.sleep(0.05)
        rt = app.state.runtime
        report = await flow_tests_of(rt).run(max_wait=TIMEOUT)
        rows = report["results"]
        skipped = [] if _can_ping() else [r for r in rows if r["tab"] == "ping"]
        rows = [r for r in rows if r not in skipped]
        assert len(rows) >= 150, len(rows)
        failed = [r for r in rows if r["state"] != "pass"]
        checks = {n.id: rt.statuses.get(n.id) for n in rt.nodes.values() if n.id.endswith("-check")}
        assert not failed, "checks that failed:\n" + "\n".join(
            f"  {r['tab']} · {r['name']}: {r['state']} {r['text']} — {checks.get(r['node'].removesuffix('-assert') + '-check')}"
            for r in failed
        )
        if not skipped:  # the Summary tab counted every check through the link channel
            await asyncio.sleep(0.3)
            assert (rt.statuses.get("summary-count") or {}).get("color") == "green", rt.statuses.get("summary-count")
        # a second run, with fresh nodes, passes again (counters, filters "on change", contexts start over)
        again = await flow_tests_of(rt).run(max_wait=TIMEOUT, fresh=True)
        failed = [r for r in again["results"] if r["state"] != "pass" and not (skipped and r["tab"] == "ping")]
        assert not failed, "after a fresh start:\n" + "\n".join(f"  {r['tab']} · {r['name']}: {r['text']}" for r in failed)
    finally:
        server.should_exit = True
        await serving
        await broker.stop()
