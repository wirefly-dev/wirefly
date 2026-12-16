"""Flow templates: ready-made flow tabs to start from (Ctrl+K › New flow from a template…).

Each template is a YAML file of `assets/flow-templates/`: a title, a description, an icon, tags, and the tab's
nodes and edges in the editor's format (ApiTab). The editor copies one into a new tab with fresh ids; nothing
runs until it is deployed. A template whose node types are not all installed says which are missing: they
come from a pack (Manage palette).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from .registry import Registry

log = logging.getLogger("wirefly.flowtemplates")

FOLDER = Path(__file__).parent / "assets" / "flow-templates"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _read(path: Path) -> dict[str, Any] | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        log.warning("flow template %s unreadable: %s", path.name, exc)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list) or not data.get("title"):
        log.warning("flow template %s: no title or no nodes", path.name)
        return None
    return data


def _all(folder: Path = FOLDER) -> dict[str, dict[str, Any]]:
    found = {}
    for path in sorted(folder.glob("*.yaml")):
        if ID_RE.match(path.stem) and (data := _read(path)) is not None:
            found[path.stem] = data
    return found


def missing_types(data: dict[str, Any], registry: Registry) -> list[str]:
    types = {n.get("type") for n in data.get("nodes", []) if isinstance(n, dict)}
    return sorted(t for t in types if isinstance(t, str) and registry.get(t) is None)


def summary(tid: str, data: dict[str, Any], registry: Registry) -> dict[str, Any]:
    return {
        "id": tid,
        "title": str(data["title"]),
        "description": str(data.get("description") or ""),
        "icon": str(data.get("icon") or "workflow"),
        "tags": [str(t) for t in data.get("tags") or []],
        "nodes": len(data["nodes"]),
        "missing": missing_types(data, registry),
    }


def listing(registry: Registry, folder: Path = FOLDER) -> list[dict[str, Any]]:
    """Every template, installable ones first, then by title."""
    rows = [summary(tid, data, registry) for tid, data in _all(folder).items()]
    return sorted(rows, key=lambda r: (bool(r["missing"]), r["title"].lower()))


def get(tid: str, registry: Registry, folder: Path = FOLDER) -> dict[str, Any] | None:
    """One template with its nodes and edges, or None."""
    if not ID_RE.match(tid):
        return None
    path = folder / f"{tid}.yaml"
    data = _read(path) if path.is_file() else None
    if data is None:
        return None
    edges = [_edge(e) for e in data.get("edges") or [] if isinstance(e, dict)]
    return {**summary(tid, data, registry), "tab": {"nodes": data["nodes"], "edges": edges}}


def _edge(e: dict[str, Any]) -> dict[str, Any]:
    """The editor's edge shape: `output` is said even when a template leaves it out (the first one)."""
    return e if "service" in e else {"output": 0, **e}
