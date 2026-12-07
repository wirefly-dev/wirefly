"""Secret variables of Env nodes live in secrets.yaml, never in the flow files."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import yaml

from wirefly.project import Project
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef

REG = default_registry()


def env_tab(*rows: dict) -> list[FlowDef]:
    node = NodeDef(id="e1", type="env", flow_id="f1", config={"vars": list(rows)})
    return [FlowDef(id="f1", label="Flow 1", nodes=[node])]


def flow_rows(root: Path) -> list[dict]:
    return yaml.safe_load((root / "flows" / "f1.yaml").read_text())["nodes"][0]["config"]["vars"]


def secrets(root: Path) -> dict:
    f = root / "secrets.yaml"
    return yaml.safe_load(f.read_text()) if f.exists() else {}


def loaded_rows(root: Path) -> list[dict]:
    return Project(root, REG).load_flows()[0].nodes[0].config["vars"]


def test_secret_row_goes_to_secrets_yaml(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows(env_tab({"name": "KEY", "value": "sk-1", "secret": True}))
    assert flow_rows(tmp_path) == [{"name": "KEY", "value": "", "secret": True}]
    assert "sk-1" not in (tmp_path / "flows" / "f1.yaml").read_text()
    assert secrets(tmp_path) == {"e1": {"vars.KEY": "sk-1"}}
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.yaml").st_mode) == 0o600


def test_secret_row_comes_back_on_load(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows(env_tab({"name": "KEY", "value": "sk-1", "secret": True}))
    node = Project(tmp_path, REG).load_flows()[0].nodes[0]
    assert node.config["vars"] == [{"name": "KEY", "value": "sk-1", "secret": True}]
    assert not any(k.startswith("vars.") for k in node.config)


def test_secret_row_survives_two_saves(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows(env_tab({"name": "KEY", "value": "sk-1", "secret": True}))
    again = Project(tmp_path, REG)
    again.save_flows(again.load_flows())
    assert secrets(tmp_path) == {"e1": {"vars.KEY": "sk-1"}}
    assert loaded_rows(tmp_path)[0]["value"] == "sk-1"


def test_env_ref_secret_stays_in_flow(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows(env_tab({"name": "KEY", "value": "${OPENAI_KEY}", "secret": True}))
    assert flow_rows(tmp_path)[0]["value"] == "${OPENAI_KEY}"
    assert secrets(tmp_path) == {}


def test_renamed_secret_row_drops_old_secret(tmp_path: Path) -> None:
    proj = Project(tmp_path, REG)
    proj.save_flows(env_tab({"name": "OLD", "value": "s", "secret": True}))
    proj.save_flows(env_tab({"name": "NEW", "value": "s", "secret": True}))
    assert secrets(tmp_path) == {"e1": {"vars.NEW": "s"}}


def test_non_secret_row_stays_in_flow(tmp_path: Path) -> None:
    Project(tmp_path, REG).save_flows(env_tab({"name": "HOST", "value": "mqtt.local"}))
    assert flow_rows(tmp_path) == [{"name": "HOST", "value": "mqtt.local"}]
    assert secrets(tmp_path) == {}
