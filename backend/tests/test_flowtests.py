"""Test runs: Injects marked Test input start them, Asserts give the verdicts (API, `wirefly test`)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.auth.roles import allowed, visible
from wirefly.flowtests import run_project
from wirefly.nodes.common import Inject
from wirefly.server import create_app

DOUBLE = "def on_message(msg, send):\n    msg['payload'] = msg['payload'] * 2\n    return msg\n"


def node(id: str, type: str, y: float = 0, **config) -> dict:
    return {"id": id, "type": type, "x": 0, "y": y, "config": config}


def project() -> dict:
    return {
        "tabs": [
            {
                "id": "math",
                "label": "Math",
                "nodes": [
                    node("in", "inject", payload="21", test=True),
                    node("plain", "inject", payload="1"),  # not a test input: never fired by a run
                    node("dbl", "function", code=DOUBLE),
                    node("ok", "assert", y=10, name="doubles", expected="42"),
                    node("bad", "assert", y=20, name="wrong on purpose", expected="43"),
                ],
                "edges": [
                    {"source": "in", "target": "dbl"},
                    {"source": "plain", "target": "dbl"},
                    {"source": "dbl", "target": "ok"},
                    {"source": "dbl", "target": "bad"},
                ],
            },
            {
                "id": "text",
                "label": "Text",
                "nodes": [
                    node("tin", "inject", payload="hello", test=True),
                    node("tok", "assert", name="contains ell", check="contains", expected="ell", timeout=1),
                    node("never", "assert", y=5, name="nothing comes", timeout=0.2),
                ],
                "edges": [{"source": "tin", "target": "tok"}],
            },
        ]
    }


def test_inject_test_input_is_off_by_default() -> None:
    assert Inject.Config().test is False
    assert Inject.describe()["config"]["properties"]["test"]["title"] == "Test input"


def test_run_every_tab_then_one(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        assert c.put("/api/flows", json=project()).status_code == 200
        before = c.get("/api/tests").json()
        assert before["summary"] == {"pass": 0, "fail": 0, "running": 0, "waiting": 4}
        assert before["inputs"] == 2 and before["running"] is False and before["last_run"] is None

        start = time.monotonic()
        report = c.post("/api/tests/run", json={}).json()
        assert time.monotonic() - start < 2  # the longest timeout here is 1 s, and every verdict came before
        rows = [(r["tab"], r["tab_label"], r["name"], r["state"], r["text"]) for r in report["results"]]
        assert rows == [
            ("math", "Math", "doubles", "pass", ""),
            ("math", "Math", "wrong on purpose", "fail", "got 42, expected equals 43"),
            ("text", "Text", "contains ell", "pass", ""),
            ("text", "Text", "nothing comes", "fail", "0 of 1 message in 0.2 s"),
        ]
        assert report["summary"] == {"pass": 2, "fail": 2, "running": 0, "waiting": 0}
        assert report["last_run"]["tab"] is None and report["last_run"]["seconds"] >= 0.2

        # one tab: only its Asserts start again, and only its inputs fire
        report = c.post("/api/tests/run", json={"tab": "math"}).json()
        assert [r["name"] for r in report["results"]] == ["doubles", "wrong on purpose"]
        assert c.get("/api/tests", params={"tab": "text"}).json()["summary"]["pass"] == 1
        assert c.post("/api/tests/run").status_code == 200  # no body: every tab


def test_unknown_tab_and_no_asserts(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path)) as c:
        report = c.post("/api/tests/run", json={}).json()
        assert report["results"] == [] and report["summary"]["pass"] == 0
        assert c.post("/api/tests/run", json={"tab": "nope"}).status_code == 404
        assert c.get("/api/tests", params={"tab": "nope"}).status_code == 404
        assert c.post("/api/tests/run", json={"tab": 3}).status_code == 422


def test_an_assert_with_no_timeout_is_waited_for_up_to_the_limit(tmp_path: Path) -> None:
    from wirefly import flowtests

    flows = {"tabs": [{"id": "t", "label": "T", "nodes": [node("a", "assert", timeout=0)], "edges": []}]}
    app = create_app(tmp_path)
    with TestClient(app) as c:
        assert c.put("/api/flows", json=flows).status_code == 200
        old = flowtests.MAX_WAIT
        flowtests.MAX_WAIT = 0.3
        try:
            report = c.post("/api/tests/run", json={}).json()
        finally:
            flowtests.MAX_WAIT = old
        assert report["summary"]["running"] == 1 and 0.3 <= report["last_run"]["seconds"] < 1


def test_only_admins_run_or_see_tests() -> None:
    for role in ("dashboard", "view"):
        assert not allowed(role, "GET", "/api/tests") and not allowed(role, "POST", "/api/tests/run")
    assert visible({"t": "test", "node": "a"}, {"a"}) is None and visible({"t": "tests", "running": True}, set()) is None


# ------------------------------------------------------------------ wirefly test


def saved_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    with TestClient(create_app(root)) as c:
        assert c.put("/api/flows", json=project()).status_code == 200
        c.put("/api/context/global", params={"key": "kept"}, json={"value": 1})
    return root


async def test_run_project_leaves_the_project_as_it_was(tmp_path: Path) -> None:
    root = saved_project(tmp_path)
    files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    report = await run_project(root, max_wait=5)
    assert report["summary"] == {"pass": 2, "fail": 2, "running": 0, "waiting": 0} and report["deploy_errors"] == {}
    report = await run_project(root, "text", max_wait=5)
    assert [r["name"] for r in report["results"]] == ["contains ell", "nothing comes"]
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == files


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "wirefly.cli", "test", *args], capture_output=True, text=True, timeout=60)


def test_cli_exit_codes_and_report(tmp_path: Path) -> None:
    root = saved_project(tmp_path)
    r = cli(str(root))
    assert r.returncode == 1, r.stderr
    assert "✓ doubles" in r.stdout and "✗ wrong on purpose — got 42, expected equals 43" in r.stdout
    assert "2 passed, 2 failed, 0 without a verdict (4 asserts" in r.stdout

    r = cli(str(root), "--tab", "math", "--json")
    data = json.loads(r.stdout)
    assert r.returncode == 1 and data["summary"]["pass"] == 1 and len(data["results"]) == 2

    r = cli(str(root), "--tab", "nope")
    assert r.returncode == 2 and "no flow tab 'nope'" in r.stderr
    assert cli(str(tmp_path / "empty")).returncode == 2


def test_cli_passes_when_every_assert_passes(tmp_path: Path) -> None:
    root = tmp_path / "green"
    flows = {"tabs": [{"id": "t", "label": "T", "nodes": [node("i", "inject", payload='"x"', test=True), node("a", "assert", expected="x")], "edges": [{"source": "i", "target": "a"}]}]}
    with TestClient(create_app(root)) as c:
        assert c.put("/api/flows", json=flows).status_code == 200
    r = cli(str(root))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 passed, 0 failed" in r.stdout
    r = subprocess.run([sys.executable, "-m", "wirefly.cli", "test", str(root)], capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert r.returncode == 0
