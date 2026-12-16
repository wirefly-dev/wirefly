"""Groups: a titled frame around some nodes of a flow, kept in the project, ignored by the runtime."""

from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, GroupDef, NodeDef
from wirefly.server import create_app

REG = default_registry()


def nd(id: str, type: str = "debug") -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1")


def test_the_project_keeps_groups(tmp_path: Path) -> None:
    flow = FlowDef(
        id="f1",
        label="F",
        nodes=[nd("a"), nd("b"), nd("c")],
        groups=[GroupDef(id="g1", label="Lights", color="#ffbfbf", nodes=["a", "b"]), GroupDef(id="g2", nodes=["c"])],
    )
    Project(tmp_path, REG).save_flows([flow])
    text = (tmp_path / "flows" / "f1.yaml").read_text()
    assert "nodes: [a, b]" in text and text.index("groups:") < text.index("\nnodes:")
    (back,) = Project(tmp_path, REG).load_flows()
    assert back.groups == flow.groups


def test_a_flow_without_groups_says_nothing(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows([FlowDef(id="f1", label="F", nodes=[nd("a")])])
    assert "groups" not in (tmp_path / "flows" / "f1.yaml").read_text()


def test_missing_nodes_and_empty_groups_are_dropped(tmp_path: Path) -> None:
    flow = FlowDef(
        id="f1",
        label="F",
        nodes=[nd("a")],
        groups=[GroupDef(id="g1", nodes=["a", "gone", "a"]), GroupDef(id="g2", nodes=["gone"])],
    )
    Project(tmp_path, REG).save_flows([flow])
    (back,) = Project(tmp_path, REG).load_flows()
    assert [(g.id, g.nodes) for g in back.groups] == [("g1", ["a"])]


def test_a_bad_color_in_the_file_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    (tmp_path / "flows" / "f1.yaml").write_text(
        "id: f1\nlabel: F\ngroups:\n- {id: g1, label: X, color: 'red; x', nodes: [a]}\n- nope\n"
        "nodes:\n- {id: a, type: debug, config: {}, wires: []}\n"
    )
    (f1,) = Project(tmp_path, REG).load_flows()
    assert [(g.id, g.color) for g in f1.groups] == [("g1", "")]


def test_the_api_carries_groups_and_the_runtime_ignores_them(tmp_path: Path) -> None:
    app = create_app(tmp_path)
    tab = {
        "id": "f1",
        "label": "F",
        "nodes": [{"id": "a", "type": "debug"}, {"id": "b", "type": "debug"}],
        "edges": [],
        "groups": [{"id": "g1", "label": "Both", "color": "#a0c4ff", "nodes": ["a", "b"]}],
    }
    with TestClient(app) as c:
        r = c.put("/api/flows", json={"tabs": [tab]})
        assert r.status_code == 200, r.text
        assert set(app.state.runtime.nodes) == {"a", "b"}
        got = c.get("/api/flows").json()["tabs"][0]
        assert got["groups"] == tab["groups"]
        bad = c.put("/api/flows", json={"tabs": [{**tab, "groups": [{"id": "g1", "color": "red"}]}]})
        assert bad.status_code == 422


def test_a_subflow_keeps_its_groups_in_its_file_and_through_the_api(tmp_path: Path) -> None:
    from wirefly.subflows import SubflowDef

    sf = SubflowDef(
        id="sf",
        label="Sub",
        nodes=[NodeDef(id="a", type="debug", flow_id="sf")],
        groups=[GroupDef(id="g", label="Inside", nodes=["a", "gone"])],
    )
    Project(tmp_path, REG).save_subflows([sf])
    (back,) = Project(tmp_path, REG).load_subflows()
    assert [(g.label, g.nodes) for g in back.groups] == [("Inside", ["a"])]
    with TestClient(create_app(tmp_path)) as c:
        got = c.get("/api/flows").json()["subflows"][0]
        assert got["groups"] == [{"id": "g", "label": "Inside", "color": "", "nodes": ["a"]}]
        got["groups"][0]["label"] = "Renamed"
        r = c.put("/api/flows", json={"tabs": [], "subflows": [got]})
        assert r.status_code == 200, r.text
        assert c.get("/api/flows").json()["subflows"][0]["groups"][0]["label"] == "Renamed"
