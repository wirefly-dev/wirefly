"""Node.data_dir(): a folder of the project for a node's own files (pairing keys…), kept out of git."""

from __future__ import annotations

from pathlib import Path

import pytest

from wirefly.node import Node
from wirefly.registry import default_registry
from wirefly.runtime import Runtime
from wirefly.testing import NodeHarness


class Keeper(Node):
    """Keeps files."""

    type = "test-keeper"

    async def on_message(self, msg, send):  # noqa: ANN001, ANN201
        await send(msg)


def test_data_dir_created_and_ignored(tmp_path: Path) -> None:
    rt = Runtime(default_registry())
    rt.project_root = tmp_path
    d = rt.data_dir("homekit")
    assert d == tmp_path / "homekit" and d.is_dir()
    assert "homekit/" in (tmp_path / ".gitignore").read_text().splitlines()
    rt.data_dir("homekit")
    assert (tmp_path / ".gitignore").read_text().count("homekit/") == 1


@pytest.mark.parametrize("bad", ["nodes", "flows", "subflows", "../x", "A", "a/b", "", "x.yaml", "-x"])
def test_data_dir_refuses(tmp_path: Path, bad: str) -> None:
    rt = Runtime(default_registry())
    rt.project_root = tmp_path
    with pytest.raises(ValueError):
        rt.data_dir(bad)
    assert not (tmp_path / ".gitignore").exists()


def test_data_dir_without_project(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="no project folder"):
        Runtime(default_registry()).data_dir("homekit")


def test_node_data_dir_through_harness() -> None:
    h = NodeHarness(Keeper)
    d = h.node.data_dir("x")
    assert d.is_dir() and d.name == "x"
    with pytest.raises(ValueError):
        h.node.data_dir("nodes")
