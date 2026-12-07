"""The Env nodes linked to a node (env_from): flow files, the flows API, the MCP node shape."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from wirefly.ai.workspace import AiError, from_api_tab, to_api_tab

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef
from wirefly.server import ApiEdge, ApiNode, ApiTab, _graph_api, _graph_defs

REG = default_registry()


def tab(*nodes: NodeDef) -> FlowDef:
    return FlowDef(id="f1", label="Flow 1", nodes=list(nodes))


def test_env_from_saved_and_loaded(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    proj.save_flows([tab(NodeDef(id="n1", type="debug", flow_id="f1", env_from=["e1", "e2"]))])
    data = yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())
    assert data["nodes"][0]["env_from"] == ["e1", "e2"]
    assert Project(tmp_path, REG).load_flows()[0].nodes[0].env_from == ["e1", "e2"]


def test_env_from_omitted_when_empty(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows([tab(NodeDef(id="n1", type="debug", flow_id="f1"))])
    data = yaml.safe_load((tmp_path / "flows" / "f1.yaml").read_text())
    assert "env_from" not in data["nodes"][0]


def api_tab(edges: list[ApiEdge]) -> ApiTab:
    nodes = [ApiNode(id=i, type="debug", x=0, y=0, config={}) for i in ("e1", "e2", "n1")]
    return ApiTab(id="f1", label="Flow 1", nodes=nodes, edges=edges)


def test_api_env_edges_round_trip() -> None:
    edges = [ApiEdge(source="e1", target="n1", service="env"), ApiEdge(source="e2", target="n1", service="env")]
    defs = {d.id: d for d in _graph_defs(api_tab(edges), REG)}
    assert defs["n1"].env_from == ["e1", "e2"]
    assert defs["n1"].uses == {}
    _, back = _graph_api(list(defs.values()))
    assert sorted((e.source, e.target, e.service) for e in back) == [("e1", "n1", "env"), ("e2", "n1", "env")]


def test_dangling_env_from_is_dropped() -> None:
    edges = [ApiEdge(source="gone", target="n1", service="env"), ApiEdge(source="e1", target="n1", service="env")]
    defs = {d.id: d for d in _graph_defs(api_tab(edges), REG)}
    assert defs["n1"].env_from == ["e1"]


def test_mcp_env_from_validated() -> None:
    base = [{"id": "e1", "type": "env"}, {"id": "n1", "type": "debug"}]
    with pytest.raises(AiError, match="env_from"):
        to_api_tab("t", "T", [base[0], {**base[1], "env_from": "e1"}])
    with pytest.raises(AiError, match="env_from"):
        to_api_tab("t", "T", [base[0], {**base[1], "env_from": ["other"]}])
    t = to_api_tab("t", "T", [base[0], {**base[1], "env_from": ["e1"]}])
    assert [(e.source, e.target, e.service) for e in t.edges] == [("e1", "n1", "env")]
    assert {n["id"]: n.get("env_from") for n in from_api_tab(t)} == {"e1": None, "n1": ["e1"]}
