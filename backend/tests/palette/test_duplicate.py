"""Tests for duplicating a palette node into a project node (src/wirefly/palette/duplicate.py).

Every built-in node type is duplicated into a file that the Studio validates (in its worker)
and registers under the new type. A real default registry and a Studio on `tmp_path`.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from wirefly.events import EventBus
from wirefly.node import Node
from wirefly.palette.duplicate import duplicate_source
from wirefly.registry import Registry, default_registry
from wirefly.studio.service import MODULE_PREFIX, Studio

BUILTINS = [(d["type"], d["label"]) for d in default_registry().describe() if d["source"] == "builtin"]


@pytest.fixture
def registry() -> Registry:
    return default_registry()


@pytest.fixture
def studio(tmp_path: Path, registry: Registry) -> Studio:
    return Studio(tmp_path, registry, EventBus())


@pytest.fixture(autouse=True)
def cleanup_modules():
    """Project nodes are imported under `wirefly_project_nodes.*`; drop them after each test."""
    yield
    for key in [k for k in sys.modules if k.startswith(MODULE_PREFIX)]:
        del sys.modules[key]


SHAPES = textwrap.dedent(
    '''
    from wirefly.node import Node


    def scale(value):
        return value * 2


    class Square(Node):
        """A square."""
        type = "square"
        label = "Square"

        async def on_message(self, msg, send):
            msg["payload"] = scale(msg["payload"])
            await send(msg)


    class Circle(Node):
        """A circle."""
        type = "circle"
        label = "Circle"

        async def on_message(self, msg, send):
            msg["payload"] = scale(msg["payload"]) + 1
            await send(msg)


    NODES = [Square, Circle]
    '''
).lstrip("\n")


@pytest.mark.parametrize(("type_", "label"), BUILTINS, ids=[t for t, _ in BUILTINS])
async def test_every_builtin_node_duplicates(type_: str, label: str, registry: Registry, studio: Studio) -> None:
    file_name, new_type, code = duplicate_source(registry, studio, type_, f"My {label}")
    report = await studio.save(file_name, code)
    assert report["ok"], report["problems"]
    assert new_type != type_
    assert registry.source(new_type) == "project"
    assert registry.get(new_type).label == f"My {label}"


def test_new_type_and_name_rules(registry: Registry, studio: Studio) -> None:
    # the label's slug is the type; the file name is the type with _ instead of -
    assert duplicate_source(registry, studio, "inject", "My inject")[:2] == ("my_inject", "my-inject")
    assert duplicate_source(registry, studio, "inject", "Hello, World!")[:2] == ("hello_world", "hello-world")

    # a type already in use gets the my- prefix
    assert duplicate_source(registry, studio, "csv", "CSV")[:2] == ("my_csv", "my-csv")

    # ... and then -2, -3 … once my-csv is taken too
    taken = type("Taken", (Node,), {"type": "my-csv", "label": "Taken"})
    registry.register(taken, "project")
    assert duplicate_source(registry, studio, "csv", "CSV")[:2] == ("my_csv_2", "my-csv-2")

    # a file name already in nodes/ (even a broken one) is made unique too
    studio.dir.mkdir(parents=True, exist_ok=True)
    (studio.dir / "my_inject.py").write_text("def oops(:\n")
    assert duplicate_source(registry, studio, "inject", "My inject")[:2] == ("my_inject_2", "my-inject")

    # refused: an empty label, and a label whose file name would not be a valid node name
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "inject", "   ")
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "inject", "!!!")
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "inject", "3D view")


async def test_duplicate_project_node_keeps_only_that_class(registry: Registry, studio: Studio) -> None:
    assert (await studio.save("shapes", SHAPES))["ok"]
    assert registry.source("circle") == "project"

    file_name, new_type, code = duplicate_source(registry, studio, "circle", "Disc")
    assert (file_name, new_type) == ("disc", "disc")
    # the other node class and the NODES list go, the helper function stays, the copy is the Circle class
    assert "class Square" not in code and "NODES" not in code
    assert "def scale" in code and "class Circle(Node)" in code
    assert 'type = "disc"' in code and 'label = "Disc"' in code and 'type = "circle"' not in code

    report = await studio.save(file_name, code)
    assert report["ok"], report["problems"]
    assert registry.source("disc") == "project" and registry.source("circle") == "project"
    assert registry.source("square") == "project"

    # a node that depends on a class the copy would drop is refused, not silently broken
    dependent =SHAPES.replace("class Circle(Node):", "class Circle(Square):").replace("NODES = [Square, Circle]", "")
    assert (await studio.save("shapes", dependent))["ok"]
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "circle", "Disc")


def test_unknown_and_subflow_refused(registry: Registry, studio: Studio) -> None:
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "no-such-type", "Anything")

    class Demo(Node):
        type = "subflow:demo"
        label = "Demo"

    registry.register(Demo, "subflow")
    with pytest.raises(ValueError):
        duplicate_source(registry, studio, "subflow:demo", "Copy")


def test_duplicate_route_saves_a_project_node_and_a_pack_node(tmp_path) -> None:
    """Through the API: a built-in and a node of a pack become project nodes, opened in the Studio."""
    from fastapi.testclient import TestClient

    from wirefly.registry import default_registry
    from wirefly.server import create_app

    pack = tmp_path / "nodes" / "packs" / "demo"
    pack.mkdir(parents=True)
    (pack / "shout.py").write_text(
        "from wirefly.node import Node\n\n\nclass Shout(Node):\n"
        '    """Shouts the payload."""\n\n    type = "shout"\n    label = "Shout"\n\n'
        "    async def on_message(self, msg, send):\n        msg['payload'] = str(msg['payload']).upper()\n        await send(msg)\n"
    )
    from .test_git import manifest

    (pack / "wirefly-pack.toml").write_text(manifest("demo", ["shout.py"]))
    with TestClient(create_app(tmp_path, registry=default_registry())) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert types["shout"]["source"] == "pack" and types["shout"]["pack"] == "demo"
        for type_, label in [("csv", "My CSV"), ("shout", "Louder")]:
            r = client.post("/api/palette/duplicate", json={"type": type_, "label": label})
            assert r.status_code == 200, r.text
            made = r.json()
            assert (tmp_path / "nodes" / f"{made['name']}.py").exists()
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert types["my-csv"]["source"] == "project" and types["louder"]["source"] == "project"
        assert client.post("/api/palette/duplicate", json={"type": "nope", "label": "X"}).status_code == 400
