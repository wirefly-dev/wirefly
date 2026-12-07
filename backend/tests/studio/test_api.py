"""Tests for the /api/studio endpoints (src/wirefly/server.py) through FastAPI's TestClient.

The app is built with `create_app(tmp_path)` and a real default registry, so project
nodes are really registered and the palette (/api/node-types) really lists them.
"""

from __future__ import annotations

import io
import textwrap
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app
from wirefly.studio import templates


def doubler(type_: str = "api-doubler", factor: int = 2, label: str = "Api doubler") -> str:
    return textwrap.dedent(
        f'''
        from wirefly.node import Node

        class ApiDoubler(Node):
            """Doubles the payload."""
            type = {type_!r}
            label = {label!r}

            async def on_message(self, msg, send):
                msg["payload"] = msg["payload"] * {factor}
                await send(msg)
        '''
    ).lstrip("\n")


SPIN = textwrap.dedent(
    '''
    from wirefly.node import Node

    class Spin(Node):
        type = "spin"
        label = "Spin"

        async def on_message(self, msg, send):
            while True:
                pass
    '''
).lstrip("\n")

CASE = {
    "name": "doubles",
    "steps": [{"input": {"payload": 2}}],
    "expect": {"outputs": [{"output": 0, "msg": {"payload": 4}}], "errors": []},
}


@pytest.fixture
def client(tmp_path: Path):
    app = create_app(tmp_path, registry=default_registry())
    with TestClient(app) as c:
        yield c


def palette(client: TestClient) -> dict[str, dict]:
    return {t["type"]: t for t in client.get("/api/node-types").json()}


# ------------------------------------------------------------ templates


def test_templates_list_only_id_label_and_description(client: TestClient) -> None:
    r = client.get("/api/studio/templates")
    assert r.status_code == 200
    body = r.json()
    assert [t["id"] for t in body] == [t["id"] for t in templates.TEMPLATES]
    assert all(set(t) == {"id", "label", "description"} for t in body)


# --------------------------------------------------------------- create


def test_create_from_a_template_writes_the_file_and_reports_validation(client: TestClient, tmp_path: Path) -> None:
    r = client.post("/api/studio/nodes", json={"name": "my_sensor", "template": "router"})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "my_sensor"
    assert body["code"] == templates.render("router", "my_sensor")
    assert body["report"]["ok"] is True
    assert (tmp_path / "nodes" / "my_sensor.py").read_text() == body["code"]


def test_create_defaults_to_the_transform_template(client: TestClient) -> None:
    body = client.post("/api/studio/nodes", json={"name": "plain"}).json()
    assert body["code"] == templates.render("transform", "plain")


@pytest.mark.parametrize("name", ["Bad-Name", "1x", "", "../evil", "a/b"])
def test_create_with_a_bad_name_is_400(client: TestClient, name: str) -> None:
    r = client.post("/api/studio/nodes", json={"name": name})
    assert r.status_code == 400


def test_creating_an_existing_node_is_409(client: TestClient) -> None:
    assert client.post("/api/studio/nodes", json={"name": "dup"}).status_code == 200
    r = client.post("/api/studio/nodes", json={"name": "dup", "template": "blank"})
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]


def test_created_nodes_show_up_in_the_list(client: TestClient) -> None:
    client.post("/api/studio/nodes", json={"name": "listed"})
    rows = client.get("/api/studio/nodes").json()
    assert [(r["name"], r["ok"], r["cases"]) for r in rows] == [("listed", True, 0)]


# ----------------------------------------------------------- read / save


def test_get_returns_the_code_and_the_cases(client: TestClient) -> None:
    client.post("/api/studio/nodes", json={"name": "readme_node", "template": "blank"})
    body = client.get("/api/studio/nodes/readme_node").json()
    assert body["name"] == "readme_node"
    assert body["code"] == templates.render("blank", "readme_node")
    assert body["cases"] == []


def test_put_saves_registers_for_the_palette_and_hot_reloads(client: TestClient) -> None:
    r = client.put("/api/studio/nodes/api_doubler", json={"code": doubler(label="Api v1")})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert palette(client)["api-doubler"]["source"] == "project"
    assert palette(client)["api-doubler"]["label"] == "Api v1"

    client.put("/api/studio/nodes/api_doubler", json={"code": doubler(label="Api v2")})
    assert palette(client)["api-doubler"]["label"] == "Api v2"  # hot reload is visible in the palette

    assert client.get("/api/studio/nodes").json() == [
        {"name": "api_doubler", "types": ["api-doubler"], "ok": True, "problems": [], "cases": 0}
    ]


def test_put_invalid_code_is_saved_and_reports_the_problem(client: TestClient, tmp_path: Path) -> None:
    r = client.put("/api/studio/nodes/broken_node", json={"code": "def oops(:\n"})
    assert r.status_code == 200
    report = r.json()
    assert report["ok"] is False
    assert report["problems"][0]["line"] == 1
    assert (tmp_path / "nodes" / "broken_node.py").read_text() == "def oops(:\n"
    assert "broken-node" not in palette(client)


def test_put_with_a_builtin_type_is_refused_in_the_report(client: TestClient) -> None:
    r = client.put("/api/studio/nodes/shadow", json={"code": doubler(type_="inject")})
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert palette(client)["inject"]["source"] == "builtin"


def test_validate_reports_without_writing_anything(client: TestClient, tmp_path: Path) -> None:
    r = client.post("/api/studio/nodes/unsaved/validate", json={"code": doubler(type_="unsaved-type")})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert not (tmp_path / "nodes" / "unsaved.py").exists()
    assert "unsaved-type" not in palette(client)


def test_startup_loads_project_nodes_that_already_exist(tmp_path: Path) -> None:
    (tmp_path / "nodes").mkdir()
    (tmp_path / "nodes" / "preexisting.py").write_text(doubler(type_="preexisting-type"))
    app = create_app(tmp_path, registry=default_registry())
    with TestClient(app) as c:
        assert palette(c)["preexisting-type"]["source"] == "project"
        assert c.get("/api/studio/nodes").json()[0]["ok"] is True


# ------------------------------------------------------------------ run


def test_run_returns_outputs_and_validates_the_timeout_bounds(client: TestClient) -> None:
    body = {"code": doubler(type_="api-doubler"), "type": "api-doubler", "steps": [{"input": {"payload": 4}}]}
    r = client.post("/api/studio/nodes/api_doubler/run", json=body)
    assert r.status_code == 200
    assert r.json()["ok"] is True
    outs = [e["msg"]["payload"] for e in r.json()["events"] if e["kind"] == "output"]
    assert outs == [8]

    for timeout in (0, -1, 61):
        assert client.post("/api/studio/nodes/api_doubler/run", json={**body, "timeout": timeout}).status_code == 422
    assert client.post("/api/studio/nodes/api_doubler/run", json={**body, "timeout": 60}).status_code == 200


def test_run_is_stopped_after_its_timeout(client: TestClient) -> None:
    body = {"code": SPIN, "steps": [{"input": {"payload": 1}}], "timeout": 1}
    r = client.post("/api/studio/nodes/spin/run", json=body)
    assert r.status_code == 200
    assert r.json()["timeout"] is True
    assert r.json()["ok"] is False


# ---------------------------------------------------------------- cases


def test_cases_are_saved_listed_run_and_cleared(client: TestClient, tmp_path: Path) -> None:
    code = doubler(type_="case-doubler")
    client.put("/api/studio/nodes/case_doubler", json={"code": code})

    r = client.put("/api/studio/nodes/case_doubler/cases", json={"cases": [CASE]})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "pytest": "nodes/tests/test_case_doubler.py"}
    assert (tmp_path / "nodes" / "tests" / "test_case_doubler.py").exists()
    assert client.get("/api/studio/nodes/case_doubler").json()["cases"] == [CASE]

    results = client.post("/api/studio/nodes/case_doubler/cases/run", json={"code": code}).json()
    assert [(r["name"], r["passed"]) for r in results] == [("doubles", True)]

    cleared = client.put("/api/studio/nodes/case_doubler/cases", json={"cases": []})
    assert cleared.json() == {"ok": True, "pytest": None}
    assert not (tmp_path / "nodes" / "tests" / "test_case_doubler.py").exists()


def test_saving_cases_for_an_unknown_node_is_404(client: TestClient) -> None:
    r = client.put("/api/studio/nodes/ghost/cases", json={"cases": [CASE]})
    assert r.status_code == 404


# ---------------------------------------------------------------- delete


def test_delete_removes_the_node_its_cases_and_its_palette_entry(client: TestClient, tmp_path: Path) -> None:
    client.put("/api/studio/nodes/gone", json={"code": doubler(type_="gone-type")})
    client.put("/api/studio/nodes/gone/cases", json={"cases": [CASE]})
    assert "gone-type" in palette(client)

    assert client.delete("/api/studio/nodes/gone").json() == {"ok": True}
    assert client.get("/api/studio/nodes/gone").status_code == 404
    assert "gone-type" not in palette(client)
    assert not (tmp_path / "nodes" / "gone.py").exists()
    assert not (tmp_path / "nodes" / "gone.tests.yaml").exists()
    assert not (tmp_path / "nodes" / "tests" / "test_gone.py").exists()


# --------------------------------------------------------------- export


def test_export_is_a_zip_attachment_named_after_the_node(client: TestClient) -> None:
    client.post("/api/studio/nodes", json={"name": "my_sensor"})
    r = client.get("/api/studio/nodes/my_sensor/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"] == 'attachment; filename="wirefly-my-sensor.zip"'
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "wirefly-my-sensor/pyproject.toml" in names
    assert "wirefly-my-sensor/src/wirefly_my_sensor/my_sensor.py" in names


# ------------------------------------------------------- bad names & 404s

ENDPOINTS = [
    ("GET", "/api/studio/nodes/{n}", None),
    ("PUT", "/api/studio/nodes/{n}", {"code": "x = 1"}),
    ("DELETE", "/api/studio/nodes/{n}", None),
    ("POST", "/api/studio/nodes/{n}/validate", {"code": "x = 1"}),
    ("POST", "/api/studio/nodes/{n}/run", {"code": "x = 1"}),
    ("PUT", "/api/studio/nodes/{n}/cases", {"cases": []}),
    ("POST", "/api/studio/nodes/{n}/cases/run", {"code": "x = 1"}),
    ("GET", "/api/studio/nodes/{n}/export", None),
]


@pytest.mark.parametrize(("method", "url", "body"), ENDPOINTS, ids=[f"{m} {u}" for m, u, _ in ENDPOINTS])
def test_every_endpoint_refuses_a_bad_name_with_400(client: TestClient, method: str, url: str, body) -> None:  # noqa: ANN001
    r = client.request(method, url.format(n="Bad-Name"), json=body)
    assert r.status_code == 400


@pytest.mark.parametrize("url", ["/api/studio/nodes/ghost", "/api/studio/nodes/ghost/export"])
def test_reading_an_unknown_node_is_404(client: TestClient, url: str) -> None:
    assert client.get(url).status_code == 404
