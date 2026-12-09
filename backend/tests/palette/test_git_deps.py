"""A pack's requirements and package through install, update and remove (palette/git.py)."""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pydantic
import pytest
from fastapi.testclient import TestClient

from wirefly.palette import deps

from .conftest import build_wheel
from .test_git import INSTALL, PACKS, PREVIEW, author, palette, publish, upstream, with_manifest  # noqa: F401 - fixture


def node_using(type_: str, statement: str, label: str = "Uses something") -> str:
    return textwrap.dedent(
        f'''
        {statement}
        from wirefly.node import Node

        class UsesSomething(Node):
            """A pack node that imports something."""
            type = {type_!r}
            label = {label!r}

            async def on_message(self, msg, send):
                await send(msg)
        '''
    ).lstrip("\n")


@pytest.fixture(autouse=True)
def _clean_imports():
    before_path, before_modules = list(sys.path), set(sys.modules)
    yield
    sys.path[:] = before_path
    for name in set(sys.modules) - before_modules:
        if name.startswith(("demo_", "wirefly_project")):
            sys.modules.pop(name, None)


@pytest.fixture
def client(tmp_path: Path):
    from wirefly.registry import default_registry
    from wirefly.server import create_app

    (tmp_path / "project").mkdir()
    with TestClient(create_app(tmp_path / "project", registry=default_registry())) as c:
        yield c


def deps_dir(tmp_path: Path, tag: str | None = None) -> Path:
    return deps.deps_path(tmp_path / "project" / "nodes" / "packs", "demo-pack", tag)


def install(client: TestClient, upstream: Path) -> dict:
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert p["ok"], p
    r = client.post(INSTALL, json={"token": p["token"]})
    assert r.status_code == 200, r.text
    return p


def test_preview_lists_requirements_and_install_puts_them_in_the_project(client, tmp_path, upstream, wheelhouse) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==1.0"]))
    p = install(client, upstream)
    assert p["requirements"] == ["demo-dep==1.0"] and p["package"] is None
    assert "Python packages it lists" in p["warning"]
    assert (deps_dir(tmp_path) / "demo_dep").is_dir()
    assert "nodes/packs/.deps/" in (tmp_path / "project" / ".gitignore").read_text()
    assert palette(client)["n-node"]["source"] == "pack"
    (pack,) = client.get(PACKS).json()
    assert pack["requirements"] == ["demo-dep==1.0"] and pack["deps"] == "installed" and pack["deps_error"] is None


def test_preview_with_missing_package_reports_problem(client, tmp_path, upstream, wheelhouse) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "")}, requires=["no-such-package-xyz"]))
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert not p["ok"]
    (req,) = [c for c in p["checks"] if c["id"] == "requires"]
    assert req["state"] == "error" and req["label"] == "Python dependencies (1)" and req["detail"].startswith("not installed: ")


def test_refused_requirement_fails_the_manifest_check(client, tmp_path, upstream) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "")}, requires=["-e ."]))
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert not p["ok"] and p["checks"][0]["id"] == "manifest" and p["checks"][0]["state"] == "error"
    assert "python.requires" in p["checks"][0]["detail"] and "-e ." in p["checks"][0]["detail"]
    assert [c["state"] for c in p["checks"] if c["id"] in ("name", "wirefly", "platform", "nodes")] == ["skipped"] * 4


def test_requirement_wirefly_has_keeps_wirefly_copy(client, tmp_path, upstream, wheelhouse) -> None:
    build_wheel(wheelhouse, "pydantic", pydantic.VERSION, code="FAKE = True\n")  # pinned to Wirefly's version
    check = "import pydantic; assert not hasattr(pydantic, 'FAKE'), pydantic.__file__"
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", check)}, requires=["pydantic"]))
    install(client, upstream)
    assert (deps_dir(tmp_path) / "pydantic").is_dir()
    assert not hasattr(sys.modules["pydantic"], "FAKE")
    assert "n-node" in palette(client)


def test_package_of_the_pack_is_importable(client, tmp_path, upstream) -> None:
    publish(author(tmp_path, upstream), with_manifest({"demo_lib/__init__.py": "X = 1\n", "n.py": node_using("n-node", "from demo_lib import X")}, package="demo_lib"))
    p = install(client, upstream)
    assert p["package"] == "demo_lib"
    assert "n-node" in palette(client)


def test_symlink_anywhere_refused(client, tmp_path, upstream) -> None:
    work = author(tmp_path, upstream)
    (work / "demo_lib").mkdir()
    (work / "demo_lib" / "__init__.py").write_text("")
    os.symlink("/etc/passwd", work / "demo_lib" / "data")
    publish(work, with_manifest({"n.py": node_using("n-node", "")}, package="demo_lib"))
    p = client.post(PREVIEW, json={"url": str(upstream)}).json()
    assert not p["ok"]
    (links,) = [c for c in p["checks"] if c["id"] == "links"]
    assert links["state"] == "error" and links["detail"] == "demo_lib/data is a symbolic link"


def test_update_same_requirements_runs_no_installer(client, tmp_path, upstream, wheelhouse, monkeypatch) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest({"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==1.0"]))
    install(client, upstream)

    async def fail(*_args, **_kwargs):
        raise AssertionError("the installer must not run")

    monkeypatch.setattr(deps, "install", fail)
    publish(work, with_manifest({"n.py": node_using("n-node", "import demo_dep", label="Two")}, requires=["demo-dep==1.0"]))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["ok"], up
    assert up["requirements_changed"] is False and up["restart"] is False
    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).json()
    assert r["restart"] is False
    assert palette(client)["n-node"]["label"] == "Two"


def test_update_new_requirements_after_import_asks_restart(client, tmp_path, upstream, wheelhouse) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest({"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==1.0"]))
    install(client, upstream)
    assert "demo_dep" in sys.modules  # imported by the pack's node

    publish(work, with_manifest({}, files=["n.py"], requires=["demo-dep==2.0"]))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["ok"], up
    assert up["requirements"] == ["demo-dep==2.0"] and up["requirements_changed"] and up["restart"]
    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).json()
    assert r["restart"] is True
    tag = deps.platform_tag()
    assert deps.installed_hash(deps_dir(tmp_path, tag + ".new")) == deps.requirements_hash(["demo-dep==2.0"])
    assert deps.installed_hash(deps_dir(tmp_path)) == deps.requirements_hash(["demo-dep==1.0"])  # still in use
    assert client.get(PACKS).json()[0]["deps"] == "restart"


def test_update_new_requirements_not_imported_applies_live(client, tmp_path, upstream, wheelhouse) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest({"n.py": node_using("n-node", "")}, requires=["demo-dep==1.0"]))
    install(client, upstream)
    publish(work, with_manifest({"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==2.0"]))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["ok"] and up["requirements_changed"] and not up["restart"]
    r = client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).json()
    assert r["restart"] is False
    assert sys.modules["demo_dep"].VERSION == "2.0"


def test_update_preview_validates_a_new_package(client, tmp_path, upstream) -> None:
    work = author(tmp_path, upstream)
    publish(work, with_manifest({"n.py": node_using("n-node", "")}))
    install(client, upstream)
    publish(work, with_manifest({"demo_lib3/__init__.py": "X = 3\n", "m.py": node_using("m-node", "from demo_lib3 import X")}, files=["m.py", "n.py"], package="demo_lib3"))
    up = client.post(f"{PACKS}/demo-pack/update/preview").json()
    assert up["ok"], up
    assert up["package"] == "demo_lib3"
    assert client.post(f"{PACKS}/demo-pack/update", json={"token": up["token"]}).status_code == 200
    assert "m-node" in palette(client)


def test_remove_deletes_deps_and_says_restart(client, tmp_path, upstream, wheelhouse) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "import demo_dep")}, requires=["demo-dep==1.0"]))
    install(client, upstream)
    assert client.delete(f"{PACKS}/demo-pack").json() == {"ok": True, "restart": True}
    assert not deps_dir(tmp_path).parent.exists()


def test_remove_pack_whose_deps_are_missing(client, tmp_path, upstream, wheelhouse) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "")}, requires=["demo-dep==1.0"]))
    install(client, upstream)
    import shutil

    shutil.rmtree(deps_dir(tmp_path).parent)
    r = client.delete(f"{PACKS}/demo-pack")
    assert r.status_code == 200 and r.json() == {"ok": True, "restart": False}


# ---- final review fixes


def test_root_symlinks_refused(client, tmp_path, upstream) -> None:
    work = author(tmp_path, upstream)
    target = tmp_path / "outside_lib"
    target.mkdir()
    (target / "__init__.py").write_text("")
    os.symlink(target, work / "outside_lib")
    os.symlink("/etc/hostname", work / "wirefly-pack.toml")
    publish(work, {"n.py": node_using("n-node", "")})
    r = client.post(PREVIEW, json={"url": str(upstream)})
    assert r.status_code == 200, r.text  # the server's file is never read as the manifest
    p = r.json()
    assert not p["ok"]
    assert p["checks"][0]["state"] == "error" and "symbolic link" in p["checks"][0]["detail"]
    (links,) = [c for c in p["checks"] if c["id"] == "links"]
    assert set(links["detail"].splitlines()) == {"outside_lib is a symbolic link", "wirefly-pack.toml is a symbolic link"}


def test_update_and_remove_refused_while_installing(client, tmp_path, upstream) -> None:
    publish(author(tmp_path, upstream), with_manifest({"n.py": node_using("n-node", "")}))
    install(client, upstream)
    client.app.state.studio.deps_state["demo-pack"] = {"state": "installing", "error": None}
    assert client.post(f"{PACKS}/demo-pack/update/preview").status_code == 409
    assert client.delete(f"{PACKS}/demo-pack").status_code == 409
