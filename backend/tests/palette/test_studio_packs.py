"""Packs in the Node Studio (studio/service.py): a pack is a folder nodes/packs/<pack>/ of node files.

The pack is written by hand in tmp_path, then loaded by create_app at startup.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app

from .test_git import manifest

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
    (pack / "wirefly-pack.toml").write_text(manifest("demo", ["demo_node.py"]))
    (pack / "README.md").write_text("not a node file: ignored")
    (pack / "script.py").write_text("raise SystemExit('not listed in [nodes].files: never loaded')\n")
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
        assert "packs/demo/script" not in studio.loaded and studio.blocked == {}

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
from wirefly.studio.service import Studio, check_package  # noqa: E402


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


def make_pack(studio: Studio, pack: str, files: dict[str, str], **kw: object) -> Path:
    """The pack as an install leaves it, with a manifest listing its root node files (unless `files=`)."""
    root = studio.packs_dir / pack
    kw.setdefault("files", sorted(f for f in files if f.endswith(".py") and "/" not in f))
    files = {"wirefly-pack.toml": manifest(pack, **kw), **files}  # type: ignore[arg-type]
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
    root = make_pack(studio, "demo", {"demo_lib/__init__.py": "X = 41\n", "uses_lib.py": node_using("uses-lib", "from demo_lib import X")}, package="demo_lib")
    studio.load_packs()
    assert studio.registry.get("uses-lib") is not None, studio.problems
    report = await studio.validate("uses_lib", (root / "uses_lib.py").read_text(), key="packs/demo/uses_lib")
    assert report["ok"], report


def test_package_rules(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / "two" / name).mkdir(parents=True)
        (tmp_path / "two" / name / "__init__.py").touch()
    with pytest.raises(ValueError, match=r"b/ is a Python package too"):
        check_package(tmp_path / "two", "a")
    (tmp_path / "s" / "json").mkdir(parents=True)
    (tmp_path / "s" / "json" / "__init__.py").touch()
    with pytest.raises(ValueError, match="would clash with the module 'json'"):
        check_package(tmp_path / "s", "json")
    (tmp_path / "none" / "data").mkdir(parents=True)  # a folder without __init__.py is not a package
    with pytest.raises(ValueError, match=r"the folder data/ with an __init__.py is missing"):
        check_package(tmp_path / "none", "data")
    with pytest.raises(ValueError, match="lowercase"):
        check_package(tmp_path / "none", "class")
    (tmp_path / "ok" / "demo_ok_pkg").mkdir(parents=True)
    (tmp_path / "ok" / "demo_ok_pkg" / "__init__.py").touch()
    (tmp_path / "ok" / "data").mkdir()  # not a package: fine
    check_package(tmp_path / "ok", "demo_ok_pkg")


def test_pack_with_missing_deps_waits(studio: Studio) -> None:
    make_pack(studio, "demo", {"n.py": node_using("n-node", "")}, requires=["demo-dep==1.0"])
    studio.load_packs()
    assert studio.registry.get("n-node") is None
    assert studio.deps_state["demo"]["state"] == "installing"
    assert studio.problems["packs/demo/n"][0]["message"] == "installing dependencies…"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"requires": ["-e ."]}, "wirefly-pack.toml: python.requires"),
        ({"wirefly": ">=99"}, "needs Wirefly >=99, this is "),
        ({"name": "other"}, "its manifest names it 'other': remove it and install it again"),
        ({"platforms": ["windows"] if sys.platform != "win32" else ["linux"]}, "does not run on "),
    ],
)
def test_pack_that_cannot_run_here_is_blocked(studio: Studio, change: dict, reason: str) -> None:
    kw = {"name": "demo", **change}
    root = make_pack(studio, "demo", {"n.py": node_using("n-node", "")})
    (root / "wirefly-pack.toml").write_text(manifest(files=["n.py"], **kw))  # type: ignore[arg-type]
    studio.load_packs()
    assert studio.registry.get("n-node") is None
    assert studio.blocked["demo"].startswith(reason), studio.blocked
    assert "demo" not in studio.deps_state


def test_pack_without_manifest_is_blocked_until_updated(studio: Studio) -> None:
    root = make_pack(studio, "demo", {"n.py": node_using("n-node", "")})
    (root / "wirefly-pack.toml").unlink()
    studio.load_packs()
    assert studio.registry.get("n-node") is None
    assert studio.blocked == {"demo": "made for an older Wirefly (no wirefly-pack.toml): update it"}
    assert studio.pack_files("demo") == [] and studio.pack_paths("demo") == []
    (root / "wirefly-pack.toml").write_text(manifest("demo", ["n.py"]))
    assert studio.try_load_pack("demo") is True
    assert studio.registry.get("n-node") is not None and studio.blocked == {}


def test_pack_without_requirements_unchanged(studio: Studio) -> None:
    make_pack(studio, "demo", {"n.py": node_using("n-node", "")})
    studio.load_packs()
    assert studio.registry.get("n-node") is not None
    assert studio.deps_state["demo"]["state"] == "none"
    assert not (studio.packs_dir / ".deps").exists()
    assert studio.pack_names() == ["demo"]


async def test_deps_folder_on_path_after_load(studio: Studio) -> None:
    root = make_pack(studio, "demo", {"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==1.0"])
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
    make_pack(studio, "demo", {"n.py": node_using("n-node", "")}, requires=["demo-dep==2.0"])
    install_demo_dep(studio, "demo", ["demo-dep==1.0"])
    studio.load_packs()
    assert studio.deps_state["demo"]["state"] == "installing"


def test_unload_forgets_the_pack_package(studio: Studio) -> None:
    make_pack(studio, "demo", {"demo_lib2/__init__.py": "X = 1\n", "n.py": node_using("n-node", "import demo_lib2")}, package="demo_lib2")
    studio.load_packs()
    assert "demo_lib2" in sys.modules
    studio.unload_pack("demo")
    assert "demo_lib2" not in sys.modules  # an update reloads the new code
