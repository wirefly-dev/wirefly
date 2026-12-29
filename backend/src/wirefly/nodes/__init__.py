"""Built-in nodes."""

from __future__ import annotations

import importlib
import logging

from ..node import Node

log = logging.getLogger("wirefly.nodes")

_MODULES = ["common", "link", "function", "template", "logic", "mqtt", "http", "websocket", "ping", "parser", "csvparse", "html", "sequence", "sort", "batch", "dashboard", "widgets", "storage", "execute", "watch", "servers", "env", "notify", "assertion", "metric", "silence"]


def load() -> list[type[Node]]:
    """Import every built-in node module and return their node classes."""
    classes: list[type[Node]] = []
    for name in _MODULES:
        try:
            mod = importlib.import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"{__name__}.{name}":
                log.debug("built-in node module %s not available", name)
                continue
            raise
        classes.extend(getattr(mod, "NODES", []))
    return classes
