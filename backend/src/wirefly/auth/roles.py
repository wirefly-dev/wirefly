"""What each role may do.

- admin: everything.
- dashboard: the dashboard, and its widgets act on the flows (buttons, switches, sliders…).
- view: the dashboard, read only.

Both dashboard roles also manage their own account (password, two-factor, passkeys, sessions), but get no
access tokens. What they read is cut down on the server: the flows come back as their widget nodes only, and
the live connection carries the widgets' values, charts and statuses, not the debug log nor the messages on
the wires.
"""

from __future__ import annotations

import re
from typing import Any

ROLES = ("admin", "dashboard", "view")
LABELS = {"admin": "Admin", "dashboard": "Dashboard", "view": "Dashboard, read only"}

# (method, path) a dashboard account may use: reads first
_READ = re.compile(r"^/api/(info|node-types|flows|dashboard|html-widgets(/.+)?|widgets/[^/]+/image|metrics|ws)$")
# its own account, but its access tokens
_ACCOUNT = re.compile(r"^/api/account(/(?!tokens(/|$)).*)?$")
# the widgets' own actions: a click, a slider, a file, an HTML widget's send and set
_ACT = re.compile(r"^/api/widgets/[^/]+(/state|/file)?$")

# live events a dashboard account gets; those naming a node, only for widget nodes
_EVENTS = {"value", "series", "point", "status", "dashboard", "widget-file", "deployed", "catalog", "toast", "notified"}
_NODE_EVENTS = {"value", "series", "point", "status"}


def check_role(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"no role {role!r}: {', '.join(ROLES)}")
    return role


def allowed(role: str, method: str, path: str) -> bool:
    """May an account of this role make this request (an HTTP method, or "WS" for the live connection)?"""
    if role == "admin":
        return True
    if _ACCOUNT.match(path):
        return True
    if method in ("GET", "HEAD", "WS") and _READ.match(path):
        return True
    return role == "dashboard" and method == "POST" and bool(_ACT.match(path))


def visible(event: dict[str, Any], widgets: set[str]) -> dict[str, Any] | None:
    """The live event as a dashboard account sees it (None: not at all)."""
    t = event.get("t")
    if t == "batch":
        events = [e for e in (visible(x, widgets) for x in event.get("events", [])) if e is not None]
        return {"t": "batch", "events": events} if events else None
    if t == "snapshot":
        return {
            **event,
            "statuses": {k: v for k, v in event.get("statuses", {}).items() if k in widgets},
            "values": {k: v for k, v in event.get("values", {}).items() if k in widgets},
            "series": {k: v for k, v in event.get("series", {}).items() if k in widgets},
            "log": [],
        }
    if t not in _EVENTS:
        return None
    if t == "toast" and event.get("admins"):
        return None
    if t in _NODE_EVENTS and event.get("node") not in widgets:
        return None
    return event
