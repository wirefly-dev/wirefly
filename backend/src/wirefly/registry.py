"""Node type registry: built-in nodes + plugins discovered via entry points.

A plugin is a pip package declaring, in its pyproject.toml:

    [project.entry-points."wirefly.nodes"]
    my_plugin = "my_plugin"          # a module exposing NODES = [MyNode, ...]
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from importlib import metadata
from types import ModuleType
from typing import Any

from .node import Node

log = logging.getLogger("wirefly.registry")
ENTRY_POINT_GROUP = "wirefly.nodes"


class Registry:
    def __init__(self) -> None:
        self._types: dict[str, type[Node]] = {}
        self._sources: dict[str, str] = {}  # type -> "builtin" | "plugin" | "project" | "pack" | "subflow"
        self._packs: dict[str, str] = {}  # type -> pack name, for the nodes of a git pack

    def register(self, cls: type[Node], source: str = "builtin", pack: str | None = None) -> None:
        if not cls.type:
            raise ValueError(f"{cls.__name__} has no `type`")
        if cls.type in self._types and self._types[cls.type] is not cls:
            log.warning("node type %r redefined by %s", cls.type, cls.__module__)
        self._types[cls.type] = cls
        self._sources[cls.type] = source
        if pack is not None:
            self._packs[cls.type] = pack
        else:
            self._packs.pop(cls.type, None)

    def unregister(self, type_: str) -> None:
        self._types.pop(type_, None)
        self._sources.pop(type_, None)
        self._packs.pop(type_, None)

    def source(self, type_: str) -> str | None:
        return self._sources.get(type_)

    def pack(self, type_: str) -> str | None:
        """The pack a node type comes from, or None."""
        return self._packs.get(type_)

    def register_all(self, classes: Iterable[type[Node]], source: str = "builtin") -> None:
        for cls in classes:
            self.register(cls, source)

    def get(self, type_: str) -> type[Node] | None:
        return self._types.get(type_)

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for t, cls in self._types.items():
            entry = {**cls.describe(), "source": self._sources.get(t, "builtin")}
            if t in self._packs:
                entry["pack"] = self._packs[t]
            out.append(entry)
        return out

    def __contains__(self, type_: str) -> bool:
        return type_ in self._types

    def load_entry_points(self) -> None:
        for ep in metadata.entry_points(group=ENTRY_POINT_GROUP):
            if ep.value == "wirefly.nodes":
                continue  # built-ins are registered by default_registry()
            try:
                self.register_all(_classes_from(ep.load()), "plugin")
                log.info("loaded nodes from %s", ep.value)
            except Exception:  # noqa: BLE001 - a broken plugin must not kill the runtime
                log.exception("failed to load node plugin %s", ep.value)


def _classes_from(obj: Any) -> list[type[Node]]:
    if isinstance(obj, ModuleType):
        if hasattr(obj, "load"):
            return list(obj.load())
        return list(getattr(obj, "NODES", []))
    if callable(obj) and not isinstance(obj, type):
        return list(obj())
    return list(obj)


def default_registry() -> Registry:
    from . import nodes

    from .subflows import PORT_NODES

    reg = Registry()
    reg.register_all(nodes.load())
    reg.register_all(PORT_NODES)
    reg.load_entry_points()  # third-party plugins (and core again, harmlessly)
    return reg
