"""The AI's changes to its own tabs: applied on top of what is deployed, recorded, and undoable.

A change is built from the deployed flows (never from an editor's unsaved edits), only the AI tab is
replaced, and the result goes through the same deploy path as the editor's. Each change is kept in an
in-memory history so that the editor can undo it, as long as the tab has not changed since.

The node shape exchanged with the AI is the project file's: `{"id", "type", "x"?, "y"?, "config"?,
"wires"?: [[ids per output]], "uses"?: {slot: server node id}, "env_from"?: [Env node ids]}`.
"""

from __future__ import annotations

import asyncio
import copy
import json
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..events import EventBus
from ..runtime import ENV_SLOT
from ..server import ApiEdge, ApiFlows, ApiNode, ApiSubflow, ApiTab

MAX_HISTORY = 50
COLUMN_WIDTH = 250  # x of a column = COLUMN_WIDTH * column
ROW_HEIGHT = 100  # y of a row = ROW_HEIGHT * row
NODE_KEYS = frozenset({"id", "type", "x", "y", "config", "wires", "uses", "env_from"})


class AiError(ValueError):
    """A change the AI asked for is refused. The message is written for the AI: what is wrong and how to fix it."""


class AiConflict(Exception):
    """An undo that would overwrite what was done since the change. The message is shown to the user."""


@dataclass
class ChangeResult:
    tab_id: str
    change_id: str
    rev: int
    errors: dict[str, str]  # deploy errors per node id
    field_errors: dict[str, list[dict]]  # config errors per node id, as PUT /api/flows returns them


@dataclass
class _Change:
    id: str
    time: float
    tab_id: str
    label: str
    before: ApiTab | None  # the tab as it was (None: the AI created it)
    after: ApiTab | None  # the tab as the change left it (None: the AI deleted it)


class AiWorkspace:
    def __init__(
        self,
        current: Callable[[], ApiFlows],
        apply: Callable[[ApiFlows], Awaitable[dict[str, Any]]],
        bus: EventBus,
        lock: asyncio.Lock | None = None,
    ) -> None:
        """`apply` deploys with `lock` held by the caller. Pass the server's deploy lock: each change is then
        read from what is deployed and applied in one go, and no editor deploy can slip in between."""
        self._current = current
        self._apply = apply
        self._bus = bus
        self._history: list[_Change] = []
        self._lock = lock or asyncio.Lock()

    async def create(self, label: str, nodes: list[dict[str, Any]]) -> ChangeResult:
        async with self._lock:
            flows = self._current()
            tab_id = _new_tab_id(flows)
            tab = to_api_tab(tab_id, label, nodes)
            _check_ids(flows, tab, replacing=None)
            return await self._change(flows, tab_id, label, before=None, after=tab, action="created")

    async def update(self, tab_id: str, nodes: list[dict[str, Any]], label: str | None = None) -> ChangeResult:
        async with self._lock:
            flows = self._current()
            before = _ai_tab(flows, tab_id)
            new_label = before.label if label is None else label
            tab = to_api_tab(tab_id, new_label, nodes)
            _check_ids(flows, tab, replacing=tab_id)
            return await self._change(flows, tab_id, new_label, before=before, after=tab, action="updated")

    async def delete(self, tab_id: str) -> ChangeResult:
        async with self._lock:
            flows = self._current()
            before = _ai_tab(flows, tab_id)
            return await self._change(flows, tab_id, before.label, before=before, after=None, action="deleted")

    async def undo(self, change_id: str) -> int:
        """Put back the tab as it was before the change. Returns the new rev.

        KeyError: no such change (unknown, or older than the history). AiConflict: the change is not the
        latest of its tab, or the tab is no longer an AI tab, or it changed since the change.
        """
        async with self._lock:
            idx = next((i for i, c in enumerate(self._history) if c.id == change_id), None)
            if idx is None:
                raise KeyError(change_id)
            change = self._history[idx]
            if any(c.tab_id == change.tab_id for c in self._history[idx + 1 :]):
                raise AiConflict(
                    f'"{change.label}" is not the latest change of its tab: undo the later changes first'
                )
            flows = self._current()
            now = next((t for t in flows.tabs if t.id == change.tab_id), None)
            if change.after is None:  # undoing a delete: the tab must not be back
                if now is not None:
                    raise AiConflict(f'"{change.label}" was deleted by this change, but its tab exists again')
            elif now is None:
                raise AiConflict(f'"{change.label}" was deleted since: nothing to undo')
            elif now.owner != "ai":
                raise AiConflict(f'"{now.label}" is no longer an AI tab (Keep as my flow): not undone')
            elif _content(now) != _content(change.after):
                raise AiConflict(f'"{now.label}" was changed since: not undone, so your edits are kept')

            tabs = _with_tab(flows.tabs, change.tab_id, change.before)
            res = await self._apply(_flows(tabs, flows.subflows))
            del self._history[idx]  # undone: the change before it becomes the one to undo
            if change.before is None:
                action = "deleted"
            elif change.after is None:
                action = "created"
            else:
                action = "updated"
            label = change.before.label if change.before is not None else change.label
            # undo: true, so editors reload without offering to undo the undo
            self._bus.emit(
                {"t": "ai-change", "id": change.id, "tab": change.tab_id, "label": label, "action": action, "undo": True}
            )
            return int(res["rev"])

    def ai_tab(self, tab_id: str) -> ApiTab:
        return _ai_tab(self._current(), tab_id)

    async def _change(
        self,
        flows: ApiFlows,
        tab_id: str,
        label: str,
        *,
        before: ApiTab | None,
        after: ApiTab | None,
        action: str,
    ) -> ChangeResult:
        tabs = _with_tab(flows.tabs, tab_id, after)
        res = await self._apply(_flows(tabs, flows.subflows))
        change = _Change(
            id=secrets.token_hex(6),
            time=time.time(),
            tab_id=tab_id,
            label=label,
            before=before,
            after=after,
        )
        self._history.append(change)
        del self._history[:-MAX_HISTORY]
        self._bus.emit({"t": "ai-change", "id": change.id, "tab": tab_id, "label": label, "action": action, "undo": False})
        return ChangeResult(
            tab_id=tab_id,
            change_id=change.id,
            rev=int(res["rev"]),
            errors=res["errors"],
            field_errors=res["field_errors"],
        )


# ------------------------------------------------------------------ conversion


def to_api_tab(tab_id: str, label: str, nodes: list[dict[str, Any]]) -> ApiTab:
    """A tab from the AI's file-shaped nodes: owner "ai", missing positions laid out."""
    items = _check_nodes(nodes)
    layout(items)
    api_nodes: list[ApiNode] = []
    edges: list[ApiEdge] = []
    for n in items:
        nid = n["id"]
        try:
            api_nodes.append(
                ApiNode(id=nid, type=n["type"], x=n["x"], y=n["y"], config=n.get("config") or {}),
            )
            for i, targets in enumerate(n.get("wires") or []):
                edges += [ApiEdge(source=nid, output=i, target=t) for t in targets]
            for slot, src in (n.get("uses") or {}).items():
                edges.append(ApiEdge(source=src, target=nid, service=slot))
            for src in n.get("env_from") or []:
                edges.append(ApiEdge(source=src, target=nid, service=ENV_SLOT))
        except ValidationError as exc:
            raise AiError(f'node "{nid}": {_explain(exc)}') from None
    try:
        return ApiTab(id=tab_id, label=label, owner="ai", nodes=api_nodes, edges=edges)
    except ValidationError as exc:
        raise AiError(f'flow "{label}": {_explain(exc)}') from None


def from_api_tab(tab: ApiTab) -> list[dict[str, Any]]:
    """An ApiTab in the file shape the AI reads and writes."""
    outs: dict[str, dict[int, list[str]]] = {}
    uses: dict[str, dict[str, str]] = {}
    env_from: dict[str, list[str]] = {}
    for e in tab.edges:
        if e.service == ENV_SLOT:
            env_from.setdefault(e.target, []).append(e.source)
        elif e.service:
            uses.setdefault(e.target, {})[e.service] = e.source
        else:
            outs.setdefault(e.source, {}).setdefault(e.output, []).append(e.target)
    out: list[dict[str, Any]] = []
    for n in tab.nodes:
        d: dict[str, Any] = {"id": n.id, "type": n.type, "x": n.x, "y": n.y, "config": n.config}
        by_output = outs.get(n.id)
        if by_output:
            d["wires"] = [by_output.get(i, []) for i in range(max(by_output) + 1)]
        if n.id in uses:
            d["uses"] = uses[n.id]
        if n.id in env_from:
            d["env_from"] = env_from[n.id]
        out.append(d)
    return out


def layout(nodes: list[dict[str, Any]]) -> None:
    """Fill the missing x and y of the nodes in place.

    The column of a node is its longest wire distance from a node with no incoming wire; nodes on a
    cycle keep the column of their first visit. The row is the node's place among the column's nodes.
    Positions that are given are kept.
    """
    ids = [n["id"] for n in nodes]
    succ: dict[str, list[str]] = {i: [] for i in ids}
    indeg = dict.fromkeys(ids, 0)
    for n in nodes:
        for targets in n.get("wires") or []:
            for t in targets:
                if t in succ:
                    succ[n["id"]].append(t)
                    indeg[t] += 1
    col = dict.fromkeys(ids, 0)
    done: set[str] = set()

    def run(queue: deque[str]) -> None:
        while queue:
            u = queue.popleft()
            if u in done:
                continue
            done.add(u)
            for v in succ[u]:
                if v not in done:
                    col[v] = max(col[v], col[u] + 1)
                indeg[v] -= 1
                if indeg[v] == 0 and v not in done:
                    queue.append(v)

    run(deque(i for i in ids if indeg[i] == 0))
    for i in ids:  # what is left is on a cycle (or downstream of one)
        if i not in done:
            run(deque([i]))

    rows: dict[int, int] = {}
    for n in nodes:
        c = col[n["id"]]
        row = rows.get(c, 0)
        rows[c] = row + 1
        if n.get("x") is None:
            n["x"] = COLUMN_WIDTH * c
        if n.get("y") is None:
            n["y"] = ROW_HEIGHT * row


# ------------------------------------------------------------------- helpers


def _check_nodes(nodes: Any) -> list[dict[str, Any]]:
    """Shape, unique ids, and wires/uses that stay inside the list. Returns copies."""
    if not isinstance(nodes, list):
        raise AiError("nodes must be a list of node objects")
    items: list[dict[str, Any]] = []
    for n in nodes:
        if not isinstance(n, dict):
            raise AiError(f"each node must be an object with id and type, got {n!r}"[:300])
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            raise AiError(f"every node needs an id (a non-empty string): {n!r}"[:300])
        unknown = sorted(set(n) - NODE_KEYS)
        if unknown:
            raise AiError(
                f'node "{nid}": unknown field {", ".join(unknown)}: a node has '
                "id, type, x, y, config, wires, uses, env_from"
            )
        items.append(copy.deepcopy(n))

    ids = [n["id"] for n in items]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise AiError(f'node id "{dupes[0]}" is used twice in this flow: give each node its own id')
    known = set(ids)
    for n in items:
        nid = n["id"]
        wires = n.get("wires") or []
        if not isinstance(wires, list) or not all(
            isinstance(o, list) and all(isinstance(t, str) for t in o) for o in wires
        ):
            raise AiError(f'node "{nid}": wires must be one list of target ids per output, e.g. [["b"]]')
        for t in (t for o in wires for t in o):
            if t not in known:
                raise AiError(
                    f'node "{nid}" is wired to "{t}", which is not a node of this flow: '
                    "wires only connect nodes of the same flow"
                )
        uses = n.get("uses") or {}
        if not isinstance(uses, dict) or not all(isinstance(v, str) for v in uses.values()):
            raise AiError(f'node "{nid}": uses must map each service slot to a node id, e.g. {{"broker": "srv"}}')
        for slot, src in uses.items():
            if src not in known:
                raise AiError(
                    f'node "{nid}": uses "{slot}" points to "{src}", which is not a node of this flow. '
                    "A server of another flow is reached through a server-ref node: add one to this flow "
                    f'with config {{"server": "{src}"}} and point uses at it'
                )
        env_from = n.get("env_from") or []
        if not isinstance(env_from, list) or not all(isinstance(v, str) for v in env_from):
            raise AiError(f'node "{nid}": env_from must be a list of Env node ids, e.g. ["vars"]')
        for src in env_from:
            if src not in known:
                raise AiError(
                    f'node "{nid}": env_from points to "{src}", which is not a node of this flow. '
                    "An Env node of another flow is reached through a server-ref node: add one to this flow "
                    f'with config {{"server": "{src}"}} and point env_from at it'
                )
    return items


def _check_ids(flows: ApiFlows, tab: ApiTab, replacing: str | None) -> None:
    """Node ids must not be used by another tab or subflow (the tab being replaced may keep its own)."""
    owner: dict[str, str] = {}
    for t in flows.tabs:
        if t.id != replacing:
            for n in t.nodes:
                owner[n.id] = f'tab "{t.label}"'
    for s in flows.subflows:
        for n in s.nodes:
            owner[n.id] = f'subflow "{s.label}"'
    for n in tab.nodes:
        where = owner.get(n.id)
        if where:
            raise AiError(f'node id "{n.id}" is already used in {where}: pick another id')


def _new_tab_id(flows: ApiFlows) -> str:
    taken = {t.id for t in flows.tabs} | {s.id for s in flows.subflows}
    while True:
        candidate = f"ai-{secrets.token_hex(4)}"
        if candidate not in taken:
            return candidate


def _ai_tab(flows: ApiFlows, tab_id: str) -> ApiTab:
    for t in flows.tabs:
        if t.id == tab_id:
            if t.owner != "ai":
                raise AiError(
                    f'tab "{t.label}" ({tab_id}) is not an AI tab: the AI can only change its own tabs'
                )
            return t
    raise AiError(f'no flow tab with id "{tab_id}"')


def _with_tab(tabs: list[ApiTab], tab_id: str, tab: ApiTab | None) -> list[ApiTab]:
    """The tabs with `tab_id` removed (tab None), replaced in place, or appended when it is not there."""
    if tab is None:
        return [t for t in tabs if t.id != tab_id]
    if any(t.id == tab_id for t in tabs):
        return [tab if t.id == tab_id else t for t in tabs]
    return [*tabs, tab]


def _flows(tabs: list[ApiTab], subflows: list[ApiSubflow]) -> ApiFlows:
    try:
        return ApiFlows(tabs=tabs, subflows=subflows)
    except ValidationError as exc:
        raise AiError(f"the flows would not be valid: {_explain(exc)}") from None


def _content(tab: ApiTab) -> str:
    """What a tab holds, ignoring positions and label: nodes (type, config) and edges."""
    nodes = sorted(({"id": n.id, "type": n.type, "config": n.config} for n in tab.nodes), key=lambda d: d["id"])
    edges = sorted((e.model_dump() for e in tab.edges), key=lambda d: json.dumps(d, sort_keys=True))
    return json.dumps({"nodes": nodes, "edges": edges}, sort_keys=True, default=str)


def _explain(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        msg = str(err["msg"]).removeprefix("Value error, ")
        parts.append(f"{where}: {msg}" if where else msg)
    return "; ".join(parts)


def mask_secrets(nodes: list[dict[str, Any]], registry: Any) -> list[dict[str, Any]]:
    """The user's nodes without their secrets: passwords and secret Env variables read as "".

    The AI reads the user's tabs but never writes them, so nothing masked here is ever saved back.
    """
    out = []
    for n in nodes:
        config = dict(n.get("config") or {})
        cls = registry.get(n.get("type")) if registry else None
        props = cls.Config.model_json_schema().get("properties", {}) if cls else {}
        for key, prop in props.items():
            if prop.get("format") == "password" and config.get(key):
                config[key] = ""
        if n.get("type") == "env" and isinstance(config.get("vars"), list):
            config["vars"] = [
                {**r, "value": ""} if isinstance(r, dict) and r.get("secret") else r for r in config["vars"]
            ]
        out.append({**n, "config": config})
    return out
