"""Packs in the Node Studio (studio/service.py): a pack is a folder nodes/packs/<pack>/ of node files.

The pack is written by hand in tmp_path, then loaded by create_app at startup.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app

PACK_NODE = textwrap.dedent(
    '''
    from wirefly.node import Node

    class DemoNode(Node):
        """A node of the demo pack."""
        type = "demo-pack-node"
        label = "Demo pack node"

        async def on_message(self, msg, send):
            await send(msg)
    '''
).lstrip("\n")


def test_pack_files_load_with_source_pack_and_unload(tmp_path: Path) -> None:
    pack = tmp_path / "nodes" / "packs" / "demo"
    pack.mkdir(parents=True)
    (pack / "demo_node.py").write_text(PACK_NODE)
    (pack / "README.md").write_text("not a node file: ignored")
    (pack / "tests").mkdir()
    (pack / "tests" / "test_demo_node.py").write_text("# sub-folders are not pack nodes\n")

    registry = default_registry()
    app = create_app(tmp_path, registry=registry)
    with TestClient(app) as client:
        studio = app.state.studio
        assert studio.pack_names() == ["demo"]
        assert studio.pack_files("demo") == ["demo_node"]
        assert studio.loaded["packs/demo/demo_node"] == ["demo-pack-node"]
        assert studio.pack_of("demo-pack-node") == "demo"
        assert studio.problems["packs/demo/demo_node"] == []

        node = next(t for t in client.get("/api/node-types").json() if t["type"] == "demo-pack-node")
        assert node["source"] == "pack"
        assert node["pack"] == "demo"
        assert "pack" not in next(t for t in client.get("/api/node-types").json() if t["type"] == "debug")

        studio.unload_pack("demo")
        assert "demo-pack-node" not in registry
        assert studio.loaded == {}
        assert (pack / "demo_node.py").exists()  # unloading keeps the files

        studio.load_pack("demo")
        assert registry.source("demo-pack-node") == "pack"
        assert studio.pack_of("demo-pack-node") == "demo"


# ---- a pack's package and dependencies on the import path

import json  # noqa: E402
import sys  # noqa: E402

import pytest  # noqa: E402

from wirefly.events import EventBus  # noqa: E402
from wirefly.palette import deps  # noqa: E402
from wirefly.studio.service import Studio, pack_package  # noqa: E402


def node_using(type_: str, statement: str) -> str:
    return textwrap.dedent(
        f'''
        {statement}
        from wirefly.node import Node

        class UsesSomething(Node):
            """A pack node that imports something."""
            type = {type_!r}
            label = "Uses something"

            async def on_message(self, msg, send):
                await send(msg)
        '''
    ).lstrip("\n")


@pytest.fixture
def studio(tmp_path: Path):
    before_path, before_modules = list(sys.path), set(sys.modules)
    yield Studio(tmp_path, default_registry(), EventBus())
    sys.path[:] = before_path
    for name in set(sys.modules) - before_modules:
        if name.startswith(("demo_", "wirefly_project")):
            sys.modules.pop(name, None)


def make_pack(studio: Studio, pack: str, files: dict[str, str]) -> Path:
    root = studio.packs_dir / pack
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return root


def install_demo_dep(studio: Studio, pack: str, reqs: list[str]) -> Path:
    """What an install leaves: demo_dep in the pack's deps folder, with its marker."""
    folder = deps.deps_path(studio.packs_dir, pack)
    (folder / "demo_dep").mkdir(parents=True)
    (folder / "demo_dep" / "__init__.py").write_text("VALUE = 7\n")
    (folder / deps.MARKER).write_text(json.dumps({"hash": deps.requirements_hash(reqs)}))
    return folder


async def test_pack_package_is_importable_from_its_files(studio: Studio) -> None:
    root = make_pack(studio, "demo", {"demo_lib/__init__.py": "X = 41\n", "uses_lib.py": node_using("uses-lib", "from demo_lib import X")})
    studio.load_packs()
    assert studio.registry.get("uses-lib") is not None, studio.problems
    report = await studio.validate("uses_lib", (root / "uses_lib.py").read_text(), key="packs/demo/uses_lib")
    assert report["ok"], report


def test_two_packages_or_shadowing_name_refused(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / "two" / name).mkdir(parents=True)
        (tmp_path / "two" / name / "__init__.py").touch()
    with pytest.raises(ValueError, match="one package"):
        pack_package(tmp_path / "two")
    (tmp_path / "s" / "json").mkdir(parents=True)
    (tmp_path / "s" / "json" / "__init__.py").touch()
    with pytest.raises(ValueError, match="json"):
        pack_package(tmp_path / "s")
    (tmp_path / "none" / "data").mkdir(parents=True)  # a folder without __init__.py is not a package
    assert pack_package(tmp_path / "none") is None


def test_pack_with_missing_deps_waits(studio: Studio) -> None:
    make_pack(studio, "demo", {"requirements.txt": "demo-dep==1.0\n", "n.py": node_using("n-node", "")})
    studio.load_packs()
    assert studio.registry.get("n-node") is None
    assert studio.deps_state["demo"]["state"] == "installing"
    assert studio.problems["packs/demo/n"][0]["message"] == "installing dependencies…"


def test_pack_with_bad_requirements_fails(studio: Studio) -> None:
    make_pack(studio, "demo", {"requirements.txt": "-e .\n", "n.py": node_using("n-node", "")})
    studio.load_packs()
    assert studio.registry.get("n-node") is None
    assert studio.deps_state["demo"]["state"] == "failed" and "line 1" in studio.deps_state["demo"]["error"]


def test_pack_without_requirements_unchanged(studio: Studio) -> None:
    make_pack(studio, "demo", {"n.py": node_using("n-node", "")})
    studio.load_packs()
    assert studio.registry.get("n-node") is not None
    assert studio.deps_state["demo"]["state"] == "none"
    assert not (studio.packs_dir / ".deps").exists()
    assert studio.pack_names() == ["demo"]


async def test_deps_folder_on_path_after_load(studio: Studio) -> None:
    root = make_pack(studio, "demo", {"requirements.txt": "demo-dep==1.0\n", "n.py": node_using("n-node", "import demo_dep")})
    folder = install_demo_dep(studio, "demo", ["demo-dep==1.0"])
    studio.load_packs()
    assert studio.registry.get("n-node") is not None, studio.problems
    assert studio.deps_state["demo"]["state"] == "installed"
    assert str(folder) in sys.path
    site = next(p for p in sys.path if p.endswith("site-packages"))
    assert sys.path.index(str(folder)) > sys.path.index(site)  # Wirefly's packages win
    assert studio.extra_paths() == [str(folder)]
    assert (await studio.validate("n", (root / "n.py").read_text(), key="packs/demo/n"))["ok"]


def test_requirements_changed_since_install_waits(studio: Studio) -> None:
    make_pack(studio, "demo", {"requirements.txt": "demo-dep==2.0\n", "n.py": node_using("n-node", "")})
    install_demo_dep(studio, "demo", ["demo-dep==1.0"])
    studio.load_packs()
    assert studio.deps_state["demo"]["state"] == "installing"


def test_unload_forgets_the_pack_package(studio: Studio) -> None:
    make_pack(studio, "demo", {"demo_lib2/__init__.py": "X = 1\n", "n.py": node_using("n-node", "import demo_lib2")})
    studio.load_packs()
    assert "demo_lib2" in sys.modules
    studio.unload_pack("demo")
    assert "demo_lib2" not in sys.modules  # an update reloads the new code
