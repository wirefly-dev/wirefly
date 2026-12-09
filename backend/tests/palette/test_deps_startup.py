"""A project copied to another machine: the packs' dependencies are installed at start-up, then their nodes start."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.palette import deps
from wirefly.registry import default_registry
from wirefly.server import create_app

from .test_git import manifest
from .test_git_deps import node_using

RETRY = "/api/palette/packs/demo/deps/retry"


@pytest.fixture(autouse=True)
def _clean_imports():
    before_path, before_modules = list(sys.path), set(sys.modules)
    yield
    sys.path[:] = before_path
    for name in set(sys.modules) - before_modules:
        if name.startswith(("demo_", "wirefly_project")):
            sys.modules.pop(name, None)


def make_project(tmp_path: Path, requirements: str) -> Path:
    """A project whose flow uses the node `n-node` of the pack `demo`; nothing installed for this machine."""
    root = tmp_path / "project"
    pack = root / "nodes" / "packs" / "demo"
    pack.mkdir(parents=True)
    reqs = [r for r in requirements.splitlines() if r]
    (pack / "wirefly-pack.toml").write_text(manifest("demo", ["n.py"], requires=reqs))
    (pack / "n.py").write_text(node_using("n-node", "import demo_dep"))
    (root / "flows").mkdir()
    (root / "flows" / "main.yaml").write_text("id: main\nlabel: Main\nnodes:\n- id: node-1\n  type: n-node\n  config: {}\n  wires: [[]]\n")
    return root


def wait_until(pred, timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.05)


def pack_item(client: TestClient) -> dict:
    (item,) = client.get("/api/palette/packs").json()
    return item


def running(app) -> bool:
    return "node-1" in app.state.runtime.nodes


def test_new_machine_installs_then_starts_nodes(tmp_path, wheelhouse) -> None:
    root = make_project(tmp_path, "demo-dep==1.0\n")
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        wait_until(lambda: running(app))
        assert pack_item(client)["deps"] == "installed"
        assert (root / "nodes" / "packs" / ".deps" / "demo" / deps.platform_tag() / "demo_dep").is_dir()


def test_offline_start_fails_cleanly_and_retry_works(tmp_path, wheelhouse, monkeypatch) -> None:
    (tmp_path / "empty").mkdir()
    monkeypatch.setattr(deps, "EXTRA_ARGS", ["--no-index", "--find-links", str(tmp_path / "empty")])
    root = make_project(tmp_path, "demo-dep==1.0\n")
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        wait_until(lambda: pack_item(client)["deps"] == "failed")
        assert pack_item(client)["deps_error"]
        assert "unknown type" in app.state.runtime.statuses["node-1"]["text"]
        assert not running(app)
        monkeypatch.setattr(deps, "EXTRA_ARGS", ["--no-index", "--find-links", str(wheelhouse)])
        r = client.post(RETRY)
        assert r.status_code == 200, r.text
        assert r.json()["deps"] == "installed"
        assert running(app)


def test_retry_when_not_failed_is_409(tmp_path, wheelhouse) -> None:
    root = make_project(tmp_path, "demo-dep==1.0\n")
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        wait_until(lambda: running(app))
        assert client.post(RETRY).status_code == 409
        assert client.post("/api/palette/packs/nope/deps/retry").status_code == 404


def test_pending_folder_swapped_at_start(tmp_path) -> None:
    root = make_project(tmp_path, "demo-dep==2.0\n")
    current = deps.deps_path(root / "nodes" / "packs", "demo")
    pending = current.with_name(current.name + ".new")
    for folder, version in ((current, "1.0"), (pending, "2.0")):
        (folder / "demo_dep").mkdir(parents=True)
        (folder / "demo_dep" / "__init__.py").write_text(f"VERSION = {version!r}\n")
        (folder / deps.MARKER).write_text(json.dumps({"hash": deps.requirements_hash([f"demo-dep=={version}"])}))
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        assert not pending.exists()
        assert (current / "demo_dep" / "__init__.py").read_text() == "VERSION = '2.0'\n"
        assert pack_item(client)["deps"] == "installed"
        assert running(app)


def test_unexpected_install_error_fails_the_pack_and_shutdown_is_clean(tmp_path, monkeypatch) -> None:
    async def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(deps, "install", broken)
    root = make_project(tmp_path, "demo-dep==1.0\n")
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        wait_until(lambda: pack_item(client)["deps"] == "failed")
        assert "disk full" in pack_item(client)["deps_error"]
    # leaving the block ran the shutdown without raising


def test_failed_swap_does_not_stop_the_start(tmp_path, monkeypatch) -> None:
    root = make_project(tmp_path, "demo-dep==2.0\n")
    current = deps.deps_path(root / "nodes" / "packs", "demo")
    pending = current.with_name(current.name + ".new")
    pending.mkdir(parents=True)

    def refuse(self, target):  # noqa: ANN001
        raise OSError("busy")

    monkeypatch.setattr(Path, "rename", refuse)
    app = create_app(root, registry=default_registry())
    with TestClient(app) as client:
        assert client.get("/api/info").status_code == 200
        assert pending.exists()  # kept for the next start
