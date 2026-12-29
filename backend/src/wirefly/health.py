"""Health of the flows: per node, its last message in and out, and its errors.

Kept in memory, since Wirefly started. The errors can be cleared once read; the counters of /api/metrics are not touched.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .runtime import Runtime

MAX_TEXT = 500


class Health:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.received: dict[str, float] = {}  # node id -> time of its last message in
        self.sent: dict[str, float] = {}
        self.errors: dict[str, dict[str, Any]] = {}

    def failed(self, node_id: str, text: str) -> None:
        now = time.time()
        error = self.errors.setdefault(node_id, {"count": 0, "first": now})
        error.update(count=error["count"] + 1, last=now, text=text[:MAX_TEXT])

    def report(self) -> dict[str, Any]:
        """Every deployed node, `now` being this server's clock."""
        nodes = {}
        for id, d in self.rt.defs.items():
            node = self.rt.nodes.get(id)
            nodes[id] = {
                "name": node.name if node else str(d.config.get("name") or d.type),
                "type": d.type,
                "running": node is not None,
                "received": self.received.get(id),
                "sent": self.sent.get(id),
                "error": self.errors.get(id),
                "status": self.rt.statuses.get(id),
            }
        return {"now": time.time(), "since": self.rt.started, "nodes": nodes}
