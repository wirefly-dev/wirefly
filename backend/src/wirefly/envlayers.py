"""Env nodes' variables, layered from the widest scope to the narrowest, for the subflow expansion.

Widest first: process environment (the fallback of `expand_env`) < Pages (all tabs) < Pages (listed)
< This page < Their flow < Wired nodes; inside a subflow instance, the instance's env < the subflow's own
Env layers < the instance's parameters. A narrower layer overrides a wider one; two Env nodes of the same
layer giving one node the same name is a conflict, reported on that node.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .registry import Registry
from .runtime import SERVER_REF, NodeDef, expand_env

ENV = "env"
LINK_TYPES = frozenset({"link-in", "link-out", "link-call"})


@dataclass
class Vars:
    """Variables seen at one point, and the names two Env nodes of one layer disagree on."""

    values: dict[str, str] = field(default_factory=dict)
    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)  # name -> Env node ids, sorted

    def over(self, values: dict[str, str]) -> Vars:
        """These values on top (subflow parameters): they win, and clear any conflict on their names."""
        return Vars({**self.values, **values}, {k: v for k, v in self.conflicts.items() if k not in values})

    def error(self) -> str | None:
        if not self.conflicts:
            return None
        name = min(self.conflicts)
        a, b = self.conflicts[name][:2]
        return f"variable {name} is set by two Env nodes ({a}, {b})"


def scope_of(n: NodeDef) -> str:
    return str(n.config.get("scope") or "page")


def variables(n: NodeDef) -> dict[str, str]:
    out: dict[str, str] = {}
    for row in n.config.get("vars") or []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]:
            out[row["name"]] = str(row.get("value", ""))
    return out


def without_secrets(e: NodeDef) -> NodeDef:
    """An Env node as an AI tab sees a user's one: its secret variables left out."""
    rows = [r for r in e.config.get("vars") or [] if not (isinstance(r, dict) and r.get("secret"))]
    return NodeDef(id=e.id, type=e.type, flow_id=e.flow_id, config={**e.config, "vars": rows})


def layer(base: Vars, envs: Iterable[NodeDef], extra: dict[str, str] | None = None) -> Vars:
    """`base` with one layer of Env nodes on top; values expand `${…}` against `base` (+ `extra`)."""
    found: dict[str, dict[str, str]] = {}  # name -> {env id: value}
    against = {**base.values, **(extra or {})}
    seen: set[str] = set()
    for e in sorted(envs, key=lambda n: n.id):
        if e.id in seen:
            continue
        seen.add(e.id)
        for name, value in variables(e).items():
            found.setdefault(name, {})[e.id] = expand_env(value, against)
    out = Vars(dict(base.values), dict(base.conflicts))
    for name, by_env in found.items():
        if len(by_env) > 1:
            out.conflicts[name] = tuple(sorted(by_env))
            out.values.pop(name, None)
        else:
            out.values[name] = next(iter(by_env.values()))
            out.conflicts.pop(name, None)
    return out


def tab_vars(flows: list[Any]) -> dict[str, Vars]:
    """tab id -> Pages (all) < Pages (listed) < This page. An AI tab's Env nodes reach only AI tabs."""
    pages = [(f, n) for f in flows for n in f.nodes if n.type == ENV and scope_of(n) == "pages"]
    out: dict[str, Vars] = {}
    for f in flows:
        reach = [
            without_secrets(n) if f.owner == "ai" and src.owner != "ai" else n  # the user's secrets stay theirs
            for src, n in pages
            if src.owner != "ai" or f.owner == "ai"
        ]
        everywhere = [n for n in reach if not n.config.get("pages")]
        listed = [n for n in reach if f.id in (n.config.get("pages") or [])]
        page = [n for n in f.nodes if n.type == ENV and scope_of(n) == "page"]
        out[f.id] = layer(layer(layer(Vars(), everywhere), listed), page)
    return out


def is_server(type_: str, registry: Registry | None) -> bool:
    if type_ in (ENV, SERVER_REF):
        return True
    from .node import Server

    cls = registry.get(type_) if registry else None
    return cls is not None and issubclass(cls, Server)


def groups(nodes: dict[str, NodeDef], registry: Registry | None) -> dict[str, frozenset[str]]:
    """local id -> its group: the nodes connected to it by message wires, in either direction.

    Link nodes join no group (they link tabs), nor do servers (shared by several groups).
    """
    member = {i for i, n in nodes.items() if n.type not in LINK_TYPES and not is_server(n.type, registry)}
    adj: dict[str, set[str]] = {i: set() for i in member}
    for i in member:
        for out in nodes[i].wires:
            for t in out:
                if t in member:
                    adj[i].add(t)
                    adj[t].add(i)
    result: dict[str, frozenset[str]] = {}
    for start in member:
        if start in result:
            continue
        comp, todo = {start}, [start]
        while todo:
            for nxt in adj[todo.pop()] - comp:
                comp.add(nxt)
                todo.append(nxt)
        frozen = frozenset(comp)
        for i in comp:
            result[i] = frozen
    return result


def linked_envs(
    ids: Iterable[str],
    scope: str,
    local: Callable[[str], NodeDef | None],
    top: Callable[[str], NodeDef | None],
    allowed: Callable[[NodeDef], bool],
) -> list[NodeDef]:
    """The Env nodes of `scope` among `ids` (env_from entries).

    An id names a node of the same graph (`local`); only a shortcut leads to another tab (`top`), and
    `allowed` drops what the linking tab may not use (an AI tab's Env from a user tab).
    """
    out = []
    for eid in ids:
        d = local(eid)
        for _ in range(8):  # a chain of shortcuts, cut short if it loops
            if d is None or d.type != SERVER_REF:
                break
            d = top(str(d.config.get("server") or ""))
        if d is not None and d.type == ENV and scope_of(d) == scope and allowed(d):
            out.append(d)
    return out
