"""Context stores: key/value state kept by nodes, per node, per flow tab and for the whole runtime.

Every store is written to `<project>/context/context.json` (kept out of git), so the values survive a
restart of Wirefly. Writes are grouped: at most one per second, and one when Wirefly stops. A value that is
not JSON (a socket, an object…) stays in memory but is not written; it is gone after a restart.

A node's context is kept when the node is redeployed, and dropped when the node is removed; a flow's
context, when its tab is removed.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger("wirefly.context")

Scope = Literal["global", "flow", "node"]
SCOPES: tuple[Scope, ...] = ("global", "flow", "node")
FOLDER = "context"  # in the project, kept out of git
FILE_NAME = "context.json"
SAVE_DELAY = 1.0  # seconds: changes in this window are written (and announced) together


class Context:
    """Key/value store scoped to a node, a flow or the whole runtime."""

    def __init__(self, on_change: Callable[[], None] | None = None) -> None:
        self._data: dict[str, Any] = {}
        self._on_change = on_change

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._changed()

    def delete(self, key: str) -> None:
        if self._data.pop(key, _MISSING) is not _MISSING:
            self._changed()

    def keys(self) -> list[str]:
        return list(self._data)

    def clear(self) -> None:
        if self._data:
            self._data.clear()
            self._changed()

    def items(self) -> dict[str, Any]:
        """A shallow copy of every key and its value."""
        return dict(self._data)


_MISSING = object()


def storable(value: Any) -> bool:
    """Can this value be written to the JSON file and read back as is (no NaN, no tuple-turned-list surprise
    aside)?"""
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False
    return True


class ContextStores:
    """Every context of a runtime: the global one, one per flow (or subflow instance), one per node."""

    def __init__(self, emit: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._emit = emit
        self.root: Path | None = None  # the project, set by open(): without one, the contexts live in memory only
        self.path: Path | None = None
        self.global_ = Context(lambda: self._touch("global", ""))
        self.flows: dict[str, Context] = {}
        self.nodes: dict[str, Context] = {}
        self._dirty: set[tuple[Scope, str]] = set()
        self._timer: asyncio.TimerHandle | None = None
        self._skipped: set[tuple[Scope, str, str]] = set()  # values already reported as not written

    # ------------------------------------------------------------------ access

    def flow(self, flow_id: str) -> Context:
        ctx = self.flows.get(flow_id)
        if ctx is None:
            ctx = self.flows[flow_id] = Context(lambda: self._touch("flow", flow_id))
        return ctx

    def node(self, node_id: str) -> Context:
        ctx = self.nodes.get(node_id)
        if ctx is None:
            ctx = self.nodes[node_id] = Context(lambda: self._touch("node", node_id))
        return ctx

    def get(self, scope: Scope, id: str = "") -> Context:
        if scope == "global":
            return self.global_
        return self.flow(id) if scope == "flow" else self.node(id)

    def prune(self, flows: Iterable[str], nodes: Iterable[str]) -> None:
        """Drop the contexts of flows and nodes that are gone (after a deploy)."""
        keep_flows, keep_nodes = set(flows), set(nodes)
        gone = [("flow", f) for f in self.flows if f not in keep_flows] + [("node", n) for n in self.nodes if n not in keep_nodes]
        for scope, cid in gone:
            store = self.flows if scope == "flow" else self.nodes
            if store.pop(cid)._data:  # an empty context was never written: nothing changes on disk
                self._touch(scope, cid)  # type: ignore[arg-type]

    # ------------------------------------------------------------- persistence

    def open(self, root: Path) -> None:
        """Read the contexts written in the project `root` and keep writing them there."""
        self.root = root
        self.path = root / FOLDER / FILE_NAME
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            log.warning("context file %s unreadable, starting empty: %s", self.path, exc)
            return
        if not isinstance(data, dict):
            log.warning("context file %s is not an object, starting empty", self.path)
            return
        self.global_._data.update(_mapping(data.get("global")))
        for scope, store in (("flow", self.flows), ("node", self.nodes)):
            for cid, values in _mapping(data.get(scope + "s")).items():
                ctx = self.get(scope, cid)  # type: ignore[arg-type]
                ctx._data.update(_mapping(values))

    def _touch(self, scope: Scope, cid: str) -> None:
        self._dirty.add((scope, cid))
        if self._timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # set outside the event loop (a test, a thread): written at the next flush
            return
        self._timer = loop.call_later(SAVE_DELAY, self.flush)

    def flush(self) -> None:
        """Write the contexts now and announce what changed."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._dirty:
            return
        dirty, self._dirty = self._dirty, set()
        if self.path is not None:
            self._write()
        if self._emit is not None:
            for scope, cid in sorted(dirty):
                self._emit({"t": "context", "scope": scope, "id": cid})

    def _write(self) -> None:
        from .project import data_dir, write_file

        assert self.path is not None and self.root is not None
        data = {
            "global": self._storable("global", "", self.global_),
            "flows": {f: v for f, ctx in self.flows.items() if (v := self._storable("flow", f, ctx))},
            "nodes": {n: v for n, ctx in self.nodes.items() if (v := self._storable("node", n, ctx))},
        }
        try:
            data_dir(self.root, FOLDER)  # created, and added to the project's .gitignore
            text = json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False)
            try:
                text.encode("utf-8")
            except UnicodeEncodeError:  # a lone surrogate: kept as an escape
                text = json.dumps(data, ensure_ascii=True, indent=1, allow_nan=False)
            write_file(self.path, text)
        except OSError as exc:
            log.warning("cannot write the context file %s: %s", self.path, exc)

    def _storable(self, scope: Scope, cid: str, ctx: Context) -> dict[str, Any]:
        out = {}
        for key, value in ctx._data.items():
            if isinstance(key, str) and storable(value):
                out[key] = value
            elif (scope, cid, key) not in self._skipped:
                self._skipped.add((scope, cid, key))
                where = "global" if scope == "global" else f"{scope} {cid}"
                what = f"holds a {type(value).__name__}, not JSON" if isinstance(key, str) else "is not a text key"
                log.warning("context %s: %r %s: kept in memory only, lost at the next restart", where, key, what)
        return out


def _mapping(value: Any) -> dict[str, Any]:
    return {str(k): v for k, v in value.items()} if isinstance(value, dict) else {}



EDIT_LIMIT = 256 * 1024  # characters of JSON: a bigger value is shown cut down, and not editable


def context_rows(ctx: Context) -> list[dict[str, Any]]:
    """The keys of a context as the editor shows them, sorted. `stored`: written to disk (JSON); `editable`:
    the value shown is the value itself (not cut down, no tuple shown as a list…), so saving it back loses
    nothing."""
    from .events import sanitize

    rows = []
    for key, value in ctx._data.items():
        is_stored = isinstance(key, str) and storable(value)
        shown = sanitize(value)
        editable = is_stored and shown == value and len(json.dumps(value)) <= EDIT_LIMIT
        rows.append({"key": str(key), "value": value if editable else shown, "stored": is_stored, "editable": editable})
    return sorted(rows, key=lambda r: r["key"])
