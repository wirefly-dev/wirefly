"""Subflows: a reusable flow packaged as one node.

A subflow definition is a small flow with port nodes:

- one optional `subflow-in` node — what is wired into the instance arrives there;
- `subflow-out` nodes, each with a `port` (1, 2…) — what reaches them leaves the instance by that output.

It also declares parameters (name, type, default). Each instance — a node of type
`subflow:<id>` placed in a flow — gives them values, and the inner nodes use them as
`${name}` in their config (like environment variables; a parameter wins over an
environment variable of the same name). Function nodes also see them as `env`.

At deploy, instances are **expanded**: the runtime never sees them, only the concrete
inner nodes, with ids `<instance>~<inner>` (nested: `a~b~c`) and wires rewritten
through the ports. Each instance is its own scope: its own `flow` context, Catch and
Status nodes inside it only see it; errors no Catch handles inside bubble up to the
Catch nodes watching the instance in the parent flow.
"""

from __future__ import annotations

import dataclasses
import keyword
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import Field, create_model

from .node import Msg, Node, SendFn
from .registry import Registry
from .envlayers import ENV, Vars, groups, is_server, layer, linked_envs, scope_of, tab_vars, without_secrets
from .runtime import FlowDef, GroupDef, NodeDef, expand_env

log = logging.getLogger("wirefly.subflows")

PREFIX = "subflow:"
SEP = "~"  # not allowed in user ids, so concrete ids never collide with real ones
IN, OUT = "subflow-in", "subflow-out"
MAX_DEPTH = 16
PARAM_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PARAM_TYPES: dict[str, type] = {"str": str, "num": float, "bool": bool}


# ------------------------------------------------------------------ definitions


@dataclass
class SubflowParam:
    name: str
    label: str = ""
    type: Literal["str", "num", "bool"] = "str"
    default: Any = ""


@dataclass
class SubflowDef:
    id: str
    label: str
    description: str = ""  # Markdown: the instance's help
    icon: str = "boxes"
    params: list[SubflowParam] = field(default_factory=list)
    nodes: list[NodeDef] = field(default_factory=list)
    groups: list[GroupDef] = field(default_factory=list)  # frames in the subflow's editor (for the eye)

    @property
    def type(self) -> str:
        return PREFIX + self.id

    @property
    def inputs(self) -> int:
        return 1 if any(n.type == IN for n in self.nodes) else 0

    @property
    def outputs(self) -> int:
        return max((out_port(n) for n in self.nodes if n.type == OUT), default=0)

    @property
    def output_labels(self) -> list[str]:
        names: dict[int, str] = {}
        for n in self.nodes:
            if n.type == OUT and n.config.get("name"):
                names.setdefault(out_port(n), str(n.config["name"]))
        return [names.get(i + 1, "") for i in range(self.outputs)] if names else []

    def used_subflows(self) -> set[str]:
        return {n.type[len(PREFIX) :] for n in self.nodes if n.type.startswith(PREFIX)}


def out_port(n: NodeDef) -> int:
    try:
        port = int(n.config.get("port", 1))
    except (TypeError, ValueError):
        return 1
    return min(max(port, 1), 63)


def check_param(p: SubflowParam) -> None:
    if not PARAM_RE.match(p.name) or keyword.iskeyword(p.name) or p.name == "name":
        raise ValueError(f"invalid parameter name {p.name!r}: a Python identifier other than 'name'")
    if p.type not in PARAM_TYPES:
        raise ValueError(f"parameter {p.name!r}: type must be one of {', '.join(PARAM_TYPES)}")


def find_cycle(subflows: list[SubflowDef]) -> list[str] | None:
    """A subflow that (indirectly) contains itself, as the path of ids — or None."""
    by_id = {s.id: s for s in subflows}
    state: dict[str, int] = {}  # 1 = visiting, 2 = done

    def visit(sid: str, path: list[str]) -> list[str] | None:
        if state.get(sid) == 1:
            return path[path.index(sid) :] + [sid]
        if state.get(sid) == 2 or sid not in by_id:
            return None
        state[sid] = 1
        for child in sorted(by_id[sid].used_subflows()):
            if found := visit(child, path + [sid]):
                return found
        state[sid] = 2
        return None

    for s in subflows:
        if found := visit(s.id, []):
            return found
    return None


# ---------------------------------------------------------- the instance type


class SubflowInstance(Node):
    """Base of the node types generated for subflows. Never started: instances are expanded."""

    subflow_id: ClassVar[str] = ""

    async def on_message(self, msg: Msg, send: SendFn) -> None:  # pragma: no cover - expanded away
        await send(msg)


def instance_class(sf: SubflowDef) -> type[Node]:
    """The palette node type of a subflow; its config form holds the parameters."""
    fields: dict[str, Any] = {}
    for p in sf.params:
        py = PARAM_TYPES.get(p.type, str)
        default = p.default
        try:
            default = py(default) if not (py is bool and isinstance(default, str)) else default.lower() == "true"
        except (TypeError, ValueError):
            default = py()
        fields[p.name] = (py, Field(default=default, title=p.label or p.name))
    config = create_model(f"SubflowConfig_{sf.id}", __base__=Node.Config, **fields)
    help_md = sf.description.strip() or f"Subflow “{sf.label or sf.id}”."
    return type(
        f"Subflow_{sf.id}",
        (SubflowInstance,),
        {
            "type": sf.type,
            "label": sf.label or sf.id,
            "category": "subflows",
            "icon": sf.icon or "boxes",
            "inputs": sf.inputs,
            "outputs": sf.outputs,
            "output_labels": sf.output_labels,
            "help": help_md,
            "Config": config,
            "subflow_id": sf.id,
            "__doc__": help_md,
        },
    )


# ---------------------------------------------------------------- expansion


@dataclass
class Expansion:
    """The concrete flows the runtime runs, plus what it needs to map them back to the editor."""

    flows: list[FlowDef]
    # scope (an instance's concrete id) → (parent scope, instance id in the parent scope)
    parents: dict[str, tuple[str, str]] = field(default_factory=dict)
    # scope → top-level tab id (for the debug console)
    tabs: dict[str, str] = field(default_factory=dict)
    # (source, output, target) concrete link → the editor edge it travels on
    edges: dict[tuple[str, int, str], str] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)  # instance id → why it was not expanded


Target = tuple[str, str | None]  # (concrete node id, editor edge it went through)


class _Level:
    """One graph: a top-level tab, or the inside of one subflow instance."""

    def __init__(
        self,
        ex: _Expander,
        nodes: list[NodeDef],
        prefix: str,
        scope: str,
        tab: str,
        env: Vars,
        parent: _Level | None = None,
        instance: str = "",
        depth: int = 0,
        subflow: str | None = None,
        params: dict[str, str] | None = None,
    ) -> None:
        self.ex = ex
        self.nodes = {n.id: n for n in nodes}
        self.prefix = prefix
        self.scope = scope
        self.tab = tab
        self.env = env  # this level's Env layers (and, in an instance, the instance's env)
        self.params = params or {}  # an instance's parameters: on top of everything inside it
        self._groups: dict[str, frozenset[str]] | None = None
        self.parent = parent
        self.instance = instance  # local id of this instance in the parent level
        self.depth = depth
        self.subflow = subflow
        self.children: dict[str, _Level | None] = {}

    @property
    def top(self) -> bool:
        return self.parent is None

    def cid(self, local: str) -> str:
        return self.prefix + local

    def linked(self, ids: list[str], scope: str) -> list[NodeDef]:
        """The Env nodes of `scope` linked through `ids`: of this graph, or of another tab via a shortcut.

        A user tab never takes an AI tab's Env node (the AI may not set variables in the user's tabs).
        """
        user_tab = self.ex.owners.get(self.tab) != "ai"

        def from_ai(e: NodeDef) -> bool:
            return self.ex.owners.get(self.ex.env_tab.get(e.id, "")) == "ai"

        def allowed(e: NodeDef) -> bool:
            return not (user_tab and from_ai(e))

        found = linked_envs(ids, scope, self.nodes.get, self.ex.top.get, allowed)
        # an AI tab using a user's Env node (through a shortcut) does not get its secret variables
        return found if user_tab else [e if from_ai(e) or e.id in self.nodes else without_secrets(e) for e in found]

    def node_vars(self, local: str) -> Vars:
        """The variables `local` sees: this level's < Their flow < Wired nodes < the instance's parameters."""
        n = self.nodes[local]
        v = self.env
        if not is_server(n.type, self.ex.registry):
            if self._groups is None:
                self._groups = groups(self.nodes, self.ex.registry)
            members = self._groups.get(local, frozenset())
            flow_envs = [e for m in sorted(members) for e in self.linked(self.nodes[m].env_from, "flow")]
            v = layer(v, flow_envs, self.params)
        v = layer(v, self.linked(n.env_from, "wired"), self.params)
        return v.over(self.params)

    def child(self, local: str) -> _Level | None:
        """The level inside the instance `local` (None if it cannot be expanded)."""
        if local in self.children:
            return self.children[local]
        inst = self.nodes[local]
        sf = self.ex.subflows.get(inst.type[len(PREFIX) :])
        level: _Level | None = None
        cid = self.cid(local)
        if sf is None:
            pass  # unknown subflow: left as a node, the runtime reports the unknown type
        elif self.depth >= MAX_DEPTH or sf.id in self.ex.stack(self):
            self.ex.out.errors[cid] = f"subflow {sf.id!r} contains itself"
        else:
            outer = self.node_vars(local)
            params = params_env(sf, inst.config, outer.values)
            page = [n for n in sf.nodes if n.type == ENV and scope_of(n) == "page"]  # "This page": the subflow
            level = _Level(
                self.ex,
                sf.nodes,
                prefix=cid + SEP,
                scope=cid,
                tab=self.tab,
                env=layer(outer, page, params),
                params=params,
                parent=self,
                instance=local,
                depth=self.depth + 1,
                subflow=sf.id,
            )
            self.ex.out.parents[cid] = (self.scope, cid)
            self.ex.out.tabs[cid] = self.tab
        self.children[local] = level
        return level

    def is_instance(self, local: str) -> bool:
        n = self.nodes.get(local)
        return n is not None and n.type.startswith(PREFIX) and n.type[len(PREFIX) :] in self.ex.subflows

    def targets(self, local: str, seen: frozenset[tuple[str, str]]) -> Iterator[Target]:
        """Where a message wired into `local` ends up."""
        n = self.nodes.get(local)
        if n is None:
            return
        key = (self.prefix, local)
        if key in seen:  # pass-through loop (in → out → in…): nothing concrete to deliver to
            return
        seen = seen | {key}
        if n.type == IN:
            return  # nothing can be wired into an input port
        if n.type == OUT:
            if self.parent is not None:
                yield from self.parent.wire_targets(self.instance, out_port(n) - 1, seen)
            return
        if self.is_instance(local):
            inner = self.child(local)
            if inner is not None:
                yield from inner.input_targets(seen)
            return
        yield (self.cid(local), None)

    def wire_targets(self, local: str, output: int, seen: frozenset[tuple[str, str]] = frozenset()) -> list[Target]:
        n = self.nodes.get(local)
        if n is None or output >= len(n.wires):
            return []
        out: list[Target] = []
        found: set[str] = set()
        for t in n.wires[output]:
            edge = f"{local}:{output}->{t}" if self.top else None
            for cid, via in self.targets(t, seen):
                if cid not in found:
                    found.add(cid)
                    out.append((cid, edge or via))
        return out

    def input_targets(self, seen: frozenset[tuple[str, str]]) -> list[Target]:
        out: list[Target] = []
        for n in self.nodes.values():
            if n.type == IN:
                out.extend(self.wire_targets(n.id, 0, seen))
        return out

    def concrete(self) -> Iterator[NodeDef]:
        for local, n in self.nodes.items():
            if n.type in (IN, OUT):
                continue
            if self.is_instance(local):
                inner = self.child(local)
                if inner is not None:  # None: it contains itself — reported, never started
                    yield from inner.concrete()
                continue
            wires = []
            for o in range(len(n.wires)):
                targets = self.wire_targets(local, o)
                for cid, via in targets:
                    if via:
                        self.ex.out.edges[(self.cid(local), o, cid)] = via
                wires.append([cid for cid, _ in targets])
            if self.prefix and n.type == ENV and scope_of(n) == "pages":
                self.ex.out.errors[self.cid(local)] = '"Pages" cannot be used inside a subflow: use "This page"'
                continue
            v = self.node_vars(local)
            if err := v.error():
                self.ex.out.errors[self.cid(local)] = err
                continue
            config = n.config
            if self.prefix:
                # node-list fields (Catch/Status "selected nodes") name nodes of the same graph
                config = dict(config)
                for key in self.ex.node_list_fields(n.type):
                    if isinstance(config.get(key), list):
                        config[key] = [self.cid(v) if isinstance(v, str) else v for v in config[key]]
            yield NodeDef(
                id=self.cid(local),
                type=n.type,
                flow_id=self.scope,
                config=config,
                position=n.position,
                wires=wires,
                env=v.values or None,
                # service wires name a server of the same graph (in an instance: its own copy)
                uses={slot: self.cid(sid) for slot, sid in n.uses.items() if sid in self.nodes},
            )


class _Expander:
    def __init__(self, subflows: list[SubflowDef], registry: Registry | None) -> None:
        self.subflows = {s.id: s for s in subflows}
        self.registry = registry
        self.out = Expansion(flows=[])
        self.top: dict[str, NodeDef] = {}  # top-level nodes by id: shortcuts' targets
        self.env_tab: dict[str, str] = {}  # top-level node id -> its tab
        self.owners: dict[str, str] = {}  # tab id -> owner ("ai" or "")
        self._lists: dict[str, list[str]] = {}

    def node_list_fields(self, type_: str) -> list[str]:
        if type_ not in self._lists:
            cls = self.registry.get(type_) if self.registry else None
            props = cls.Config.model_json_schema().get("properties", {}) if cls else {}
            self._lists[type_] = [k for k, p in props.items() if p.get("format") == "node-list"]
        return self._lists[type_]

    @staticmethod
    def stack(level: _Level) -> list[str]:
        ids = []
        lv: _Level | None = level
        while lv is not None:
            if sid := lv.subflow:
                ids.append(sid)
            lv = lv.parent
        return ids


def params_env(sf: SubflowDef, config: dict[str, Any], parent_env: dict[str, str]) -> dict[str, str]:
    """Parameter values of an instance as strings, `${...}` resolved against the parent's scope."""
    env: dict[str, str] = {}
    for p in sf.params:
        value = config.get(p.name, p.default)
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, float) and value.is_integer():
            text = str(int(value))
        else:
            text = "" if value is None else str(value)
        env[p.name] = expand_env(text, parent_env)
    return env


def _cut(n: NodeDef) -> NodeDef:
    """The node without its cut wires (they are kept in the project, not used)."""
    if not any(n.wires_off):
        return n
    off = [set(o) for o in n.wires_off]
    wires = [[t for t in out if not (i < len(off) and t in off[i])] for i, out in enumerate(n.wires)]
    return dataclasses.replace(n, wires=wires, wires_off=[])


def expand(flows: list[FlowDef], subflows: list[SubflowDef], registry: Registry | None = None) -> Expansion:
    """Replace every subflow instance by its inner nodes, recursively."""
    # what is disabled is left out: never started, and a wire to it leads nowhere, so a message stops there
    flows = [
        FlowDef(id=f.id, label=f.label, owner=f.owner, nodes=[] if f.disabled else [n for n in f.nodes if not n.disabled])
        for f in flows
    ]
    subflows = [dataclasses.replace(s, nodes=[n for n in s.nodes if not n.disabled]) for s in subflows]
    flows = [dataclasses.replace(f, nodes=[_cut(n) for n in f.nodes]) for f in flows]
    subflows = [dataclasses.replace(s, nodes=[_cut(n) for n in s.nodes]) for s in subflows]
    ex = _Expander(subflows, registry)
    ex.top = {n.id: n for f in flows for n in f.nodes}
    ex.env_tab = {n.id: f.id for f in flows for n in f.nodes}
    ex.owners = {f.id: f.owner for f in flows}
    tabs = tab_vars(flows)
    for f in flows:
        level = _Level(ex, f.nodes, prefix="", scope=f.id, tab=f.id, env=tabs[f.id])
        ex.out.tabs[f.id] = f.id
        ex.out.flows.append(FlowDef(id=f.id, label=f.label, nodes=list(level.concrete())))
    return ex.out


def scope_chain(expansion_parents: dict[str, tuple[str, str]], scope: str) -> Iterator[tuple[str, str]]:
    """(scope, instance id) pairs from an instance scope up to its top-level tab."""
    while scope in expansion_parents:
        parent, inst = expansion_parents[scope]
        yield parent, inst
        scope = parent


# ------------------------------------------------------------------ port nodes


class SubflowIn(Node):
    """
    Subflow input: where messages sent to the subflow instance enter.

    Only meaningful inside a subflow. Wire it to the nodes that should receive what
    arrives at the instance's input. A subflow without this node has no input.

    ### Outputs
    1. **Input** — every message sent to the subflow instance, unchanged.

    ### Details
    The port disappears at deploy: messages go straight from the nodes wired to the
    instance to the nodes wired to this port, without any copy or delay.
    """

    type = IN
    label = "input"
    category = "subflows"  # type: ignore[assignment]
    icon = "log-in"
    inputs = 0
    outputs = 1

    async def on_message(self, msg: Msg, send: SendFn) -> None:  # pragma: no cover - expanded away
        await send(msg)


class SubflowOut(Node):
    """
    Subflow output: what reaches this node leaves the subflow instance.

    Only meaningful inside a subflow.

    ### Inputs
    - any message — sent unchanged on the instance output this port feeds.

    ### Configuration
    - **Output port** — the instance output it feeds (1 = first). The subflow has as many
      outputs as the highest port used; several port nodes may feed the same output.

    ### Details
    The node's name, if set, becomes the output's label on the instance.
    """

    type = OUT
    label = "output"
    category = "subflows"  # type: ignore[assignment]
    icon = "log-out"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        port: int = Field(default=1, ge=1, le=63, title="Output port")

    async def on_message(self, msg: Msg, send: SendFn) -> None:  # pragma: no cover - expanded away
        return None


PORT_NODES: list[type[Node]] = [SubflowIn, SubflowOut]


def sync_types(registry: Registry, subflows: list[SubflowDef]) -> bool:
    """Make the registry's `subflow:*` types match `subflows`. True if the catalog changed."""
    before = {t: registry.get(t) for t in _subflow_types(registry)}
    before_desc = {t: c.describe() for t, c in before.items() if c}
    for t in before:
        registry.unregister(t)
    for sf in subflows:
        registry.register(instance_class(sf), "subflow")
    after_desc = {t: registry.get(t).describe() for t in _subflow_types(registry)}  # type: ignore[union-attr]
    return before_desc != after_desc


def _subflow_types(registry: Registry) -> list[str]:
    return [d["type"] for d in registry.describe() if d["source"] == "subflow"]
