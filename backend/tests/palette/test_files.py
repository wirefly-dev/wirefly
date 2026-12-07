"""Install a node from a .py file (palette/files.py) and the preview tokens (palette/tokens.py), over the API.

The app is built with `create_app(tmp_path)` and a real default registry, as in tests/studio/test_api.py.
"""

from __future__ import annotations

import textwrap
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.palette import tokens
from wirefly.palette.tokens import PreviewStore
from wirefly.registry import default_registry
from wirefly.server import create_app


def doubler(type_: str = "palette-doubler", label: str = "Palette doubler") -> str:
    return textwrap.dedent(
        f'''
        from wirefly.node import Node

        class PaletteDoubler(Node):
            """Doubles the payload."""
            type = {type_!r}
            label = {label!r}

            async def on_message(self, msg, send):
                msg["payload"] = msg["payload"] * 2
                await send(msg)
        '''
    ).lstrip("\n")


@pytest.fixture
def client(tmp_path: Path):
    with TestClient(create_app(tmp_path, registry=default_registry())) as c:
        yield c


def preview(client: TestClient, filename: str, code: str) -> dict:
    r = client.post("/api/palette/install/file/preview", json={"filename": filename, "code": code})
    assert r.status_code == 200, r.text
    return r.json()


def install(client: TestClient, token: str):  # noqa: ANN201
    return client.post("/api/palette/install/file", json={"token": token})


def palette(client: TestClient) -> dict[str, dict]:
    return {t["type"]: t for t in client.get("/api/node-types").json()}


# ------------------------------------------------------------ tokens


def test_token_single_use_and_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = {"now": 1000.0}
    monkeypatch.setattr(tokens, "time", types.SimpleNamespace(monotonic=lambda: clock["now"]))
    store = PreviewStore()

    token = store.put("file", {"n": 1})
    assert store.take(token, "file") == {"n": 1}
    with pytest.raises(KeyError):  # single use
        store.take(token, "file")

    token = store.put("git", {"n": 2})  # another kind is refused, and the token is then gone
    with pytest.raises(KeyError):
        store.take(token, "file")
    with pytest.raises(KeyError):
        store.take(token, "git")

    token = store.put("file", {"n": 3})
    clock["now"] += 599  # still valid just before 10 minutes
    assert store.take(token, "file") == {"n": 3}

    token = store.put("file", {"n": 4})
    clock["now"] += 601  # expired after 10 minutes
    with pytest.raises(KeyError):
        store.take(token, "file")
    with pytest.raises(KeyError):
        store.take("never-issued", "file")


# ----------------------------------------------------------- preview


def test_file_preview_shows_nodes_and_code(client: TestClient, tmp_path: Path) -> None:
    code = doubler()
    p = preview(client, "doubler.py", code)
    assert p["kind"] == "file"
    assert p["name"] == "doubler"
    assert p["ok"] is True
    assert p["token"]
    assert p["warning"]
    (f,) = p["files"]
    assert f["file"] == "doubler.py"
    assert f["code"] == code
    assert f["ok"] is True
    assert f["problems"] == []
    assert [(n["type"], n["label"]) for n in f["nodes"]] == [("palette-doubler", "Palette doubler")]
    assert set(f["nodes"][0]) == {"type", "label", "category"}
    assert not (tmp_path / "nodes" / "doubler.py").exists()  # a preview saves nothing


def test_file_preview_problems(client: TestClient) -> None:
    p = preview(client, "broken.py", "def oops(:\n")
    assert p["ok"] is False
    (f,) = p["files"]
    assert f["ok"] is False
    assert f["nodes"] == []
    assert f["problems"][0]["line"] == 1
    assert f["problems"][0]["kind"] == "error"
    assert f["code"] == "def oops(:\n"


def test_file_clash_with_builtin_refused(client: TestClient, tmp_path: Path) -> None:
    p = preview(client, "debug_clash.py", doubler(type_="debug"))
    assert p["ok"] is False
    messages = [pr["message"] for pr in p["files"][0]["problems"]]
    assert any("'debug'" in m and "already used by a builtin" in m for m in messages)

    assert install(client, p["token"]).status_code == 422  # a refused preview installs nothing
    assert not (tmp_path / "nodes" / "debug_clash.py").exists()
    assert palette(client)["debug"]["source"] == "builtin"


# ----------------------------------------------------------- install


def test_file_install_registers_and_saves(client: TestClient, tmp_path: Path) -> None:
    code = doubler()
    p = preview(client, "doubler.py", code)
    r = install(client, p["token"])
    assert r.status_code == 200
    assert r.json() == {"name": "doubler", "types": ["palette-doubler"]}
    assert palette(client)["palette-doubler"]["source"] == "project"
    assert (tmp_path / "nodes" / "doubler.py").read_text() == code
    assert install(client, p["token"]).status_code == 409  # the token is single use


def test_file_name_made_unique(client: TestClient, tmp_path: Path) -> None:
    first = preview(client, "doubler.py", doubler())
    assert install(client, first["token"]).status_code == 200

    second = preview(client, "doubler.py", doubler(type_="other-doubler"))
    assert second["name"] == "doubler_2"
    assert second["files"][0]["file"] == "doubler_2.py"
    assert second["ok"] is True
    assert install(client, second["token"]).status_code == 200
    assert (tmp_path / "nodes" / "doubler_2.py").exists()

    # the name comes from the file name: lower case, other characters become _
    assert preview(client, "My Node!.py", doubler(type_="my-node-x"))["name"] == "my_node"


def test_file_preview_refuses_what_is_not_a_python_file(client: TestClient) -> None:
    r = client.post("/api/palette/install/file/preview", json={"filename": "notes.txt", "code": "x"})
    assert r.status_code == 400


def test_unknown_token_is_409(client: TestClient) -> None:
    assert install(client, "not-a-token").status_code == 409
