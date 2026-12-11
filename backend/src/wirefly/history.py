"""The last deploys: each one's flows, to compare with what runs now, or to deploy again.

In `<project>/history/` (kept out of git), one JSON file per deploy: `{"meta": {...}, "flows": {...}}`, the flows
as the API gives them. The newest KEEP are kept. A deploy that changes nothing adds nothing.

The files hold what the flows hold, server passwords included (like secrets.yaml): they are written readable by
their owner only.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from .project import data_dir, write_file

log = logging.getLogger(__name__)

KEEP = 30
ID_RE = re.compile(r"^\d{13,16}$")


def _nodes(flows: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """(graph id, node id) -> what a deploy compares of a node: its type, settings, state and wires."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for g in [*flows.get("tabs", []), *flows.get("subflows", [])]:
        wires = {}
        for e in g.get("edges", []):
            wires.setdefault(e["source"], []).append((e.get("output", 0), e["target"], e.get("service"), bool(e.get("disabled"))))
        for n in g.get("nodes", []):
            out[(g["id"], n["id"])] = {
                "type": n["type"],
                "config": n.get("config", {}),
                "disabled": bool(n.get("disabled")),
                "wires": sorted(wires.get(n["id"], []), key=repr),
            }
    return out


def changes(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, int]:
    """How many nodes a deploy added, removed and changed (moving one is no change)."""
    a, b = _nodes(before or {}), _nodes(after)
    return {
        "added": sum(1 for k in b if k not in a),
        "removed": sum(1 for k in a if k not in b),
        "changed": sum(1 for k in b if k in a and a[k] != b[k]),
    }


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


class DeployHistory:
    def __init__(self, root: Path, keep: int = KEEP) -> None:
        self.root = root
        self.folder = root / "history"  # made at the first deploy: reading changes nothing
        self.keep = keep
        self._lock = threading.Lock()

    def _files(self) -> list[Path]:
        """Newest first."""
        if not self.folder.is_dir():
            return []
        return sorted((p for p in self.folder.glob("*.json") if ID_RE.match(p.stem)), key=lambda p: int(p.stem), reverse=True)

    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("flows"), dict) else None
        except (OSError, ValueError) as exc:
            log.warning("deploy history: %s not read (%s)", path.name, exc)
            return None

    def record(self, flows: dict[str, Any], by: str, rev: int, note: str = "") -> dict[str, Any] | None:
        """Keep a deploy's flows. None when they are the same as the last kept ones."""
        with self._lock:
            files = self._files()
            last = self._read(files[0]) if files else None
            nodes = sum(len(g.get("nodes", [])) for g in [*flows.get("tabs", []), *flows.get("subflows", [])])
            if (last is not None and _same(last["flows"], flows)) or (last is None and not nodes):
                return None  # the same as the last kept, or a first state with nothing in it to restore
            stamp = max(int(time.time() * 1000), int(files[0].stem) + 1 if files else 0)
            meta = {
                "id": str(stamp),
                "time": stamp / 1000,
                "by": by,
                "rev": rev,
                "note": note,
                "tabs": len(flows.get("tabs", [])),
                "nodes": nodes,
                "changes": changes(last["flows"] if last else None, flows) if last else None,
            }
            data_dir(self.root, "history")
            write_file(self.folder / f"{stamp}.json", json.dumps({"meta": meta, "flows": flows}, separators=(",", ":")), mode=0o600)
            for old in [self.folder / f"{stamp}.json", *files][self.keep :]:
                old.unlink(missing_ok=True)
            return meta

    def entries(self) -> list[dict[str, Any]]:
        """The kept deploys, newest first (their meta only)."""
        out = []
        for path in self._files():
            data = self._read(path)
            if data is not None and isinstance(data.get("meta"), dict):
                out.append(data["meta"])
        return out

    def get(self, entry_id: str) -> dict[str, Any] | None:
        if not ID_RE.match(entry_id):
            return None
        path = self.folder / f"{entry_id}.json"
        return self._read(path) if path.is_file() else None
