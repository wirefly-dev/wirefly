"""A pack's example flows are flow templates (New flow from a template), and any Wirefly flow file can be imported."""

from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app

from .test_git import manifest
from .test_pack_tests import flow, install

EXAMPLE = flow(
    "demo-example",
    "Demo example",
    [
        {
            "id": "about",
            "type": "comment",
            "x": 0,
            "y": -90,
            "config": {"name": "Try it", "text": "Press the inject."},
            "wires": [],
        },
        {
            "id": "go",
            "type": "inject",
            "x": 0,
            "y": 0,
            "config": {"payload": "1"},
            "wires": [["work"]],
        },
        {
            "id": "work",
            "type": "function",
            "x": 200,
            "y": 0,
            "config": {"code": {"$file": "demo/work.py"}},
            "wires": [["out"], ["out"]],
            "wires_off": [[], ["out"]],
        },
        {"id": "out", "type": "demo-node", "x": 400, "y": 0, "config": {}, "wires": []},
    ],
)
OTHER = flow(
    "other",
    "Needs another pack",
    [{"id": "x", "type": "not-installed", "x": 0, "y": 0, "config": {}, "wires": []}],
)
FILES = {
    "examples/demo.yaml": EXAMPLE,
    "examples/demo/work.py": "def on_message(msg, send):\n    return msg\n",
    "examples/other.yaml": OTHER,
}


def test_a_pack_example_is_a_flow_template(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "project"
    root.mkdir()
    with TestClient(create_app(root, registry=default_registry())) as c:
        from . import test_pack_tests

        monkeypatch.setattr(  # the demo pack lists its examples
            test_pack_tests,
            "manifest",
            lambda files, extra="": manifest(
                files=files,
                extra=extra
                + '\n[examples]\nflows = ["examples/demo.yaml", "examples/other.yaml"]\n',
            ),
        )
        install(c, tmp_path, FILES, tests=False)
        rows = {r["id"]: r for r in c.get("/api/flow-templates").json()["templates"]}
        row = rows["demo-pack.demo"]
        assert row == {
            "id": "demo-pack.demo",
            "title": "Demo example",
            "description": "Press the inject.",
            "icon": "package",
            "tags": ["demo-pack", "example"],
            "nodes": 4,
            "missing": [],
        }
        assert rows["demo-pack.other"]["missing"] == ["not-installed"]
        assert list(rows).index("demo-pack.other") > list(rows).index(
            "demo-pack.demo"
        )  # installable ones first

        tab = c.get("/api/flow-templates/demo-pack.demo").json()["tab"]
        assert {n["id"]: n["config"].get("code") for n in tab["nodes"]}[
            "work"
        ] == "def on_message(msg, send):\n    return msg\n"
        assert {
            (e["source"], e.get("output", 0), e["target"], e.get("disabled", False))
            for e in tab["edges"]
        } == {
            ("go", 0, "work", False),
            ("work", 0, "out", False),
            ("work", 1, "out", True),
        }
        assert c.get("/api/flow-templates/demo-pack.nope").status_code == 404
        assert (
            c.get("/api/flow-templates/flow-test").status_code == 200
        )  # the shipped templates are still there


def test_a_wirefly_flow_file_is_imported(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "flows").mkdir(parents=True)
    # a secret row of the project's own node "go" must not leak into an imported node of the same id
    (root / "secrets.yaml").write_text(yaml.safe_dump({"go": {"payload": "s3cret"}}))
    with TestClient(create_app(root, registry=default_registry())) as c:
        r = c.post("/api/import/wirefly", json={"text": EXAMPLE})
        assert r.status_code == 200, r.text
        got = r.json()
        assert got["title"] == "Demo example" and got["missing"] == ["demo-node"]
        nodes = {n["id"]: n for n in got["tab"]["nodes"]}
        assert (
            nodes["work"]["config"]["code"] == ""
        )  # a pasted file cannot bring its code files
        assert nodes["go"]["config"] == {"payload": "1"}

        for bad, why in [
            ("[1, 2]", "no nodes list"),
            ("a: [", "not YAML"),
            ('{"nodes": [{"id": "x"}]}', "not a Wirefly flow file"),
        ]:
            r = c.post("/api/import/wirefly", json={"text": bad})
            assert r.status_code == 422 and why in r.json()["detail"], (bad, r.text)
