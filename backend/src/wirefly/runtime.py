"""The flow runtime: instantiates nodes, routes messages, deploys changes."""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
import time
import traceback
from collections import deque
from collections.abc import Callable
from pathlib import Path
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .events import WIDGET_MAX_ITEMS, EventBus, sanitize
from .fields import FieldError, validate_config
from .context import Context, ContextStores
from .node import NODE_FAILURES, Msg, Node, new_msgid
from .registry import Registry

if TYPE_CHECKING:
    from .subflows import SubflowDef

log = logging.getLogger("wirefly.runtime")

DEBUG_BUFFER = 500
SERVER_REF = "server-ref"  # a shortcut to a server of another tab
ENV_SLOT = "env"  # the service slot of the wires from an Env node (any number per node)
STATUS_COLORS = ("green", "blue", "yellow", "red", "grey")
MAX_STATUS = 300


def _short(value: Any, limit: int = MAX_STATUS) -> str:
    """Any value as a short text (statuses and toasts come from node code)."""
    if isinstance(value, bytes | bytearray):
        value = bytes(value).decode("utf-8", errors="replace")
    try:
        text = value if isinstance(value, str) else str(value)
    except Exception:  # noqa: BLE001 - a broken __str__, an int too large to print…
        text = f"<{type(value).__name__}>"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _is_link_entry(entry: Any) -> bool:
    """One step of msg._linkSource: {"node": <link call id>, "id": <pending call id>}."""
    return isinstance(entry, dict) and isinstance(entry.get("node"), str) and isinstance(entry.get("id"), str)


def _config_summary(errors: list[FieldError]) -> str:
    """The first config error as "<field>: <message>" (just the message if no field), plus " (+N more)"."""
    first = errors[0]
    text = f"{first['field']}: {first['message']}" if first["field"] else first["message"]
    return f"{text} (+{len(errors) - 1} more)" if len(errors) > 1 else text


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value: Any, env: dict[str, str] | None = None) -> Any:
    """Replace ${VAR} / ${VAR:-default} in config strings with environment variables.

    `env` (subflow parameters) takes precedence over the process environment.
    Applied when a node starts, never to what is saved: the project keeps the placeholder.
    A value that is exactly one reference to a number stays a string — Pydantic coerces it.
    """
    if isinstance(value, str):

        def sub(m: re.Match[str]) -> str:
            name = m.group(1)
            if env and name in env:
                return env[name]
            return os.environ.get(name, m.group(2) or "")

        return _ENV_REF.sub(sub, value)
    if isinstance(value, dict):
        return {k: expand_env(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v, env) for v in value]
    return value


@dataclass
class NodeDef:
    id: str
    type: str
    flow_id: str
    config: dict[str, Any] = field(default_factory=dict)
    position: tuple[float, float] = (0.0, 0.0)
    wires: list[list[str]] = field(default_factory=list)
    env: dict[str, str] | None = None  # subflow parameters seen by the node as ${name}
    uses: dict[str, str] = field(default_factory=dict)  # service slot -> server node id (service wires)
    env_from: list[str] = field(default_factory=list)  # Env nodes linked to this node (service wires, slot env)
    disabled: bool = False  # kept in the flow, never started: a message sent to it stops there
    wires_off: list[list[str]] = field(default_factory=list)  # per output, wires kept but cut: nothing is sent on them

    def same_instance(self, other: NodeDef, registry: Registry) -> bool:
        """True if `other` can keep the running instance (only position/wires changed).

        Configs are compared after validation, so `{}` and `{"x": <default>}` are equal.
        """
        if self.type != other.type or self.flow_id != other.flow_id or (self.env or {}) != (other.env or {}):
            return False
        if self.uses != other.uses:
            return False
        return _effective(self, registry) == _effective(other, registry)


def _expanded(cls: type, d: NodeDef) -> Any:
    """The node's config with ${VAR} resolved, in its own values and in defaults such as "${EMAIL_PASSWORD}"."""
    config = d.config
    if isinstance(config, dict):
        missing = {
            name: f.default
            for name, f in cls.Config.model_fields.items()
            if name not in config and isinstance(f.default, str) and "${" in f.default
        }
        config = {**missing, **config}
    return expand_env(config, d.env)


def _effective(d: NodeDef, registry: Registry) -> Any:
    """The config the node runs with: ${VAR} resolved, validated, defaults filled in."""
    cls = registry.get(d.type)
    if cls is None:
        return d.config
    try:
        # expanded first: "${MQTT_BROKER:-localhost:1883}" is not a valid broker until resolved
        return cls.Config.model_validate(_expanded(cls, d)).model_dump(mode="json")
    except Exception:  # noqa: BLE001 - invalid config, or a bug in a project node's validator
        return d.config


@dataclass
class GroupDef:
    """A titled frame around some nodes of a flow: for the eye only, the runtime ignores it."""

    id: str
    label: str = ""
    color: str = ""  # "#rrggbb", or "" for the default
    nodes: list[str] = field(default_factory=list)


@dataclass
class FlowDef:
    id: str
    label: str
    nodes: list[NodeDef] = field(default_factory=list)
    owner: str = ""  # "" the user's tab, "ai" a tab an AI client made (it may only change those)
    disabled: bool = False  # none of its nodes start
    groups: list[GroupDef] = field(default_factory=list)


@dataclass
class DeployResult:
    started: int = 0
    stopped: int = 0
    rewired: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    # every config error, per deployed node id (subflow inner nodes are "<instance>~<inner>")
    field_errors: dict[str, list[FieldError]] = field(default_factory=dict)


def add_chart_point(
    store: dict[str, dict[str, list[dict[str, float]]]],
    node_id: str,
    point: float | dict[str, float],
    keep: int = 50,
    series: str = "",
    *,
    replace: bool = False,
    window: float | None = None,
) -> dict[str, Any]:
    """Add a point to a series of a chart in `store` (node -> series -> points) and return its `point` event.

    A number gives `{t, v}`; a dict (`{t, o, h, l, c}` for a candle) is kept as given, timed now when it has
    no `t`. `replace` swaps the series' last point (a period being aggregated); `window` (seconds) drops
    older points but never the newest; then `keep` cuts the series."""
    now = time.time() * 1000
    p = {"t": now, "v": float(point)} if not isinstance(point, dict) else {"t": now, **point}
    points = store.setdefault(node_id, {}).setdefault(series, [])
    if replace and points:
        points[-1] = p
    else:
        points.append(p)
    if window is not None:
        oldest = now - window * 1000
        points[:] = [q for q in points[:-1] if q["t"] >= oldest] + points[-1:]  # never the newest
    del points[:-keep]
    event: dict[str, Any] = {"t": "point", "node": node_id, "point": p, "keep": keep}
    if series:
        event["s"] = series
    if replace:
        event["replace"] = True
    if window is not None:
        event["window"] = window
    return event


class Runtime:
    def __init__(self, registry: Registry, bus: EventBus | None = None) -> None:
        self.registry = registry
        self.bus = bus or EventBus()
        self.project_root: Path | None = None  # set by the server: where Node.data_dir() folders go
        self.flows: list[FlowDef] = []  # as edited (subflow instances not expanded)
        self.subflows: list[SubflowDef] = []
        # subflow instance scopes: scope → (parent scope, instance id); scope → top-level tab
        self.scope_parents: dict[str, tuple[str, str]] = {}
        self.scope_tabs: dict[str, str] = {}
        # concrete link → editor edge, for links that go through subflow ports
        self.edge_alias: dict[tuple[str, int, str], str] = {}
        self.defs: dict[str, NodeDef] = {}
        self.nodes: dict[str, Node] = {}
        self.statuses: dict[str, dict[str, str]] = {}
        self.widget_values: dict[str, Any] = {}
        self.widget_exists: Callable[[str], bool] = lambda _name: True  # HTML widget files (set by the server)
        self.widget_series: dict[str, dict[str, list[dict[str, float]]]] = {}  # node -> series -> points
        self.debug_log: deque[dict[str, Any]] = deque(maxlen=DEBUG_BUFFER)
        self.contexts = ContextStores(self.bus.emit)
        self._seq = 0
        self._lock = asyncio.Lock()
        self.rev = 0
        self.started = time.time()
        # for /api/metrics: messages sent and errors raised, per node id, since Wirefly started
        self.sent_count: dict[str, int] = {}
        self.error_count: dict[str, int] = {}
        self._held_status_nodes: set[str] = set()
        # shared services that nodes may register into (HTTP routes, brokers…)
        self.services: dict[str, Any] = {}
        from .flowtests import FlowTests

        self.services["tests"] = FlowTests(self)  # Assert nodes report to it; the Tests tab runs them
        from .debugger import Debugger

        self.debugger = Debugger(self)  # breakpoints: messages held on their way into a node
        from .health import Health

        self.health = Health(self)  # the last message and the errors of each node
        from .profiler import Profiler

        self.profiler = Profiler(self)  # how long each node takes, when asked
        self.recorder: Any = None  # recorder.Recorder, set by the server: the messages of some nodes, kept to replay them
        # called on every node error (e.g. the HTTP table answers pending requests with a 500)
        self.error_hooks: list[Callable[[Node, Exception, Msg | None], None]] = []

    # ------------------------------------------------------------------ deploy

    async def deploy(self, flows: list[FlowDef], subflows: list[SubflowDef] | None = None) -> DeployResult:
        """Apply a new set of flows, restarting only the nodes that changed."""
        from .subflows import expand

        async with self._lock:
            res = DeployResult()
            subflows = list(subflows or [])
            expansion = expand(flows, subflows, self.registry)
            new_defs = {n.id: n for f in expansion.flows for n in f.nodes}

            # 1. stop removed or modified nodes
            to_stop = [
                nid
                for nid, old in self.defs.items()
                if nid not in new_defs
                or not old.same_instance(new_defs[nid], self.registry)
                # the node's class was reloaded (Node Studio) → restart with the new code
                or (nid in self.nodes and type(self.nodes[nid]) is not self.registry.get(old.type))
            ]
            # a node using a server that restarts holds its old connection: restart it too
            to_stop += self._users_of(set(to_stop), new_defs)
            await self._stop_nodes(to_stop)
            res.stopped = len(to_stop)

            # 2. swap definitions (wires take effect immediately for kept nodes)
            for nid, d in new_defs.items():
                old = self.defs.get(nid)
                if old and nid in self.nodes and old.wires != d.wires:
                    res.rewired += 1
            self.flows = flows
            self.subflows = subflows
            self.defs = new_defs
            self.scope_parents = expansion.parents
            self.scope_tabs = expansion.tabs
            self.edge_alias = expansion.edges
            self.contexts.prune(expansion.tabs, new_defs)
            self.debugger.prune(set(new_defs))
            # statuses of instances that could not be expanded (a subflow containing itself)
            for nid in [n for n in self.statuses if n not in new_defs and n not in expansion.errors]:
                if self.statuses[nid].get("text", "").startswith("cannot expand"):
                    self.set_status(nid, None)
            for nid, err in expansion.errors.items():
                res.errors[nid] = err
                self.set_status(nid, {"color": "red", "text": f"cannot expand — {err}"})

            # 3. start new / modified nodes — servers first: the nodes using them get them at start
            to_start = sorted(
                (d for nid, d in new_defs.items() if nid not in self.nodes), key=lambda d: not self._is_server(d.type)
            )
            await self._start_defs(to_start, res)

            self.rev += 1
            self.bus.emit({"t": "deployed", "rev": self.rev})
            log.info("deployed rev %s: %s", self.rev, res)
            return res

    async def _start_defs(self, to_start: list[NodeDef], res: DeployResult) -> None:
        """Start these nodes (servers first), noting errors and starts in `res`."""
        # Status nodes started now get every status once, by replay after all nodes started,
        # whatever the start order — so live delivery to them is held back meanwhile
        self._held_status_nodes = {d.id for d in to_start if d.type == "status"}
        try:
            for d in to_start:
                err, field_errors = await self._start_node(d)
                if field_errors:
                    res.field_errors[d.id] = field_errors
                if err:
                    res.errors[d.id] = err
                else:
                    res.started += 1
        except BaseException:
            self._held_status_nodes = set()  # never leave Status nodes muted
            raise

        # new Status nodes learn the statuses set before they existed (start order is arbitrary)
        for d in to_start:
            status_node = self.nodes.get(d.id)
            if status_node is None or status_node.type != "status":
                continue
            for nid, st in self.statuses.items():
                src = self.nodes.get(nid)
                if (
                    src is not None
                    and src.flow_id == status_node.flow_id
                    and src is not status_node
                    and self._watches(status_node, nid)
                ):
                    status_node._deliver(self._status_msg(src, st))
        self._held_status_nodes = set()

    async def _start_node(self, d: NodeDef) -> tuple[str | None, list[FieldError]]:
        """Start one node. Returns the error (None if it started) and every config error found."""
        self.health.errors.pop(d.id, None)  # those of its previous version
        cls = self.registry.get(d.type)
        if cls is None:
            if d.type.startswith("desktop-"):
                self.set_status(d.id, {"color": "grey", "text": "desktop app only"})
                return f"{d.type!r} works in the Wirefly desktop app only", []
            self.set_status(d.id, {"color": "red", "text": f"unknown type {d.type}"})
            return f"unknown node type {d.type!r}", []
        config = _expanded(cls, d)
        field_errors = validate_config(cls, config)  # also turns a validator's crash into one error
        if field_errors:
            text = _config_summary(field_errors)
            self.set_status(d.id, {"color": "red", "text": f"invalid config — {text}"})
            return text, field_errors
        try:
            cfg = cls.Config.model_validate(config)
        except NODE_FAILURES as exc:  # a validator of a project node raising something else
            text = f"{type(exc).__name__}: {exc}"
            self.set_status(d.id, {"color": "red", "text": f"invalid config — {text}"})
            return text, [FieldError(field="", message=text)]
        try:
            node = cls(d.id, cfg, self, d.flow_id)
        except NODE_FAILURES as exc:
            # a project node whose __init__ fails must not abort the deploy of every other node
            text = f"{type(exc).__name__}: {exc}"
            log.warning("node %s (%s) could not be created: %s", d.id, d.type, text)
            self.set_status(d.id, {"color": "red", "text": f"failed to start — {text}"})
            return text, []
        node.env = dict(d.env or {})
        node.servers = self._servers_for(d, cls)
        self.nodes[d.id] = node
        try:
            await node._start()
        except NODE_FAILURES as exc:
            # a node that failed to start is not running: wires skip it instead of
            # queueing messages nobody will ever process
            self.nodes.pop(d.id, None)
            self.report_error(node, exc, None)
            if d.id not in self.statuses:
                self.set_status(d.id, {"color": "red", "text": f"failed to start — {type(exc).__name__}: {exc}"})
            try:
                await node._stop()
            except NODE_FAILURES:
                log.exception("cleanup after failed start of %s", d.id)
            return f"{type(exc).__name__}: {exc}", []
        return None, []

    # ----------------------------------------------------------------- servers

    def _is_server(self, type_: str) -> bool:
        from .node import Server

        cls = self.registry.get(type_)
        return cls is not None and (issubclass(cls, Server) or type_ == SERVER_REF)

    def resolve_server(self, node_id: str, defs: dict[str, NodeDef] | None = None) -> str | None:
        """The id of the server a service wire points to, following shortcuts to it."""
        defs = self.defs if defs is None else defs
        for _ in range(8):  # a chain of shortcuts, cut short if it loops
            d = defs.get(node_id)
            if d is None:
                return None
            if d.type != SERVER_REF:
                return node_id
            node_id = str(d.config.get("server") or "")
        return None

    def _servers_for(self, d: NodeDef, cls: type[Node]) -> dict[str, Any]:
        """slot -> running server of the right kind, for the service wires of `d`."""
        from .node import Server

        found: dict[str, Any] = {}
        for slot, sid in d.uses.items():
            if slot not in cls.uses:
                continue
            target = self.nodes.get(self.resolve_server(sid) or "")
            if isinstance(target, Server) and target.provides == cls.uses[slot]:
                found[slot] = target
        return found

    def _users_of(self, stopping: set[str], new_defs: dict[str, NodeDef]) -> list[str]:
        """Running nodes (transitively) wired to a server that is stopping."""
        extra: list[str] = []
        changed = True
        while changed:
            changed = False
            for nid, d in self.defs.items():
                if nid in stopping or nid not in self.nodes:
                    continue
                d_now = new_defs.get(nid, d)
                for sid in d_now.uses.values():
                    chain = {sid, self.resolve_server(sid, new_defs) or "", self.resolve_server(sid) or ""}
                    if chain & stopping:
                        stopping.add(nid)
                        extra.append(nid)
                        changed = True
                        break
        return extra

    async def _stop_node(self, node_id: str) -> None:
        node = self.nodes.pop(node_id, None)
        self.set_status(node_id, None)
        self.widget_values.pop(node_id, None)
        self.widget_series.pop(node_id, None)
        if node is None:
            return
        try:
            await asyncio.wait_for(node._stop(), timeout=5)
        except NODE_FAILURES:
            log.exception("error while stopping %s", node_id)

    async def restart(self, ids: list[str], clear_context: bool = False) -> dict[str, str]:
        """Stop these nodes and start them again from their definitions, as a new deploy would; with
        `clear_context`, their node context is emptied in between. The errors of the nodes that do not start."""
        async with self._lock:
            asked = [nid for nid in dict.fromkeys(ids) if nid in self.defs]
            # a node using a server that restarts holds its old connection: it restarts too (context kept)
            ids = asked + [nid for nid in self._users_of(set(asked), self.defs) if nid not in asked]
            await self._stop_nodes(ids)
            if clear_context:
                for nid in asked:
                    if nid in self.contexts.nodes:
                        self.contexts.nodes[nid].clear()
            res = DeployResult()
            await self._start_defs(sorted((self.defs[nid] for nid in ids), key=lambda d: not self._is_server(d.type)), res)
            return res.errors

    async def _stop_nodes(self, ids: list[str]) -> None:
        """Stop nodes concurrently, but servers after the nodes that may still use their connection."""
        from .node import Server

        servers = [nid for nid in ids if isinstance(self.nodes.get(nid), Server)]
        others = [nid for nid in ids if nid not in set(servers)]
        await asyncio.gather(*(self._stop_node(nid) for nid in others))
        await asyncio.gather(*(self._stop_node(nid) for nid in servers))

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_nodes(list(self.nodes))
            self.contexts.flush()  # what the nodes kept, written before Wirefly quits

    # ----------------------------------------------------------------- routing

    async def route(self, node: Node, msg: Msg, output: int) -> None:
        """Called by Node.send(): deliver `msg` to everything wired to `output`."""
        msg.setdefault("_msgid", new_msgid())
        self.sent_count[node.id] = self.sent_count.get(node.id, 0) + 1
        self.health.sent[node.id] = time.time()
        clean = self._log(node, msg, "output", output)  # sanitized once, shared by the log and the wire events
        d = self.defs.get(node.id)
        if d is None or output >= len(d.wires):
            return
        targets = [self.nodes[t] for t in d.wires[output] if t in self.nodes]
        if not targets:
            return
        for i, target in enumerate(targets):
            # the first receiver gets the original, others a copy (bytes are shared: immutable)
            target._deliver(msg if i == 0 else copy.deepcopy(msg), node.id)
            key = (node.id, output, target.id)
            edge = self.edge_alias.get(key) or f"{node.id}:{output}->{target.id}"
            self.bus.emit({"t": "wire", "edge": edge, "msg": clean})
        if self.debugger.active:
            self.debugger.sent_out(node.id)

    def inject(self, node_id: str, msg: Msg | None = None) -> bool:
        """Trigger a node from outside (inject button)."""
        node = self.nodes.get(node_id)
        if node is None:
            return False
        trigger = getattr(node, "trigger", None)
        if callable(trigger):
            node.create_task(trigger())
        elif msg is not None:
            node._deliver(msg)
        return True

    async def widget_set(self, node_id: str, topic: str | None, value: Any) -> bool:
        """An HTML widget changed the value it shows (wirefly.set)."""
        node = self.nodes.get(node_id)
        if node is None:
            return False
        try:
            await node.on_widget_set(topic, value)
        except NODE_FAILURES as exc:
            self.report_error(node, exc, None)
        return True

    async def widget_input(self, node_id: str, value: Any) -> bool:
        node = self.nodes.get(node_id)
        if node is None:
            return False
        try:
            await node.on_widget(value, node.send)
        except NODE_FAILURES as exc:
            self.report_error(node, exc, None)
        return True

    # -------------------------------------------------------- node → runtime API

    def data_dir(self, name: str) -> Path:
        """A folder of the project for nodes' own files, kept out of git (see Node.data_dir)."""
        from .project import data_dir

        if self.project_root is None:
            raise RuntimeError("no project folder: this runtime was started without one")
        return data_dir(self.project_root, name)

    def set_status(self, node_id: str, status: dict[str, str] | None) -> None:
        if status is not None:
            # node code may pass anything: keep what reaches every editor small and JSON-safe
            color, text = status.get("color"), status.get("text", "")
            status = {
                **status,
                "color": color if color in STATUS_COLORS else "grey",
                "text": text if isinstance(text, str) and len(text) <= MAX_STATUS else _short(text),
            }
        if status is None:
            if self.statuses.pop(node_id, None) is None:
                return
        else:
            if self.statuses.get(node_id) == status:
                return
            self.statuses[node_id] = status
        self.bus.emit({"t": "status", "node": node_id, "status": status})
        # feed "status" nodes of the same flow
        src = self.nodes.get(node_id)
        if status is not None and src is not None:
            for n in self._nodes_of_type("status", src.flow_id):
                if n is not src and n.id not in self._held_status_nodes and self._watches(n, src.id):
                    n._deliver(self._status_msg(src, status))

    @staticmethod
    def _watches(observer: Node, node_id: str) -> bool:
        """Catch/Status nodes may be restricted to some nodes (scope = selected nodes)."""
        watches = getattr(observer, "watches", None)
        return watches(node_id) if callable(watches) else True

    @staticmethod
    def _status_msg(src: Node, status: dict[str, str]) -> Msg:
        return {
            "_msgid": new_msgid(),
            "payload": status.get("text"),
            "status": {**status, "source": {"id": src.id, "type": src.type, "name": src.name}},
        }

    def report_error(self, node: Node, exc: BaseException, msg: Msg | None) -> None:
        text = f"{type(exc).__name__}: {exc}"
        self.error_count[node.id] = self.error_count.get(node.id, 0) + 1
        self.health.failed(node.id, text)
        log.warning("node %s (%s) error: %s", node.id, node.type, text)
        log.debug("".join(traceback.format_exception(exc)))
        err_msg: Msg = dict(msg) if msg else {"_msgid": new_msgid()}
        err_msg["error"] = {"message": text, "source": {"id": node.id, "type": node.type, "name": node.name}}
        self._log(node, err_msg, "error", 0, level="error")
        for hook in list(self.error_hooks):
            try:
                hook(node, exc, msg)
            except Exception:  # noqa: BLE001
                log.exception("error hook failed")
        # Catch nodes of the node's scope; if none handles it inside a subflow instance,
        # those of the parent flow that watch the instance, and so on up to the tab
        scope, source = node.flow_id, node.id
        while True:
            catchers = [c for c in self._nodes_of_type("catch", scope) if c is not node and self._watches(c, source)]
            for c in catchers:
                c._deliver(copy.deepcopy(err_msg))
            if catchers or scope not in self.scope_parents:
                break
            scope, source = self.scope_parents[scope]

    def completed(self, node: Node, msg: Msg) -> None:
        """`node` has finished with `msg`: feed the Complete nodes of its flow that watch it."""
        for c in self._nodes_of_type("complete", node.flow_id):
            if c is not node and self._watches(c, node.id):
                c._deliver(copy.deepcopy(msg))

    # ------------------------------------------------------------ link API

    def _link_scope(self, flow_id: str) -> str:
        """Where links reach: "" (every top-level tab) or the subflow instance the flow belongs to."""
        return flow_id if flow_id in self.scope_parents else ""

    def link_ins(self, node: Node) -> list[Node]:
        """The running link in nodes that `node` reaches: those of its link scope."""
        scope = self._link_scope(node.flow_id)
        return [n for n in self.nodes.values() if n.type == "link-in" and self._link_scope(n.flow_id) == scope]

    def link_targets(self, node: Node, channel: str) -> list[Node]:
        """The running link in nodes of the same link scope as `node` whose channel is `channel`."""
        name = channel.strip()
        if not name:
            return []
        return [n for n in self.link_ins(node) if str(getattr(n.config, "channel", "")).strip() == name]

    def link_deliver(self, src: Node, target: Node, msg: Msg) -> None:
        """Queue `msg` into a link in. Queued, not called: a link loop must not recurse."""
        target._deliver(msg, src.id)
        self.bus.emit({"t": "wire", "edge": f"link:{src.id}->{target.id}", "msg": sanitize(msg)})

    def link_return(self, src: Node, msg: Msg) -> None:
        """Send `msg` back to the link call it came from (the last step of msg._linkSource)."""
        stack = msg.get("_linkSource")
        if not isinstance(stack, list) or not stack or not all(_is_link_entry(e) for e in stack):
            raise ValueError("a link out in return mode needs a message that came from a link call (msg._linkSource)")
        entry = stack.pop()
        if not stack:
            del msg["_linkSource"]
        call = self.nodes.get(entry["node"])
        # a Link call, or any node that calls links itself (a pack's AI agent): it has answer(call_id, msg)
        if call is None or not callable(getattr(call, "answer", None)):
            raise ValueError(f'the link call "{entry["node"]}" is gone')
        self.bus.emit({"t": "wire", "edge": f"link:{src.id}->{call.id}", "msg": sanitize(msg)})
        call.answer(entry["id"], msg)

    def debug(self, node: Node, value: Any) -> None:
        """Used by Debug nodes."""
        self._log(node, value if isinstance(value, dict) else {"payload": value}, "debug", 0)

    @property
    def global_context(self) -> Context:
        return self.contexts.global_

    def flow_context(self, flow_id: str) -> Context:
        return self.contexts.flow(flow_id)

    def node_context(self, node_id: str) -> Context:
        return self.contexts.node(node_id)

    def set_widget_value(self, node_id: str, value: Any) -> None:
        self.widget_values[node_id] = value
        self.bus.emit({"t": "value", "node": node_id, "value": sanitize(value, max_items=WIDGET_MAX_ITEMS)})

    def append_widget_point(
        self,
        node_id: str,
        point: float | dict[str, float],
        keep: int = 50,
        series: str = "",
        *,
        replace: bool = False,
        window: float | None = None,
    ) -> None:
        self.bus.emit(add_chart_point(self.widget_series, node_id, point, keep, series, replace=replace, window=window))

    def set_widget_series(self, node_id: str, series: dict[str, list[dict[str, float]]]) -> None:
        """Replace every series of a chart (cleared, restored, or given whole) and tell the dashboards."""
        self.widget_series[node_id] = {k: list(v) for k, v in series.items()}
        self.bus.emit({"t": "series", "node": node_id, "series": self.widget_series[node_id]})

    def toast(self, text: str, level: str = "info", duration: float | None = None, *, admins: bool = False) -> None:
        """A notice on every screen; `admins`: on the editors' only (not on dashboard accounts')."""
        event: dict[str, Any] = {"t": "toast", "text": _short(text, 1000), "level": str(level)}
        if admins:
            event["admins"] = True
        if duration is not None:
            event["duration"] = duration
        self.bus.emit(event)

    # ----------------------------------------------------------------- helpers

    def _nodes_of_type(self, type_: str, flow_id: str) -> list[Node]:
        return [n for n in self.nodes.values() if n.type == type_ and n.flow_id == flow_id]

    def _log(self, node: Node, msg: Msg, kind: str, output: int, level: str = "info") -> Any:
        """Record a message in the debug log; returns its sanitized (JSON-safe) form."""
        self._seq += 1
        clean = sanitize(msg)
        entry = {
            "id": self._seq,
            "time": time.time() * 1000,
            "nodeId": node.id,
            "nodeName": node.name,
            "nodeType": node.type,
            "tabId": self.scope_tabs.get(node.flow_id, node.flow_id),
            "kind": kind,
            "output": output,
            "topic": msg.get("topic") if isinstance(msg.get("topic"), str) else None,
            "value": clean,
            "level": level,
        }
        self.debug_log.append(entry)
        self.bus.emit({"t": "log", "entry": entry})
        return clean

    def snapshot(self) -> dict[str, Any]:
        """Full state sent to a client when it connects."""
        return {
            "t": "snapshot",
            "rev": self.rev,
            "statuses": self.statuses,
            "values": {k: sanitize(v, max_items=WIDGET_MAX_ITEMS) for k, v in self.widget_values.items()},
            "series": self.widget_series,
            "log": list(self.debug_log)[-200:],
        }
