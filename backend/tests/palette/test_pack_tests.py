"""A pack's test flows (palette/tests.py) over the API: listed tab by tab, imported one at a time."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app

from .test_git import INSTALL, PREVIEW, author, git, manifest, node, publish

TESTS = "/api/palette/packs/demo-pack/tests"


def flow(tab: str, label: str, nodes: list[dict]) -> str:
    return yaml.safe_dump({"id": tab, "label": label, "nodes": nodes}, sort_keys=False)


def comment(id: str, text: str, y: int = -90) -> dict:
    return {"id": id, "type": "comment", "x": 0, "y": y, "config": {"name": "About", "text": text}, "wires": []}


# the pack's test project: tab "a" holds a node that tab "b" names in its settings (a Catch's scope), "c" stands alone
TEST_PROJECT = {
    "examples/tests/wirefly.yaml": yaml.safe_dump({"name": "demo-tests", "flows": ["a", "b", "c"]}),
    "examples/tests/dashboard.yaml": yaml.safe_dump(
        {
            "pages": ["Tests"],
            "layouts": {"Tests": [{"id": "b-light", "x": 0, "y": 0, "w": 3, "h": 1}, {"id": "c-light", "x": 3, "y": 0, "w": 3, "h": 1}]},
        }
    ),
    "examples/tests/flows/a.yaml": flow("a", "Shared", [comment("a-about", "What the others use."), {"id": "a-fn", "type": "function", "x": 0, "y": 0, "config": {"code": {"$file": "a/a-fn.py"}}, "wires": []}]),
    "examples/tests/flows/a/a-fn.py": "def on_message(msg, send):\n    return msg\n",
    "examples/tests/flows/b.yaml": flow(
        "b",
        "Checks of B",
        [
            comment("b-late", "Not this one: it is lower.", y=200),
            comment("b-about", "B checks   things\n  on two lines."),
            {"id": "b-catch", "type": "catch", "x": 0, "y": 0, "config": {"scope": "selected nodes", "nodes": ["a-fn"]}, "wires": [["b-light"]]},
            {"id": "b-light", "type": "ui-light", "x": 200, "y": 0, "config": {"group": "Tests", "label": "B"}, "wires": []},
        ],
    ),
    "examples/tests/flows/c.yaml": flow("c", "C", [{"id": "c-light", "type": "ui-light", "x": 0, "y": 0, "config": {"group": "Tests", "label": "C"}, "wires": []}]),
}


def install(client: TestClient, tmp_path: Path, files: dict[str, str], tests: bool = True) -> None:
    upstream = tmp_path / "remote" / "demo-pack.git"
    upstream.parent.mkdir()
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(upstream))
    work = author(tmp_path, upstream)
    extra = '[tests]\nflows = "examples/tests"\n' if tests else ""
    publish(work, {**files, "demo_node.py": node("demo-node"), "wirefly-pack.toml": manifest(files=["demo_node.py"], extra=extra)})
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert p["ok"], p
    r = client.post(INSTALL, json={"token": p["token"]})
    assert r.status_code == 200, r.text


def project(root: Path, tabs: dict[str, list[dict]] | None = None, dashboard: dict | None = None) -> Path:
    """A project with tabs of its own (id -> nodes) and a dashboard."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "flows").mkdir(exist_ok=True)
    for tab, nodes in (tabs or {}).items():
        (root / "flows" / f"{tab}.yaml").write_text(flow(tab, f"My {tab}", nodes))
    (root / "wirefly.yaml").write_text(yaml.safe_dump({"name": "mine", "flows": list(tabs or {})}))
    if dashboard is not None:
        (root / "dashboard.yaml").write_text(yaml.safe_dump(dashboard))
    return root


@pytest.fixture
def make(tmp_path: Path):
    """A server on a project (made by `project`), with the demo pack and its test flows installed."""
    clients = []

    def start(
        tabs: dict[str, list[dict]] | None = None, dashboard: dict | None = None, files: dict[str, str] | None = None, tests: bool = True
    ) -> TestClient:
        root = project(tmp_path / "project", tabs, dashboard)
        client = TestClient(create_app(root, registry=default_registry()))
        client.__enter__()
        clients.append(client)
        install(client, tmp_path, TEST_PROJECT if files is None else files, tests)
        return client

    yield start
    for c in clients:
        c.__exit__(None, None, None)


def tabs_of(client: TestClient) -> dict[str, dict]:
    return {t["id"]: t for t in client.get(TESTS).json()["tabs"]}


def test_lists_the_test_tabs(make) -> None:
    client = make()
    tabs = client.get(TESTS).json()["tabs"]
    assert [t["id"] for t in tabs] == ["a", "b", "c"]
    b = tabs[1]
    assert b == {
        "id": "b",
        "label": "Checks of B",
        "description": "B checks things on two lines.",  # the first comment from the top, on one line
        "nodes": 4,
        "checks": 1,  # its lights
        "uses": [{"id": "a", "label": "Shared"}],
        "state": "new",
        "detail": "",
    }
    assert tabs[2]["description"] == "" and tabs[2]["uses"] == []


def test_import_a_tab_with_the_tabs_it_uses(make, tmp_path: Path) -> None:
    client = make()
    r = client.post(f"{TESTS}/b")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tabs"] == ["a", "b"] and body["errors"] == {} and body["rev"] >= 1

    deployed = client.get("/api/flows").json()
    assert [t["id"] for t in deployed["tabs"]] == ["a", "b"]
    root = tmp_path / "project"
    assert (root / "flows" / "a" / "a-fn.py").read_text() == "def on_message(msg, send):\n    return msg\n"  # its code file
    dashboard = client.get("/api/dashboard").json()
    assert "Tests" in dashboard["pages"]
    assert dashboard["layouts"]["Tests"] == [{"id": "b-light", "x": 0, "y": 0, "w": 3, "h": 1}]  # not c's light
    states = {t: v["state"] for t, v in tabs_of(client).items()}
    assert states == {"a": "imported", "b": "imported", "c": "new"}
    packs = yaml.safe_load((root / "nodes" / "packs" / "packs.yaml").read_text())
    assert packs["demo-pack"]["tests"] == ["a", "b"]


def test_import_again_replaces_it(make) -> None:
    client = make()
    client.post(f"{TESTS}/c")
    client.post(f"{TESTS}/b")
    assert client.post(f"{TESTS}/c").json()["tabs"] == ["c"]
    assert [t["id"] for t in client.get("/api/flows").json()["tabs"]] == ["c", "a", "b"]  # in its place
    layout = client.get("/api/dashboard").json()["layouts"]["Tests"]
    assert sorted(i["id"] for i in layout) == ["b-light", "c-light"]  # once each


def test_a_used_tab_already_imported_is_left_as_it_is(make) -> None:
    client = make()
    client.post(f"{TESTS}/a")
    assert client.post(f"{TESTS}/b").json()["tabs"] == ["b"]


def test_a_tab_of_the_project_with_that_id_is_never_replaced(make) -> None:
    mine = [{"id": "my-fn", "type": "function", "x": 0, "y": 0, "config": {}, "wires": []}]
    client = make(tabs={"a": mine})
    tabs = tabs_of(client)
    assert tabs["a"]["state"] == "taken" and tabs["a"]["detail"] == "the project has a tab 'a' of its own (My a)"
    r = client.post(f"{TESTS}/b")  # b uses a
    assert r.status_code == 409 and "has a tab 'a' of its own" in r.json()["detail"]
    assert [t["id"] for t in client.get("/api/flows").json()["tabs"]] == ["a"]
    assert client.post(f"{TESTS}/c").status_code == 200  # the others still can


def test_node_ids_used_elsewhere_in_the_project(make) -> None:
    clash = [{"id": "c-light", "type": "function", "x": 0, "y": 0, "config": {}, "wires": []}]
    client = make(tabs={"mine": clash})
    r = client.post(f"{TESTS}/c")
    assert r.status_code == 409 and r.json()["detail"] == "node ids of the test tab are used in the project already: c-light"


def test_widgets_go_below_what_the_page_holds(make) -> None:
    light = [{"id": "my-light", "type": "ui-light", "x": 0, "y": 0, "config": {"group": "Tests"}, "wires": []}]
    dashboard = {"pages": ["Home", "Tests"], "layouts": {"Tests": [{"id": "my-light", "x": 0, "y": 0, "w": 6, "h": 2}]}}
    client = make(tabs={"mine": light}, dashboard=dashboard)
    client.post(f"{TESTS}/c")
    data = client.get("/api/dashboard").json()
    assert data["pages"] == ["Home", "Tests"]
    assert data["layouts"]["Tests"] == [{"id": "my-light", "x": 0, "y": 0, "w": 6, "h": 2}, {"id": "c-light", "x": 3, "y": 2, "w": 3, "h": 1}]


def test_a_pack_without_test_flows(make) -> None:
    client = make(files={"examples/readme.md": "nothing to test\n"}, tests=False)
    assert client.get(TESTS).status_code == 404


def test_unknown_tab_and_pack(make) -> None:
    client = make()
    assert client.post(f"{TESTS}/nope").status_code == 404
    assert client.get("/api/palette/packs/no-such-pack/tests").status_code == 404
    assert client.get("/api/palette/packs/Bad%20Name/tests").status_code == 400
