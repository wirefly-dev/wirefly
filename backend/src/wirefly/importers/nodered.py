"""Import Node-RED flows (a `flows.json` export) as Wirefly tabs and subflows.

Conversion rules:

- Core nodes map to their Wirefly equivalent when the behaviour is the same.
- Switch and Change nodes with several rules (Wirefly's have one) become a Function node whose
  Python code implements the rules — readable, and editable afterwards.
- Function nodes keep their JavaScript as a comment: they must be ported by hand. Until then they
  drop messages and show a yellow status.
- Junction nodes disappear: what was wired to them is wired directly to where they led.
- Link in, link out and link call become Wirefly's Link nodes: a channel name per link in joins
  them, across tabs. A link out that reaches several link ins becomes one Link out per link in.
- Complete becomes the Complete node, watching the same nodes.
- Node-RED subflows become Wirefly subflows (ports, parameters, instances).
- Anything else becomes a placeholder Function node (drops messages, yellow status) keeping the
  original settings as a comment, so the flow's shape is preserved.

Every approximation is listed in the report.
"""

from __future__ import annotations

import contextlib
import json
import keyword
import math
import re
from dataclasses import dataclass, field
from typing import Any

import regex

from .. import cron as cronlib
from ..nodes._seq import unescape
from ..nodes.mqtt import check_broker
from ..nodes.sequence import MAX_WAITING
from ..project import ID_PATTERN
from ..runtime import NodeDef
from ..subflows import SubflowDef, find_cycle

_ID_RE = re.compile(ID_PATTERN)
NODE_W, NODE_H = 170, 48  # Node-RED positions are node centres, ours top-left corners
# Node-RED nodes are smaller (about 120×30): spread the layout so ours do not overlap
SCALE_X, SCALE_Y = 1.45, 1.6


def _pos(item: dict[str, Any], dx: float = NODE_W / 2, dy: float = NODE_H / 2) -> tuple[float, float]:
    def num(v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return 0.0
        return f if abs(f) < 1e6 else 0.0

    return round(num(item.get("x")) * SCALE_X - dx), round(num(item.get("y")) * SCALE_Y - dy)

MAX_FN_OUTPUTS = 10  # Function node limit
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
DISSOLVED = {"junction"}
CONFIG_TYPES = {
    "mqtt-broker", "ui_group", "ui_tab", "ui_base", "ui_spacer", "tls-config", "http proxy",
    "websocket-listener", "websocket-client", "group", "global-config",
}  # fmt: skip

_FN_PROLOGUE = '''\
def _index(obj, key):
    """The list position a path segment names ("0"; "-1" is negative), None for an object key."""
    digits = key[1:] if key.startswith("-") else key
    return int(key) if isinstance(obj, list) and digits.isdecimal() else None


def _child(obj, key):
    i = _index(obj, key)
    if i is not None:
        return obj[i] if 0 <= i < len(obj) else None
    return obj.get(key) if isinstance(obj, dict) else None


def _put(obj, key, value):
    i = _index(obj, key)
    if not isinstance(obj, list):
        obj[key] = value
    elif i is None:
        raise TypeError(f"cannot set {key!r} on a list")
    elif i == len(obj):
        obj.append(value)
    elif 0 <= i < len(obj):
        obj[i] = value
    else:
        raise IndexError(f"list index {key} out of range (length {len(obj)})")


def _get(obj, path):
    for key in path.split("."):
        obj = _child(obj, key)
    return obj


def _set(obj, path, value):
    *parents, last = path.split(".")
    for key in parents:
        child = _child(obj, key)
        if not isinstance(child, (dict, list)):
            child = {}
            _put(obj, key, child)
        obj = child
    _put(obj, last, value)


def _delete(obj, path):
    *parents, last = path.split(".")
    for key in parents:
        obj = _child(obj, key)
    if isinstance(obj, list):
        i = _index(obj, last)
        if i is not None and 0 <= i < len(obj):
            del obj[i]
    elif isinstance(obj, dict):
        obj.pop(last, None)


def _num(x):
    if isinstance(x, bool):
        return x
    try:
        return float(x)
    except (TypeError, ValueError):
        return x


def _test(a, op, b):
    """Node-RED style comparison: numbers compare as numbers; mismatched types are simply unequal."""
    if not isinstance(b, str) or (isinstance(a, (int, float)) and not isinstance(a, bool)):
        a, b = _num(a), _num(b)
    try:
        return _OPS[op](a, b)
    except TypeError:
        return op == "!="


_OPS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
'''


@dataclass
class Report:
    items: list[dict[str, str]] = field(default_factory=list)

    def add(self, level: str, node: dict[str, Any] | None, message: str) -> None:
        self.items.append(
            {
                "level": level,
                "node": str((node or {}).get("name") or (node or {}).get("type") or ""),
                "type": str((node or {}).get("type") or ""),
                "message": message,
            }
        )


def _units(value: Any, unit: str | None) -> float:
    factor = {"milliseconds": 0.001, "seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}.get(unit or "seconds", 1)
    try:
        return float(value) * factor
    except (TypeError, ValueError):
        return 0.0


def _flag(value: Any, default: bool) -> bool:
    """A Node-RED checkbox: `true` (or "true") is on; a missing value takes `default`."""
    if value is None:
        return default
    return value is True or str(value).lower() == "true"


def _prop(p: Any) -> str:
    """Node-RED property path → dotted path without the `msg.` prefix ("payload['a']" → "payload.a")."""
    text = str(p or "payload")
    text = re.sub(r"\[['\"]?([^\]'\"]+)['\"]?\]", r".\1", text)
    return text.removeprefix("msg.").strip(".") or "payload"


_PLAIN_PATH = re.compile(r"[A-Za-z_$][\w$]*(\.[A-Za-z_$][\w$]*)*")  # a dotted property name, as a Sort key


def _json_text(value: Any) -> str:
    """A Wirefly text field whose content is parsed as JSON when it can be: keep text as text."""
    if isinstance(value, str):
        try:
            json.loads(value)
        except ValueError:
            if value != "timestamp":  # Wirefly reads this exact text as a timestamp: quote it
                return value
    return json.dumps(value)


def _list_index(path: Any) -> bool:
    """True when a Node-RED property path has a numeric segment (`payload[0]`, `payload.0`).

    Wirefly's own property access cannot address list items, so such paths go to generated Python.
    """
    return any(seg.removeprefix("-").isdecimal() for seg in _prop(path).split("."))


def _param_name(raw: Any) -> str:
    """A Node-RED env name as a valid Wirefly parameter name (an ASCII identifier, not a keyword)."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", str(raw or "")) or "param"
    if name[0].isdigit() or keyword.iskeyword(name) or name == "name":
        name = "p_" + name
    return name


def _param_value(value: Any, ptype: str) -> Any:
    if ptype == "num":
        try:
            f = float(value)
        except (TypeError, ValueError):
            return 0
        return f if math.isfinite(f) else 0
    if ptype == "bool":
        return value is True or str(value).lower() == "true"
    return "" if value is None else str(value)


def _items(value: Any) -> list[Any]:
    """A list field of a Node-RED node, whatever it actually holds (exports may be hand-edited)."""
    return value if isinstance(value, list) else []


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in _items(value) if isinstance(v, dict)]


def _first(value: Any) -> list[Any]:
    wires = _items(value)
    return _items(wires[0]) if wires else []


def _is_return(m: dict[str, Any]) -> bool:
    """A Node-RED link out in return mode (it answers a link call); absent or "link" is a link out to link ins."""
    return m.get("mode") == "return"


def _compiles(pattern: str, engine: Any) -> bool:
    """True when the regular-expression engine (`re` or `regex`) accepts the pattern."""
    try:
        engine.compile(pattern)
    except Exception:  # noqa: BLE001 - every engine error means: refused
        return False
    return True


def _is_number(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\x85\u2028\u2029]")


def _one_line(text: Any) -> str:
    """Imported text made safe for a Python comment: one line, no control characters (NUL…)."""
    return _CONTROL.sub("\N{REPLACEMENT CHARACTER}", str(text))


def _comment_block(title: str, text: str) -> str:
    lines = [f"# {_one_line(title)}"]
    lines += [f"#     {_one_line(line)}" if line else "#" for line in str(text).splitlines()]
    return "\n".join(lines)


def _literal(value: Any) -> str:
    """A Python literal for a parsed JSON value: NaN and Infinity (which json reads) become float('nan')…"""
    if isinstance(value, float) and not math.isfinite(value):
        return f"float({str(value)!r})"
    if isinstance(value, list):
        return "[" + ", ".join(_literal(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_literal(k)}: {_literal(v)}" for k, v in value.items()) + "}"
    return repr(value)


def _typed(value: Any, vtype: str | None, report: Report, node: dict[str, Any]) -> tuple[str, set[str]]:
    """A Python expression for a Node-RED typed value, and the imports it needs."""
    vt = vtype or "str"
    if vt == "str":
        return repr(str(value if value is not None else "")), set()
    if vt == "num":
        try:
            n = float(value) if str(value).strip() else 0.0
        except (TypeError, ValueError):
            report.add("warning", node, f"invalid number {value!r} kept as text")
            return repr(str(value)), set()
        if not math.isfinite(n):
            return f"float({str(n)!r})", set()
        return repr(int(n) if n.is_integer() else n), set()
    if vt == "bool":
        return repr(str(value).lower() == "true"), set()
    if vt in ("json", "bin"):
        try:
            return _literal(json.loads(value)), set()
        except (TypeError, ValueError):
            report.add("warning", node, f"invalid JSON value {value!r} kept as text")
            return repr(value), set()
    if vt == "msg":
        return f"_get(msg, {_prop(value)!r})", set()
    if vt == "flow":
        return f"flow.get({str(value)!r})", set()
    if vt == "global":
        return f"global_.get({str(value)!r})", set()
    if vt == "env":
        return f"os.environ.get({str(value)!r})", {"os"}
    if vt == "date":
        return "int(time.time() * 1000)", {"time"}
    if vt == "re":
        return repr(str(value)), set()
    report.add("warning", node, f"value type {vt!r} ({value!r}) is not supported: replaced by None")
    return "None", set()


# ------------------------------------------------------------------ converter


class Converter:
    def __init__(self, items: list[dict[str, Any]], taken: set[str] | None = None) -> None:
        self.report = Report()
        self.items: list[dict[str, Any]] = []
        self.by_id: dict[str, dict[str, Any]] = {}
        for i in items:
            if not (isinstance(i, dict) and isinstance(i.get("type"), str) and "id" in i):
                continue
            if str(i["id"]) in self.by_id:
                self.report.add("warning", i, f"duplicate id {str(i['id'])!r}: only the first node kept")
                continue
            self.items.append(i)
            self.by_id[str(i["id"])] = i
        self._ids: dict[str, str] = {}
        self._used: set[str] = set(taken or set())
        self.broker_options: dict[str, dict[str, Any]] = {}  # Node-RED broker id -> name, client id, TLS…
        self.broker_of: dict[str, str] = {}  # converted MQTT node id -> its Node-RED broker id
        self._groups_by_z: dict[str, list[dict[str, Any]]] = {}  # once for all tabs, like _by_z
        for i in self.items:
            if i["type"] == "group":
                self._groups_by_z.setdefault(str(i.get("z")), []).append(i)
        self._by_z: dict[str, list[dict[str, Any]]] | None = None  # built on first use (see members())
        self._containers: set[str] = set()  # ids of the imported tabs and subflows (see _index_links())
        self.link_channels: dict[str, str] = {}  # converted link in (Node-RED id) → its channel
        self._link_plans: dict[str, list[tuple[str, str]]] = {}  # link out (Node-RED id) → [(new id, channel)]

    # ---- ids

    def nid(self, old: Any) -> str:
        old = str(old)
        if old not in self._ids:
            base = re.sub(r"[^A-Za-z0-9_-]", "-", old).strip("-_")[:60] or "node"
            if not _ID_RE.match(base):
                base = "n" + base
            new, i = base, 2
            while new in self._used:
                new, i = f"{base}-{i}", i + 1
            self._used.add(new)
            self._ids[old] = new
        return self._ids[old]

    # ---- top level

    def run(self) -> dict[str, Any]:
        self._index_links()
        tabs = [i for i in self.items if i["type"] == "tab"]
        subflows = [i for i in self.items if i["type"] == "subflow"]
        out_tabs = []
        for tab in tabs:
            nodes, edges = self.graph(str(tab["id"]))
            out = {"id": self.nid(tab["id"]), "label": str(tab.get("label") or "Flow")[:200], "nodes": nodes, "edges": edges}
            if tab.get("disabled"):
                out["disabled"] = True  # imported as it was: kept, not started
            groups = self.groups(str(tab["id"]), {n["id"] for n in nodes})
            if groups:
                out["groups"] = groups
            out_tabs.append(out)
        out_subflows = []
        for sf in subflows:
            try:
                out_subflows.append(self.subflow(sf))
            except Exception as exc:  # noqa: BLE001 - a malformed subflow must not abort the import
                self.report.add("warning", sf, f"subflow skipped: could not convert ({type(exc).__name__}: {exc})")
        defs = [
            SubflowDef(id=s["id"], label=s["label"], nodes=[NodeDef(id=n["id"], type=n["type"], flow_id=s["id"], config={}) for n in s["nodes"]])
            for s in out_subflows
        ]
        if cycle := find_cycle(defs):
            names = {s["id"]: s["label"] for s in out_subflows}
            raise ValueError(f"a subflow of this export contains itself: {' → '.join(names[i] for i in cycle)}")
        self._wire_brokers([*out_tabs, *out_subflows], {s["id"] for s in out_subflows})
        known = {"tab", "subflow"} | CONFIG_TYPES
        orphans = [i for i in self.items if i["type"] not in known and not i.get("z")]
        if orphans:
            self.report.add("info", None, f"{len(orphans)} configuration or global node(s) without a flow ignored")
        return {
            "tabs": out_tabs,
            "subflows": out_subflows,
            "report": self.report.items,
            "stats": {
                "tabs": len(out_tabs),
                "subflows": len(out_subflows),
                "nodes": sum(len(t["nodes"]) for t in out_tabs + out_subflows),
                "warnings": sum(1 for r in self.report.items if r["level"] == "warning"),
            },
        }

    def _wire_brokers(self, graphs: list[dict[str, Any]], subflow_ids: set[str]) -> None:
        """MQTT nodes carry their broker as text so far: make them broker nodes and service wires."""
        from ..servers import BROKER_TYPE, GraphNode, migrate_brokers

        views = {
            g["id"]: [GraphNode(n["id"], n["type"], n.get("x", 0), n.get("y", 0), n["config"]) for n in g["nodes"]]
            for g in graphs
        }
        result = migrate_brokers(((g["id"], views[g["id"]]) for g in graphs), self._used, subflow_ids, self.broker_of)
        for g in graphs:
            for v in views[g["id"]]:
                for slot, sid in v.uses.items():
                    g["edges"].append({"source": sid, "target": v.id, "service": slot})
            for new in result.added.get(g["id"], []):
                config = dict(new.config)
                if new.type == BROKER_TYPE:
                    config.update(self.broker_options.get(result.groups.get(new.id, ""), {}))
                g["nodes"].append({"id": new.id, "type": new.type, "x": new.x, "y": new.y, "config": config})

    def groups(self, z: str, ids: set[str]) -> list[dict[str, Any]]:
        """The groups of a tab: a frame around their nodes, those of the groups inside them included."""

        def inside(g: dict[str, Any], seen: set[str]) -> list[str]:
            found: list[str] = []
            for old in _items(g.get("nodes")):
                item = self.by_id.get(str(old))
                if item is None or str(old) in seen:
                    continue
                seen.add(str(old))
                if item["type"] == "group":
                    found += inside(item, seen)
                else:
                    found.append(self.nid(old))
                    if item["type"] == "link out" and not _is_return(item):
                        found += [new for new, _ in self._link_plan(item)[1:]]
            return found

        out = []
        for g in self._groups_by_z.get(z, []):
            nodes = [n for n in dict.fromkeys(inside(g, {str(g["id"])})) if n in ids]
            if not nodes:
                continue
            style = g.get("style") if isinstance(g.get("style"), dict) else {}
            color = next(
                (c for c in (style.get("fill"), style.get("stroke")) if isinstance(c, str) and _HEX.match(c) and c.lower() != "#999999"),
                "",
            )
            out.append({"id": self.nid(g["id"]), "label": str(g.get("name") or "")[:200], "color": color.lower(), "nodes": nodes})
        return out

    def members(self, z: str) -> list[dict[str, Any]]:
        if self._by_z is None:  # once for all tabs: a per-tab scan of every item is quadratic
            self._by_z = {}
            for i in self.items:
                if i["type"] not in CONFIG_TYPES and i["type"] != "tab":
                    self._by_z.setdefault(str(i.get("z")), []).append(i)
        return self._by_z.get(z, [])

    def graph(self, z: str, extra_wires: dict[str, dict[int, list[str]]] | None = None) -> tuple[list, list]:
        """Nodes and edges of one tab or subflow. `extra_wires[old id][output]` adds targets (subflow ports)."""
        members = self.members(z)
        nodes, edges = [], []
        for m in members:
            if m["type"] in DISSOLVED:
                continue
            converted = self.node(m)
            if converted is None:
                continue
            added = [converted]
            if m["type"] == "link out" and not _is_return(m):
                added += self._link_copies(m, converted)
            if m.get("d"):
                for n in added:
                    n["disabled"] = True  # imported as it was: kept, not started
            nodes += added
            wires = [list(_items(w)) for w in _items(m.get("wires"))]
            for out, extra in (extra_wires or {}).get(str(m["id"]), {}).items():
                while len(wires) <= out:
                    wires.append([])
                wires[out] += extra
            dropped = [out for out in range(MAX_FN_OUTPUTS, len(wires)) if wires[out]]
            if dropped:
                self.report.add("warning", m, f"wires from output {dropped[0] + 1} on dropped: Wirefly allows {MAX_FN_OUTPUTS} outputs")
            for out, targets in enumerate(wires[:MAX_FN_OUTPUTS]):
                seen: set[str] = set()
                for t in self.resolve(targets, m):
                    if t not in seen:
                        seen.add(t)
                        edges.append({"source": converted["id"], "output": out, "target": t})
        return nodes, edges

    def resolve(self, targets: list[Any], src: dict[str, Any]) -> list[str]:
        """New ids of the nodes `targets` lead to, going through junctions.

        Iterative, and each node is expanded once per call: long junction chains stay linear. A link out that
        reaches several link ins leads to all of the Link out nodes it became.
        """
        out: list[str] = []
        seen: set[str] = set()
        stack = [str(t) for t in reversed(targets)]
        while stack:
            t = stack.pop()
            if t in seen:
                continue
            seen.add(t)
            if t.startswith("@port:"):  # subflow output port (see subflow())
                out.append(t[len("@port:") :])
                continue
            node = self.by_id.get(t)
            if node is None:
                continue
            if not self._live(node):
                self.report.add("warning", src, "a wire to a node that is not imported (no flow): dropped")
                continue
            if node["type"] == "junction":
                stack += [str(x) for x in reversed(_first(node.get("wires")))]
            elif node["type"] == "link out" and not _is_return(node):
                out += [new for new, _ in self._link_plan(node)]
            else:
                out.append(self.nid(t))
        return out

    def _live(self, node: dict[str, Any]) -> bool:
        """True when the node is converted: not a configuration node, in a tab or subflow (disabled ones too)."""
        return node["type"] not in CONFIG_TYPES and node["type"] != "tab" and str(node.get("z")) in self._containers

    def _index_links(self) -> None:
        """The imported tabs and subflows, and the channel of each link in that is imported.

        Channels follow export order: a name is kept as it is by its first link in, the other ones with the
        same name get `name-2`, `name-3`…; unnamed link ins get `link-1`, `link-2`… Taken names are skipped.
        """
        self._containers = {str(i["id"]) for i in self.items if i["type"] in ("tab", "subflow")}
        names = [
            (str(i["id"]), i.get("name").strip() if isinstance(i.get("name"), str) else "")
            for i in self.items
            if i["type"] == "link in" and self._live(i)
        ]
        taken: set[str] = set()

        def claim(channel: str) -> str:
            taken.add(channel)
            return channel

        for old, name in names:  # first, each name as it is
            if name and name not in taken:
                self.link_channels[old] = claim(name)
        for old, name in names:  # then the repeated names, with a suffix
            if name and old not in self.link_channels:
                k = 2
                while f"{name}-{k}" in taken:
                    k += 1
                self.link_channels[old] = claim(f"{name}-{k}")
        for old, _ in names:  # then the unnamed ones
            if old not in self.link_channels:
                k = 1
                while f"link-{k}" in taken:
                    k += 1
                self.link_channels[old] = claim(f"link-{k}")

    def _known_links(self, m: dict[str, Any], what: str) -> list[str]:
        """The link ins a link out or link call names (Node-RED ids), in order, without repeats; the others are reported."""
        found: list[str] = []
        seen: set[str] = set()
        for raw in _items(m.get("links")):
            t = str(raw)
            if t in self.link_channels:
                if t not in seen:
                    seen.add(t)
                    found.append(t)
                continue
            node = self.by_id.get(t)
            if node is not None and node["type"] == "link in":
                self.report.add("warning", m, f"{what} to {t!r} ignored: that link in is not imported")
            else:
                self.report.add("warning", m, f"{what} to {t!r} ignored: it is not a link in of this project")
        return found

    def _link_plan(self, m: dict[str, Any]) -> list[tuple[str, str]]:
        """The Link out nodes one Node-RED link out becomes, as (new id, channel): one for each link in it reaches.

        The first keeps the converted id, the others get `<id>-2`, `<id>-3`… A link out that reaches none keeps an
        empty channel. Computed once, whichever of the link out and of the wires into it is converted first.
        """
        old = str(m["id"])
        if old not in self._link_plans:
            found = self._known_links(m, "link out")
            first = self.nid(old)
            if not found:
                self.report.add("warning", m, "no link in is reached: the Link out keeps an empty channel")
                plan = [(first, "")]
            else:
                plan = [(first, self.link_channels[found[0]])]
                for k, target in enumerate(found[1:], start=2):
                    plan.append((self._fresh_id(first, k), self.link_channels[target]))
                if len(found) > 1:
                    self.report.add("info", m, f'"link out" to {len(found)} link in nodes: one Link out per target')
            self._link_plans[old] = plan
        return self._link_plans[old]

    def _fresh_id(self, base: str, k: int) -> str:
        """`<base>-<k>`, or the next free suffix when that id is taken; reserved for the node that gets it."""
        new = f"{base}-{k}"
        while new in self._used:
            k += 1
            new = f"{base}-{k}"
        self._used.add(new)
        return new

    def _link_copies(self, m: dict[str, Any], converted: dict[str, Any]) -> list[dict[str, Any]]:
        """The extra Link out nodes of a link out that reaches several link ins: same settings, one per target, 30 px apart."""
        return [
            {**converted, "id": new, "y": converted["y"] + 30 * n, "config": {**converted["config"], "channel": channel}}
            for n, (new, channel) in enumerate(self._link_plan(m)[1:], start=1)
        ]

    # ---- subflows

    def subflow(self, sf: dict[str, Any]) -> dict[str, Any]:
        sid = str(sf["id"])
        extra: dict[str, dict[int, list[str]]] = {}
        port_nodes = []
        in_targets: list[str] = []
        for i, port in enumerate(_dicts(sf.get("in"))):
            in_id = self.nid(f"{sid}-in")
            for w in _dicts(port.get("wires")):
                in_targets.append(str(w.get("id")))
            if i:  # wires of extra inputs are merged into the single input port
                self.report.add("warning", sf, "only one subflow input is supported: inputs merged")
                continue
            port_nodes.append(
                {"id": in_id, "type": "subflow-in", "x": _pos(port, 60)[0], "y": _pos(port)[1], "config": {}}
            )
        out_ids = []
        for i, port in enumerate(_dicts(sf.get("out"))):
            out_id = self.nid(f"{sid}-out{i + 1}")
            out_ids.append(out_id)
            port_nodes.append(
                {"id": out_id, "type": "subflow-out", "x": _pos(port, 60)[0], "y": _pos(port)[1], "config": {"port": i + 1}}
            )
            for w in _dicts(port.get("wires")):
                src = str(w.get("id"))
                if src == sid:  # the subflow's own input wired straight to this output
                    in_targets.append(f"@port:{out_id}")
                else:
                    try:
                        src_port = int(w.get("port", 0))
                    except (TypeError, ValueError):
                        src_port = -1
                    if not 0 <= src_port < MAX_FN_OUTPUTS:
                        self.report.add("warning", sf, f"output wire from port {w.get('port')!r} ignored")
                        continue
                    extra.setdefault(src, {}).setdefault(src_port, []).append(f"@port:{out_id}")
        if sf.get("status"):
            self.report.add("warning", sf, "the subflow status port is not supported")
        nodes, edges = self.graph(sid, extra)
        if _dicts(sf.get("in")):
            in_id = self.nid(f"{sid}-in")
            for t in self.resolve(in_targets, sf):
                edges.append({"source": in_id, "output": 0, "target": t})
        params = []
        names = self.param_names(sf)
        for i, e in enumerate(_dicts(sf.get("env"))):
            ptype = {"str": "str", "num": "num", "bool": "bool"}.get(e.get("type"), "str")
            if e.get("type") not in ("str", "num", "bool"):
                self.report.add("warning", sf, f"parameter {e.get('name')!r} of type {e.get('type')!r} imported as text")
            default = _param_value(e.get("value", ""), ptype)
            name = names[i]
            params.append({"name": name, "label": str(e.get("name") or ""), "type": ptype, "default": default})
        return {
            "id": self.nid(sid),
            "label": str(sf.get("name") or "Subflow")[:200],
            "description": str(sf.get("info") or ""),
            "icon": "boxes",
            "params": params,
            "nodes": port_nodes + nodes,
            "edges": edges,
        }

    # ---- one node

    def node(self, m: dict[str, Any]) -> dict[str, Any] | None:
        t = str(m["type"])
        name = "_subflow_instance" if t.startswith("subflow:") else HANDLERS.get(t)
        try:
            result = getattr(self, name)(m) if name else self._placeholder(m, f"no Wirefly equivalent for “{t}”")
        except Exception as exc:  # noqa: BLE001 - odd settings must not abort the whole import
            result = self._placeholder(m, f"could not convert ({type(exc).__name__}: {exc})")
        if result is None:
            return None
        type_, config = result
        if type_ == "function":
            try:
                compile(config["code"], "<import>", "exec")
            except (SyntaxError, ValueError) as exc:  # defence in depth: never import broken Python
                self.report.add("warning", m, f"generated code was invalid ({exc}): replaced by an empty placeholder")
                config = {**config, "code": "def on_message(msg, send):\n    return None\n"}
        if m.get("name"):
            config = {"name": str(m["name"])[:200], **config}
        return {
            "id": self.nid(m["id"]),
            "type": type_,
            "x": _pos(m)[0],
            "y": _pos(m)[1],
            "config": config,
        }

    def _placeholder(self, m: dict[str, Any], why: str) -> tuple[str, dict[str, Any]]:
        self.report.add("warning", m, f"{why}: replaced by a Function placeholder to rewrite")
        settings = {k: v for k, v in m.items() if k not in ("id", "z", "x", "y", "wires", "g")}
        code = "\n".join(
            [
                f"# Imported from Node-RED: a “{_one_line(m['type'])}” node, which Wirefly has no equivalent for.",
                "# Until it is rewritten, it drops every message.",
                "#",
                _comment_block("Original settings:", json.dumps(settings, indent=2, ensure_ascii=False)),
                "",
                "",
                "async def on_start():",
                f'    node.status("yellow", {("to rewrite: " + m["type"])!r})',
                "",
                "",
                "def on_message(msg, send):",
                "    return None",
                "",
            ]
        )
        return "function", {"code": code, "outputs": min(MAX_FN_OUTPUTS, max(1, len(_items(m.get("wires")))))}

    def _python(self, m: dict[str, Any], header: str, body: list[str], imports: set[str], outputs: int) -> tuple[str, dict[str, Any]]:
        outputs = min(outputs, MAX_FN_OUTPUTS)
        lines = [f"# Imported from Node-RED: {header}"]
        lines += [f"import {i}" for i in sorted(imports | {"operator"})]
        lines += ["", "", _FN_PROLOGUE, "", "def on_message(msg, send):"] + [f"    {line}" if line else "" for line in body]
        return "function", {"code": "\n".join(lines) + "\n", "outputs": max(1, outputs)}

    # common

    def _inject(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        props = {p.get("p"): p for p in _dicts(m.get("props"))}
        payload = props.get("payload", {"v": m.get("payload", ""), "vt": m.get("payloadType", "date")})
        value, vt = payload.get("v", m.get("payload", "")), payload.get("vt", m.get("payloadType", "str"))
        text = self._payload_text(m, vt, value)
        extra = set(props) - {"payload", "topic"}
        if extra:
            self.report.add("warning", m, f"extra properties {sorted(extra)} are not supported")
        cfg: dict[str, Any] = {"payload": text, "topic": str(m.get("topic") or props.get("topic", {}).get("v") or "")}
        if m.get("crontab"):
            try:
                cfg["cron"] = cronlib.parse(str(m["crontab"])).text
                cfg["repeat"] = "cron"
            except cronlib.CronError as exc:
                self.report.add("warning", m, f"cron schedule {str(m['crontab'])[:80]!r} cannot be read ({exc}): no repeat")
        elif str(m.get("repeat") or "").strip():
            cfg["repeat"] = "interval"
            try:
                every = float(m["repeat"])
            except ValueError:
                every = 60.0
                self.report.add("warning", m, f"invalid repeat {m['repeat']!r}: every 60 s")
            if every > 0 and math.isfinite(every):
                if every < 0.1:
                    self.report.add("warning", m, f"repeat {m['repeat']!r} s is below the 0.1 s minimum: 0.1 s used")
                cfg["interval"] = max(0.1, every)
            else:  # Node-RED: 0 or less means no repeat
                del cfg["repeat"]
        if m.get("once"):
            cfg["once"] = True
            if m.get("onceDelay") not in (None, "", 0.1, "0.1"):
                self.report.add("warning", m, f"onceDelay {m['onceDelay']!r} is not supported: sent 0.1 s after the deploy")
        return "inject", cfg

    def _payload_text(self, m: dict[str, Any], vt: Any, value: Any) -> str:
        """The Wirefly text of a Node-RED payload of type `vt` (parse_value reads it back as that payload)."""
        if vt == "date":
            return "timestamp"
        if vt in ("num", "bool", "json"):
            return str(value)
        if vt == "str":
            return _json_text(str(value))
        self.report.add("warning", m, f"payload of type {vt!r} is not supported: sends a timestamp instead")
        return "timestamp"

    def _debug(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        complete = str(m.get("complete", "payload"))
        if complete == "true":
            output = "msg"
        elif m.get("targetType") == "jsonata":
            output = "msg.payload"
            self.report.add("warning", m, "JSONata output expression not supported: shows msg.payload")
        else:
            output = "msg." + _prop(complete)
        return "debug", {"output": output, "active": m.get("active", True) is not False, "console": bool(m.get("console") in (True, "true"))}

    def _comment(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "comment", {"text": str(m.get("info") or "")}

    def _catch(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "catch", self._scope(m)

    def _status(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "status", self._scope(m)

    def _scope(self, m: dict[str, Any]) -> dict[str, Any]:
        scope = m.get("scope")
        if m.get("uncaught"):
            self.report.add("warning", m, "“ignore errors handled by other Catch nodes” is not supported")
        if isinstance(scope, list):
            return {"scope": "selected nodes", "nodes": [self.nid(i) for i in scope if str(i) in self.by_id]}
        if scope == "group":
            self.report.add("warning", m, "group scope is not supported: watches all nodes")
        return {}

    # links and complete

    def _link_in(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "link-in", {"channel": self.link_channels.get(str(m["id"]), "")}

    def _link_out(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if _is_return(m):
            return "link-out", {"mode": "return"}
        if m.get("mode") not in (None, "link"):
            self.report.add("warning", m, f"link mode {m.get('mode')!r} is not supported: sent like a link")
        return "link-out", {"mode": "send", "channel": self._link_plan(m)[0][1]}

    def _link_call(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("linkType") == "dynamic":
            channel = ""  # the channel comes from msg.target
        else:
            found = self._known_links(m, "link call")
            if found:
                channel = self.link_channels[found[0]]
                if len(found) > 1:
                    self.report.add("warning", m, f"a link call reaches one link in: the first ({channel!r}) is used")
            else:
                channel = ""
                self.report.add("warning", m, "no link in is reached: the Link call takes its channel from msg.target")
        timeout = self._number_field(m, "timeout", 30.0)
        if timeout <= 0:
            self.report.add("warning", m, f"timeout {m.get('timeout')!r} is not above 0: 30 s instead")
            timeout = 30.0
        return "link-call", {"channel": channel, "timeout": timeout}

    def _complete(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        watched: list[str] = []
        for raw in _items(m.get("scope")):
            t = str(raw)
            if t in watched:
                continue
            node = self.by_id.get(t)
            if node is None or node["type"] in DISSOLVED or not self._live(node) or str(node.get("z")) != str(m.get("z")):
                self.report.add("warning", m, f"watched node {t!r} is not an active node of this flow: ignored")
                continue
            watched.append(t)
        if not watched:
            self.report.add("warning", m, "watches nothing: its scope has no active node of this flow")
        return "complete", {"nodes": [self.nid(t) for t in watched]}

    def param_names(self, sf: dict[str, Any]) -> list[str]:
        """Parameter names of a Node-RED subflow, valid and unique once sanitized ("a b" and "a_b"…)."""
        out: list[str] = []
        for e in _dicts(sf.get("env")):
            base = _param_name(e.get("name"))
            name, n = base, 2
            while name in out:
                name, n = f"{base}_{n}", n + 1
            out.append(name)
        return out

    def _subflow_instance(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        sid = m["type"][len("subflow:") :]
        definition = self.by_id.get(sid, {})
        env_defs = _dicts(definition.get("env"))
        renamed = {str(e.get("name")): n for e, n in zip(env_defs, self.param_names(definition))}
        names = {str(e.get("name")): e for e in env_defs}
        cfg: dict[str, Any] = {}
        for e in _dicts(m.get("env")):
            if str(e.get("name")) not in renamed:
                continue  # not a parameter of the subflow
            name = renamed[str(e.get("name"))]
            ptype = (names.get(str(e.get("name"))) or e).get("type", "str")
            ptype = ptype if ptype in ("num", "bool") else "str"
            value: Any = _param_value(e.get("value", ""), ptype)
            cfg[name] = value
        return f"subflow:{self.nid(sid)}", cfg

    # function

    def _function(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        self.report.add("warning", m, "JavaScript function: port its code to Python (kept as a comment)")
        parts = []
        for key, title in (("initialize", "On start"), ("func", "On message"), ("finalize", "On stop")):
            if str(m.get(key) or "").strip():
                parts.append(_comment_block(f"{title} (JavaScript):", m[key]))
        code = "\n".join(
            [
                "# Imported from Node-RED: port this JavaScript to Python, then remove the status line.",
                "# Until then the node drops every message.",
                "#",
                "\n#\n".join(parts) or "# (no code)",
                "",
                "",
                "async def on_start():",
                '    node.status("yellow", "to port from JavaScript")',
                "",
                "",
                "def on_message(msg, send):",
                "    return None",
                "",
            ]
        )
        try:
            outputs = max(1, int(m.get("outputs") or 1))
        except (TypeError, ValueError):
            outputs = 1
        if outputs > MAX_FN_OUTPUTS:
            self.report.add("warning", m, f"{outputs} outputs: Wirefly allows {MAX_FN_OUTPUTS}, the extra wires are dropped")
            outputs = MAX_FN_OUTPUTS
        return "function", {"code": code, "outputs": outputs}

    def _jinja(self, text: str, m: dict[str, Any]) -> str:
        """A mustache text as Jinja2: `{{x}}` and `{{{x}}}` become `{{ x }}`, `msg.` is dropped from names.

        Sections, inverted sections, partials and comments have no Jinja2 equivalent here: their tags are
        removed, and the sections and partials are reported.
        """
        if re.search(r"\{\{\s*[#^/>]", text):
            self.report.add("warning", m, "Mustache sections and partials are not supported: their tags are removed (rewrite them with Jinja2, e.g. {% for %} or {% if %})")
        text = re.sub(r"\{\{\{\s*([^}]+?)\s*\}\}\}", r"{{ \1 }}", text)
        text = re.sub(r"\{\{\s*[#^/>!][^}]*\}\}", "", text)
        text = re.sub(r"\{\{\s*([^{][^}]*?)\s*\}\}", r"{{ \1 }}", text)
        return re.sub(r"\{\{ msg\.", "{{ ", text)

    def _template(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        text = str(m.get("template") or "")
        if m.get("syntax", "mustache") == "mustache":
            text = self._jinja(text, m)
        if str(m.get("field") or "payload") != "payload" or m.get("fieldType", "msg") != "msg":
            self.report.add("warning", m, f"output property {m.get('field')!r} not supported: sets payload")
        fmt = {"json": "json", "yaml": "yaml"}.get(str(m.get("output")), "text")
        return "template", {"template": text, "format": fmt}

    # logic

    def _switch(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        rules = _dicts(m.get("rules"))
        ptype = m.get("propertyType", "msg")
        simple_ops = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "eq": "==", "neq": "!=", "cont": "contains", "regex": "regex"}
        if ptype == "msg" and not _list_index(m.get("property")) and 1 <= len(rules) <= 2 and rules[0].get("t") in simple_ops and (len(rules) == 1 or rules[1].get("t") == "else"):
            r = rules[0]
            ok = (r["t"] in ("cont", "regex") and r.get("vt", "str") in ("str", "re")) or (
                r["t"] not in ("cont", "regex") and r.get("vt") == "num" and _is_number(r.get("v"))
            )
            if r["t"] == "regex" and not _compiles(str(r.get("v", "")), regex):  # Wirefly's engine refuses it
                ok = False
            if ok and not r.get("case"):
                return "switch", {"property": "msg." + _prop(m.get("property")), "operator": simple_ops[r["t"]], "value": str(r.get("v", "")), "otherwise": len(rules) == 2}
        return self._switch_python(m, rules, ptype)

    def _switch_python(self, m: dict[str, Any], rules: list[dict[str, Any]], ptype: str) -> tuple[str, dict[str, Any]]:
        imports: set[str] = {"copy"}
        if len(rules) > MAX_FN_OUTPUTS:
            self.report.add("warning", m, f"{len(rules)} rules: only the first {MAX_FN_OUTPUTS} are converted (Wirefly allows {MAX_FN_OUTPUTS} outputs)")
            rules = rules[:MAX_FN_OUTPUTS]
        prop = str(m.get("property") or "payload")
        get = {"msg": f"_get(msg, {_prop(prop)!r})", "flow": f"flow.get({prop!r})", "global": f"global_.get({prop!r})"}.get(ptype)
        if get is None:
            get, more = _typed(prop, ptype, self.report, m)
            imports |= more
        checkall = str(m.get("checkall", "true")) == "true"
        body = [f"value = {get}", f"out = [None] * {len(rules)}", "matched = False", ""]
        for i, r in enumerate(rules):
            cond, more = self._condition(m, r)
            imports |= more
            body.append(_one_line(f"# rule {i + 1}: {r.get('t')} {r.get('v', '')!r}"[:100]))
            body.append(f"if {cond}:" if r.get("t") != "else" else "if not matched:")
            body.append("    out[%d] = copy.deepcopy(msg) if matched else msg" % i)
            body.append("    matched = True")
            if not checkall:
                body.append("    return out")
        body.append("return out")
        header = f"a Switch node with {len(rules)} rules, converted to Python"
        self.report.add("info", m, "Switch with several rules converted to a Function node (Python)")
        return self._python(m, header, body, imports, len(rules))

    def _condition(self, m: dict[str, Any], r: dict[str, Any]) -> tuple[str, set[str]]:
        t = r.get("t")
        ops = {"eq": "==", "neq": "!=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
        if t in ops:
            v, imp = _typed(r.get("v"), r.get("vt"), self.report, m)
            return f"_test(value, {ops[t]!r}, {v})", imp
        if t == "btwn":
            lo, i1 = _typed(r.get("v"), r.get("vt"), self.report, m)
            hi, i2 = _typed(r.get("v2"), r.get("v2t"), self.report, m)
            return f"_test(value, '>=', {lo}) and _test(value, '<=', {hi})", i1 | i2
        if t == "cont":
            v, imp = _typed(r.get("v"), r.get("vt"), self.report, m)
            return f"isinstance(value, str) and str({v}) in value", imp
        if t == "regex":
            pattern = str(r.get("v", ""))
            if not _compiles(pattern, re):
                self.report.add("warning", m, f"invalid regular expression {pattern!r}: the rule never matches")
                return "False", set()
            flags = ", re.IGNORECASE" if r.get("case") else ""
            return f"isinstance(value, str) and re.search({pattern!r}, value{flags}) is not None", {"re"}
        simple = {
            "true": "value is True",
            "false": "value is False",
            "null": "value is None",
            "nnull": "value is not None",
            "empty": "value in ('', [], {})",
            "nempty": "isinstance(value, (str, list, dict)) and len(value) > 0",
        }
        if t in simple:
            return simple[t], set()
        if t == "istype":
            py = {"string": "str", "number": "(int, float)", "boolean": "bool", "array": "list", "object": "dict", "null": "type(None)", "buffer": "bytes", "json": "str"}
            return f"isinstance(value, {py.get(str(r.get('v')), 'object')})", set()
        if t == "hask":
            v, imp = _typed(r.get("v"), r.get("vt"), self.report, m)
            return f"isinstance(value, dict) and {v} in value", imp
        if t == "else":
            return "not matched", set()
        self.report.add("warning", m, f"switch rule {t!r} not supported: never matches")
        return "False", set()

    def _python_replacement(self, text: str, pattern: str, m: dict[str, Any]) -> str:
        """A JavaScript replacement text ("$1", "$&", "$$") as the replacement of Python's re.sub ("\\g<1>")."""
        if re.search(r"\$[`'<]", text):
            self.report.add("warning", m, "replacement patterns $`, $' and $<name> are not supported: kept as text")
        try:
            groups: int | None = re.compile(pattern).groups
        except (re.error, OverflowError, RecursionError):
            groups = None  # a pattern only JavaScript reads: any group number is accepted

        def expand(found: re.Match[str]) -> str:
            token = found.group(1)
            if token == "$":
                return "$"
            if token == "&":
                return r"\g<0>"
            n = int(token)
            if n >= 1 and (groups is None or n <= groups):
                return rf"\g<{n}>"
            return found.group(0)  # no such group: JavaScript keeps the text

        return re.sub(r"\$(\$|&|\d)", expand, text.replace("\\", "\\\\"))  # backslashes are literal in both

    def _change(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        rules = _dicts(m.get("rules"))
        if not rules and m.get("action"):  # very old format
            rules = [{"t": m.get("action"), "p": m.get("property"), "to": m.get("to"), "from": m.get("from")}]
        if len(rules) == 1 and rules[0].get("pt", "msg") == "msg" and not _list_index(rules[0].get("p")):
            r = rules[0]
            prop = "msg." + _prop(r.get("p"))
            if r["t"] == "delete":
                return "change", {"action": "delete", "property": prop}
            if r["t"] == "move" and r.get("tot", "msg") == "msg" and not _list_index(r.get("to")):
                return "change", {"action": "move", "property": prop, "to": "msg." + _prop(r.get("to"))}
            if r["t"] == "set" and r.get("tot", "str") in ("str", "num", "bool", "json"):
                to = r.get("to", "")
                return "change", {"action": "set", "property": prop, "to": _json_text(str(to)) if r.get("tot", "str") == "str" else str(to)}
            if r["t"] == "change" and r.get("fromt", "str") == "str" and r.get("tot", "str") == "str":
                return "change", {"action": "change", "property": prop, "search": str(r.get("from", "")), "to": str(r.get("to", ""))}
        imports: set[str] = set()
        body: list[str] = []
        for r in rules:
            t, pt, p = r.get("t"), r.get("pt", "msg"), str(r.get("p") or "payload")
            target = {"msg": ("_get(msg, %r)" % _prop(p)), "flow": f"flow.get({p!r})", "global": f"global_.get({p!r})"}.get(pt, "None")

            def assign(expr: str, pt: str = pt, p: str = p) -> str:
                if pt == "flow":
                    return f"flow.set({p!r}, {expr})"
                if pt == "global":
                    return f"global_.set({p!r}, {expr})"
                return f"_set(msg, {_prop(p)!r}, {expr})"

            body.append(_one_line(f"# {t} {pt}.{p}"))
            if t == "set":
                v, imp = _typed(r.get("to"), r.get("tot"), self.report, m)
                imports |= imp
                body.append(assign(v))
            elif t == "delete":
                body.append(
                    {"flow": f"flow.delete({p!r})", "global": f"global_.delete({p!r})"}.get(pt, f"_delete(msg, {_prop(p)!r})")
                )
            elif t == "move":
                body.append(f"_moved = {target}")
                body.append({"flow": f"flow.delete({p!r})", "global": f"global_.delete({p!r})"}.get(pt, f"_delete(msg, {_prop(p)!r})"))
                tot, to = r.get("tot", "msg"), str(r.get("to") or "payload")
                body.append(assign("_moved", tot, to))
            elif t == "change":
                frm, i1 = _typed(r.get("from"), r.get("fromt"), self.report, m)
                to, i2 = _typed(r.get("to"), r.get("tot"), self.report, m)
                imports |= i1 | i2
                body.append(f"_current = {target}")
                if r.get("fromt") == "re":
                    imports.add("re")
                    replacement = self._python_replacement(str(r.get("to", "")), str(r.get("from", "")), m)
                    body.append("if isinstance(_current, str):")
                    body.append(f"    {assign(f're.sub({frm}, {replacement!r}, _current)')}")
                else:
                    body.append(f"if isinstance(_current, str) and isinstance({frm}, str):")
                    body.append(f"    {assign(f'_current.replace({frm}, str({to}))')}")
                    body.append(f"elif _current == {frm}:")
                    body.append(f"    {assign(to)}")
            else:
                self.report.add("warning", m, f"change rule {t!r} not supported")
                body.append(f"# TODO: Node-RED rule {t!r} not converted")
        body.append("return msg")
        self.report.add("info", m, "Change node converted to a Function node (Python)")
        return self._python(m, f"a Change node with {len(rules)} rule(s), converted to Python", body, imports, 1)

    def _range(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        def f(key: str, default: float) -> float:
            try:
                value = float(m.get(key, default))
                if math.isfinite(value):
                    return value
            except (TypeError, ValueError):
                pass
            self.report.add("warning", m, f"invalid {key} {m.get(key)!r}: {default} instead")
            return default

        if m.get("action") == "roll":
            self.report.add("warning", m, "“wrap” mode not supported: clamps instead")
        if str(m.get("property") or "payload") != "payload":
            self.report.add("warning", m, f"property {m.get('property')!r} not supported: uses payload")
        return "range", {
            "from_min": f("minin", 0), "from_max": f("maxin", 1023), "to_min": f("minout", 0), "to_max": f("maxout", 100),
            "clamp": m.get("action") in ("clamp", "roll"), "round": bool(m.get("round")),
        }  # fmt: skip

    def _delay(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        pause = m.get("pauseType", "delay")
        if pause == "rate":
            rate = float(m.get("rate") or 1)
            per = _units(m.get("nbRateUnits") or 1, (m.get("rateUnits") or "second") + "s")
            if m.get("drop"):
                self.report.add("info", m, "rate limit drops intermediate messages")
            return "delay", {"mode": "rate limit", "seconds": max(0.001, per / max(rate, 1e-9))}
        if pause != "delay":
            self.report.add("warning", m, f"delay mode {pause!r} not supported: fixed delay instead")
        return "delay", {"mode": "delay", "seconds": max(0.0, _units(m.get("timeout", 1), m.get("timeoutUnits")))}

    def _trigger(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        def val(v: Any, vt: str | None) -> str:
            if vt in ("str", None):
                return _json_text(str(v))
            if vt in ("num", "bool", "json"):
                return str(v)
            self.report.add("warning", m, f"trigger value of type {vt!r} not supported")
            return str(v)

        if m.get("extend") or m.get("reset") or m.get("bytopic") == "topic":
            self.report.add("warning", m, "extend / reset / per-topic options are not supported")
        unit = {"ms": 0.001, "s": 1, "min": 60, "hr": 3600}.get(str(m.get("units") or "s"), 1)
        try:
            after = float(m.get("duration", 5)) * unit
        except (TypeError, ValueError):
            after = 5.0
        if after <= 0:
            self.report.add("warning", m, "“wait to be reset” / zero duration not supported: 5 s instead")
            after = 5.0
        return "trigger", {"first": val(m.get("op1", "1"), m.get("op1type")), "then": val(m.get("op2", "0"), m.get("op2type")), "after": after}

    def _rbe(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        func = m.get("func", "rbe")
        if func in ("rbe", "rbei"):
            return "filter", {"mode": "on change"}
        gap = str(m.get("gap") or "0")
        if "%" in gap or func == "narrowband" or func == "narrowbandEq":
            self.report.add("warning", m, f"filter mode {func!r} / gap {gap!r} approximated by a deadband")
        try:
            band = float(gap.rstrip("%"))
        except ValueError:
            band = math.nan
        if not math.isfinite(band):
            self.report.add("warning", m, f"gap {gap!r} is not a number: 0.5 instead")
            band = 0.5
        elif band < 0:
            self.report.add("warning", m, f"negative gap {gap!r}: its absolute value is used")
            band = abs(band)
        return "filter", {"mode": "deadband", "band": band}

    # field helpers of the parsers and sequence nodes: each returns a valid value, warns when it had to replace one

    def _text_field(self, m: dict[str, Any], key: str, default: str) -> str:
        """A text field: missing takes `default`; a number is written as text; anything else is reported."""
        value = m.get(key)
        if value is None:
            return default
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            return str(value)
        self.report.add("warning", m, f"invalid {key} {value!r}: {default!r} instead")
        return default

    def _choice(self, m: dict[str, Any], key: str, options: dict[str, str], default: str) -> str:
        """A Node-RED choice mapped to Wirefly's value; a missing one takes `default`, an unknown one is reported."""
        value = m.get(key)
        if value is None:
            return default
        if isinstance(value, str) and value in options:
            return options[value]
        self.report.add("warning", m, f"{key} {value!r} is not supported: {default!r} is used instead")
        return default

    def _amount(self, m: dict[str, Any], key: str, default: float, cast: Any, least: float) -> Any:
        """A number Node-RED keeps as text (`"5"`, `""`): below `least` it is raised to `least`, with a warning."""
        value = self._number_field(m, key, float(default))
        if value < least:
            self.report.add("warning", m, f"{key} {m.get(key)!r} is below {least:g}: {least:g} instead")
            value = least
        return cast(value)

    def _json(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("schema") not in (None, ""):
            self.report.add("warning", m, "schema is not supported: the JSON is not checked against it")
        action = self._choice(m, "action", {"": "auto", "obj": "to object", "str": "to text"}, "auto")
        return "json", {
            "property": _prop(m.get("property")),
            "action": action,
            "pretty": _flag(m.get("pretty"), False),
        }

    def _yaml(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "yaml", {"property": _prop(m.get("property")), "action": "auto"}

    def _xml(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "xml", {
            "property": _prop(m.get("property")),
            "action": "auto",
            "attr_key": self._text_field(m, "attr", "$") or "$",
            "text_key": self._text_field(m, "chr", "_") or "_",
        }

    def _csv_separator(self, m: dict[str, Any]) -> str:
        sep = self._text_field(m, "sep", ",")
        if sep == "\t":  # a real tab, as Node-RED stores the choice: Wirefly reads the escape \t
            return "\\t"
        if len(unescape(sep)) == 1:
            return sep
        self.report.add("warning", m, f"separator {sep!r} is not one character: ',' instead")
        return ","

    def _csv(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("quo") not in (None, '"'):
            self.report.add("warning", m, f"quote character {m.get('quo')!r} is not supported: '\"' is used")
        if m.get("ret") not in (None, "\n", "\\n"):  # Node-RED exports the escape, backslash + n
            self.report.add("warning", m, f"line ending {m.get('ret')!r} is not supported: a line feed is used")
        if _flag(m.get("include_null_values"), False):
            self.report.add("warning", m, "include null values is not supported: the option is ignored")
        if _flag(m.get("strict"), False):
            self.report.add("warning", m, "strict is not supported: the option is ignored")
        return "csv", {
            "columns": self._text_field(m, "temp", ""),
            "separator": self._csv_separator(m),
            "header_in": _flag(m.get("hdrin"), False),
            "skip": self._amount(m, "skip", 0, int, 0),
            "parse_numbers": _flag(m.get("strings"), True),
            "keep_empty": _flag(m.get("include_empty_strings"), False),
            "output": self._choice(m, "multi", {"one": "one message per row", "mult": "a single array"}, "one message per row"),
            "header_out": self._choice(m, "hdrout", {"none": "never", "all": "always", "once": "first message only"}, "never"),
        }

    def _html(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("outproperty") not in (None, "payload"):
            self.report.add("warning", m, f"outproperty {m.get('outproperty')!r} is not supported: the result is written to msg.payload")
        return "html", {
            "property": _prop(m.get("property")),
            "selector": self._text_field(m, "tag", ""),
            "output": self._choice(m, "ret", {"html": "html", "text": "text", "attr": "attributes"}, "html"),
            "send": self._choice(m, "as", {"single": "a single array", "multi": "one message per element"}, "a single array"),
        }

    def _split(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        kind = m.get("spltType")
        if _flag(m.get("stream"), False):
            self.report.add("warning", m, "stream is not supported: the whole message is split at once")
        out: dict[str, Any] = {}
        if kind == "len":
            out["text_by"] = "length"
            out["text_length"] = self._amount(m, "splt", 1, int, 1)
        else:
            out["text_by"] = "separator"
            if kind == "bin":
                self.report.add("warning", m, "spltType 'bin' (binary) is not supported: split at each line feed instead")
                out["separator"] = "\\n"
            elif kind not in (None, "str"):
                self.report.add("warning", m, f"spltType {kind!r} is not supported: split by the separator instead")
                out["separator"] = "\\n"
            else:
                splt = self._text_field(m, "splt", "\\n")
                if not splt:
                    self.report.add("warning", m, "splt is empty: a split needs a separator: a line feed instead")
                    splt = "\\n"
                out["separator"] = splt
        out["array_length"] = self._amount(m, "arraySplt", 1, int, 1)
        out["key_to"] = self._text_field(m, "addname", "")
        return "split", out

    def _join(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("key") not in (None, "topic"):
            self.report.add("warning", m, f"key {m.get('key')!r} is not supported: messages are joined by their msg.parts")
        if _flag(m.get("accumulate"), False):
            self.report.add("warning", m, "accumulate is not supported: the joined message is sent once complete")
        if m.get("mode") == "reduce":
            self.report.add("warning", m, "mode 'reduce' is not supported: the messages are joined as an array")
        mode = self._choice(m, "mode", {"auto": "automatic", "custom": "manual", "reduce": "manual"}, "automatic")
        if mode == "automatic":
            return "join", {"mode": "automatic"}
        if m.get("build") == "buffer":
            self.report.add("warning", m, "build 'buffer' is not supported: an array is created instead")
        build = self._choice(
            m,
            "build",
            {"array": "an array", "string": "a text", "object": "an object", "merged": "a merged object", "buffer": "an array"},
            "an array",
        )
        out: dict[str, Any] = {
            "mode": "manual",
            "property": "" if m.get("propertyType") == "full" else _prop(m.get("property")),
            "build": build,
        }
        if build == "a text":
            out["joiner"] = self._text_field(m, "joiner", "\\n")
        out["count"] = self._amount(m, "count", 0, int, 0)
        out["timeout"] = self._amount(m, "timeout", 0.0, float, 0.0)
        return "join", out

    def _jsonata_key(self, m: dict[str, Any], field: str, fallback: str) -> str:
        """A Sort key written in JSONata: a plain property path ("$.t" → "t") is kept, any other expression is refused."""
        expr = self._text_field(m, field, "").strip().removeprefix("$.")
        if expr in ("", "$"):
            return ""
        if _PLAIN_PATH.fullmatch(expr):
            return expr
        self.report.add("warning", m, f"{field} {expr!r} is a JSONata expression, not a plain property path: {fallback} is used instead")
        return ""

    def _sort(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        order = self._choice(m, "order", {"ascending": "ascending", "descending": "descending"}, "ascending")
        as_numbers = _flag(m.get("as_num"), False)
        if self._choice(m, "targetType", {"msg": "msg", "seq": "seq"}, "msg") == "seq":
            if self._choice(m, "seqKeyType", {"msg": "msg", "jsonata": "jsonata"}, "msg") == "jsonata":
                key = self._jsonata_key(m, "seqKey", "msg.payload")
            else:
                key = _prop(m.get("seqKey"))
            return "sort", {"target": "a sequence of messages", "key": key, "order": order, "as_numbers": as_numbers}
        if self._choice(m, "msgKeyType", {"elem": "elem", "jsonata": "jsonata"}, "elem") == "jsonata":
            key = self._jsonata_key(m, "msgKey", "the item itself")
        else:
            key = ""
        return "sort", {
            "target": "a list in the message", "property": _prop(m.get("target")), "key": key,
            "order": order, "as_numbers": as_numbers,
        }  # fmt: skip

    def _batch(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("mode") == "concat":
            self.report.add("warning", m, "mode 'concat' (concatenate) is not supported: messages are grouped by count instead")
            mode = "count"
        else:
            mode = self._choice(m, "mode", {"count": "count", "interval": "interval"}, "count")
        if mode == "interval":
            seconds = self._number_field(m, "interval", 10.0)
            if seconds <= 0:
                self.report.add("warning", m, f"interval {m.get('interval')!r} is not above 0: 10 s instead")
                seconds = 10.0
            if _flag(m.get("allowEmptySequence"), False):
                self.report.add("warning", m, "allow empty sequence is not supported: nothing is sent for a period without messages")
            return "batch", {"mode": "interval", "interval": seconds}
        count = self._amount(m, "count", 10, int, 1)
        if count > MAX_WAITING:
            self.report.add("warning", m, f"count {m.get('count')!r} is above {MAX_WAITING}: {MAX_WAITING} messages per group instead")
            count = MAX_WAITING
        overlap = self._amount(m, "overlap", 0, int, 0)
        if overlap >= count:
            self.report.add("warning", m, f"overlap {m.get('overlap')!r} is not below {count} messages per group: {count - 1} instead")
            overlap = count - 1
        return "batch", {"mode": "count", "count": count, "overlap": overlap}

    # network

    def _broker(self, m: dict[str, Any]) -> str:
        b = self.by_id.get(str(m.get("broker")))
        if b is None:
            self.report.add("warning", m, "broker configuration not found in the export: localhost:1883")
            b = {}
        raw = _one_line(str(b.get("broker") or "localhost")).strip()
        host = raw.removeprefix("mqtt://").removeprefix("mqtts://").strip()
        address = f"{host}:{b.get('port') or 1883}" if ":" not in host else host
        options: dict[str, Any] = {}
        if isinstance(b.get("clientid"), str) and b["clientid"].strip():
            options["client_id"] = _one_line(b["clientid"].strip())[:200]
        if b.get("usetls") is True or raw.startswith("mqtts://"):
            options["tls"] = True
        if isinstance(b.get("name"), str) and b["name"].strip():
            options["name"] = _one_line(b["name"].strip())[:200]
        with contextlib.suppress(TypeError, ValueError):
            options["keepalive"] = min(max(int(b.get("keepalive") or 60), 5), 3600)
        creds = b.get("credentials") if isinstance(b.get("credentials"), dict) else {}
        user = creds.get("user") or b.get("user")
        if isinstance(user, str) and user.strip():
            options["username"] = _one_line(user.strip())[:200]
            self.report.add("warning", m, "broker password not in the export: set it on the MQTT broker node")
        try:
            check_broker(address)
        except ValueError:
            self.report.add("warning", m, f"broker address {address!r} is not valid: localhost:1883")
            address = "localhost:1883"
        key = str(m.get("broker") or address)
        self.broker_options.setdefault(key, options)
        self.broker_of[self.nid(m["id"])] = key
        return address

    def _mqtt_in(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        out = {"auto": "auto", "auto-detect": "auto", "utf8": "string", "json": "json", "buffer": "bytes", "base64": "string"}.get(
            m.get("datatype", "auto"), "auto"
        )
        if m.get("inputs"):
            self.report.add("warning", m, "dynamic subscription is not supported")
        if m.get("datatype") == "base64":
            self.report.add("warning", m, "base64 payloads are received as text, not decoded")
        return "mqtt-in", {"broker": self._broker(m), "topic": str(m.get("topic") or "#"), "qos": self._qos(m), "output": out}

    def _mqtt_out(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "mqtt-out", {"broker": self._broker(m), "topic": str(m.get("topic") or ""), "qos": self._qos(m), "retain": str(m.get("retain")).lower() == "true"}

    def _qos(self, m: dict[str, Any]) -> int:
        raw = m.get("qos") or 0
        try:
            qos: int | None = int(raw)
        except (TypeError, ValueError):
            qos = None
        if qos in (0, 1, 2):
            return qos
        fixed = 0 if qos is None or qos < 0 else 2
        self.report.add("warning", m, f"QoS {raw!r} is not 0, 1 or 2: {fixed} instead")
        return fixed

    def _http_in(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        method = str(m.get("method") or "get").upper()
        if method not in ("GET", "POST", "PUT", "DELETE"):
            self.report.add("warning", m, f"method {method} not supported: GET instead")
            method = "GET"
        url = "/" + str(m.get("url") or "/hook").lstrip("/")
        if url.startswith("/api/"):
            self.report.add("warning", m, "/api/ is reserved by Wirefly: URL moved under /hooks")
            url = "/hooks" + url
        if re.search(r"/:\w+", url):
            self.report.add("warning", m, "route parameters (/:name) are not supported: the URL only matches literally")
        return "http-in", {"method": method, "url": url}

    def _http_response(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        status = 200
        raw = m.get("statusCode")
        if raw not in (None, ""):  # empty: the status comes from msg.statusCode, as in Wirefly
            try:
                status = int(raw)
            except (TypeError, ValueError):
                status = -1
            if not 100 <= status <= 599:
                self.report.add("warning", m, f"status code {raw!r} is not between 100 and 599: 200 instead")
                status = 200
        if m.get("headers"):
            self.report.add("warning", m, "response headers are not supported: not imported")
        return "http-response", {"status": status}

    def _http_request(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        method = str(m.get("method") or "GET").upper()
        if method not in ("GET", "POST", "PUT", "DELETE"):
            self.report.add("warning", m, f"method {method!r} not supported (use msg.method): GET instead")
            method = "GET"
        if m.get("headers"):
            self.report.add("warning", m, "request headers are not supported: not imported")
        parse = {"obj": "json", "txt": "text", "bin": "bytes"}.get(m.get("ret", "txt"), "text")
        return "http-request", {"method": method, "url": str(m.get("url") or ""), "parse": parse}

    def _websocket(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        server = self.by_id.get(str(m.get("server") or ""))
        client = self.by_id.get(str(m.get("client") or ""))
        self.report.add("info", m, "Node-RED WebSocket in/out are a single node in Wirefly: check the wiring")
        if server:
            return "websocket", {"mode": "server", "url": "/" + str(server.get("path") or "/ws").lstrip("/")}
        return "websocket", {"mode": "client", "url": str((client or {}).get("path") or "ws://localhost:8080")}

    # dashboard

    def _page(self, m: dict[str, Any]) -> str:
        group = self.by_id.get(str(m.get("group")), {})
        tab = self.by_id.get(str(group.get("tab")), {})
        return str(tab.get("name") or group.get("name") or "Home")[:60]

    def _ui_label(self, m: dict[str, Any], default: str) -> str:
        text = str(m.get("label") or m.get("title") or m.get("name") or default)
        return re.sub(r"\{\{\s*msg\.(\w+)\s*\}\}", r"{{ \1 }}", text)

    def _number_field(self, m: dict[str, Any], key: str, default: float) -> float:
        """A numeric Node-RED field: 0 is a value; a missing or empty one takes `default`, a non-number is reported."""
        value = m.get(key)
        if value is None or str(value).strip() == "":
            return default
        try:
            f = math.nan if isinstance(value, bool) else float(value)
        except (TypeError, ValueError):
            f = math.nan
        if math.isfinite(f):
            return f
        self.report.add("warning", m, f"invalid {key} {value!r}: {default:g} instead")
        return default

    def _ui_gauge(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        # Node-RED gauge: `title` is the label, `label` the unit
        label = str(m.get("title") or m.get("name") or "Gauge")
        return "ui-gauge", {
            "group": self._page(m), "label": label, "unit": str(m.get("label") or ""),
            "min": self._number_field(m, "min", 0.0), "max": self._number_field(m, "max", 100.0),
        }  # fmt: skip

    def _ui_chart(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        chart = m.get("chartType") or "line"
        kinds = {"line": "line", "bar": "bar", "horizontalBar": "hbars", "pie": "pie", "polar-area": "donut", "radar": "radar"}
        kind = kinds.get(chart, "line")
        if chart not in kinds:
            self.report.add("warning", m, f"chart type {chart!r} is not supported: drawn as a line")
        cfg: dict[str, Any] = {"group": self._page(m), "label": self._ui_label(m, "Chart"), "kind": kind}
        older, unit, points = m.get("removeOlder", 1), m.get("removeOlderUnit", 3600), m.get("removeOlderPoints")
        if str(older) != "1" or str(unit) != "3600":
            try:
                seconds = float(older) * float(unit)
            except (TypeError, ValueError):
                self.report.add("warning", m, f"removeOlder {older!r} × {unit!r} is not a duration: no time window")
            else:
                if seconds > 0:
                    cfg.update(window="duration", window_s=seconds)
        if points not in (None, ""):
            try:
                cfg["points"] = min(1000, max(2, int(float(points))))
            except (TypeError, ValueError):
                self.report.add("warning", m, f"removeOlderPoints {points!r} is not a number: 40 points kept")
        return "ui-chart", cfg

    def _ui_switch(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        def val(v: Any, vt: Any) -> str:
            if vt in ("bool", "num", "json"):
                return json.dumps(v) if not isinstance(v, str) else v.strip()
            return _json_text(str(v))

        return "ui-switch", {
            "group": self._page(m), "label": self._ui_label(m, "Switch"),
            "on": val(m.get("onvalue", True), m.get("onvalueType", "bool")),
            "off": val(m.get("offvalue", False), m.get("offvalueType", "bool")),
        }  # fmt: skip

    def _ui_slider(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return "ui-slider", {
            "group": self._page(m), "label": self._ui_label(m, "Slider"),
            "min": self._number_field(m, "min", 0.0), "max": self._number_field(m, "max", 100.0),
            "step": self._number_field(m, "step", 1.0) or 1.0,  # a step of 0 moves nothing: 1
        }  # fmt: skip

    def _ui_button(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        if m.get("topic"):
            self.report.add("warning", m, f"topic {m['topic']!r} is not kept: the button sends its label as topic")
        text = self._payload_text(m, m.get("payloadType") or "str", m.get("payload", ""))
        cfg = {"group": self._page(m), "label": self._ui_label(m, "Button"), "payload": text}
        if m.get("bgcolor"):
            cfg["color"] = str(m["bgcolor"])
        return "ui-button", cfg

    def _ui_text(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        fmt = self._jinja(str(m.get("format") or "{{msg.payload}}"), m)
        return "ui-text", {"group": self._page(m), "label": self._ui_label(m, "Text"), "format": fmt}

    def _ui_toast(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        seconds = self._number_field(m, "displayTime", 3.0)
        if seconds <= 0:
            self.report.add("warning", m, f"display time {m.get('displayTime')!r} must be above 0: 3 s instead")
            seconds = 3.0
        return "ui-notification", {"duration": seconds}

    # storage

    def _file_path(self, m: dict[str, Any], default: str, reads_msg_filename: bool) -> str:
        """The path of a file node. Only File in reads `msg.filename`; the other name sources are reported."""
        name = str(m.get("filename") or "")
        kind = m.get("filenameType") or "str"
        if kind == "str" and name:
            return name
        if kind == "msg" and reads_msg_filename and name in ("filename", "msg.filename"):
            return default  # File in takes msg.filename by itself when the message has one
        if not name:
            self.report.add("warning", m, f"no file name: {default} used")
        else:
            self.report.add("warning", m, f"file name read from {kind} {name!r} is not supported: {default} used")
        return default

    def _file(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        mode = {"true": "overwrite", "delete": "delete"}.get(str(m.get("overwriteFile")), "append")
        return "file-out", {"path": self._file_path(m, "/data/out.txt", False), "mode": mode, "newline": m.get("appendNewline", True) is not False}

    def _file_in(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        mode = {"utf8": "text", "lines": "lines", "": "bytes", "stream": "bytes"}.get(str(m.get("format", "utf8")), "text")
        return "file-in", {"path": self._file_path(m, "/data/in.txt", True), "mode": mode}

    def _exec(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        import shlex

        spawn = str(m.get("useSpawn", "false")).lower() == "true"
        command = " ".join(str(m.get(k) or "").replace("\0", "") for k in ("command", "append")).strip()
        addpay = m.get("addpay")
        append_payload = addpay is True or str(addpay).lower() in ("true", "payload")
        if append_payload and str(m.get("append") or "").strip():
            self.report.add("warning", m, "the payload is now passed after the extra arguments, not before them")
        if len(command) > 10000:  # the Exec node's limit
            return self._placeholder(m, f"command of {len(command)} characters is longer than Wirefly allows (10000)")
        try:
            if not command:
                raise ValueError("empty")
            shlex.split(command)
        except ValueError:
            self.report.add("warning", m, f"command {command!r} could not be read: replaced by `echo`")
            command = "echo"
        timeout = 0.0
        with contextlib.suppress(TypeError, ValueError):
            timeout = min(max(float(m.get("timer") or 0), 0.0), 86400.0)
        if math.isnan(timeout):
            timeout = 0.0
        if not m.get("oldrc"):
            self.report.add("info", m, "exit code output: `payload` is the code itself (Node-RED sends {code: …})")
        return "exec", {
            "command": command,
            "append_payload": append_payload,
            "shell": not spawn,
            "mode": "stream" if spawn else "wait",
            "timeout": timeout,
        }

    def _watch(self, m: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        files = [f.strip().replace("\0", "") for f in str(m.get("files") or "").split(",") if f.strip().replace("\0", "")]
        if not files:
            self.report.add("warning", m, "no file or folder to watch: watching the project folder")
            files = ["."]
        if len(files) > 1:
            self.report.add("warning", m, f"several paths watched: only {files[0]!r} is kept (add a Watch node per path)")
        return "watch", {"path": files[0][:4096], "recursive": bool(m.get("recursive") is True)}


HANDLERS = {
    "inject": "_inject", "debug": "_debug", "comment": "_comment", "catch": "_catch", "status": "_status",
    "function": "_function", "template": "_template", "switch": "_switch", "change": "_change",
    "range": "_range", "delay": "_delay", "trigger": "_trigger", "rbe": "_rbe", "filter": "_rbe", "json": "_json",
    "yaml": "_yaml", "xml": "_xml", "csv": "_csv", "html": "_html", "split": "_split", "join": "_join",
    "sort": "_sort", "batch": "_batch", "mqtt in": "_mqtt_in", "mqtt out": "_mqtt_out", "http in": "_http_in", "http response": "_http_response",
    "http request": "_http_request", "websocket in": "_websocket", "websocket out": "_websocket",
    "ui_gauge": "_ui_gauge", "ui_chart": "_ui_chart", "ui_switch": "_ui_switch", "ui_slider": "_ui_slider",
    "ui_button": "_ui_button", "ui_text": "_ui_text", "ui_toast": "_ui_toast", "file": "_file", "file in": "_file_in",
    "exec": "_exec", "watch": "_watch",
    "link in": "_link_in", "link out": "_link_out", "link call": "_link_call", "complete": "_complete",
}  # fmt: skip


def convert(data: Any, taken: set[str] | None = None) -> dict[str, Any]:
    """Convert a Node-RED export (a list of nodes, or {"flows": [...]}) to Wirefly tabs + subflows."""
    if isinstance(data, dict):
        data = data.get("flows", data.get("nodes", []))
    if not isinstance(data, list):
        raise ValueError("not a Node-RED export: expected a JSON array of nodes")
    if not any(isinstance(i, dict) and i.get("type") for i in data):
        raise ValueError("not a Node-RED export: no node found")
    conv = Converter(data, taken)
    # a selection exported without its tab (nodes with z but no tab) still imports, as a new tab
    tab_ids = {str(i["id"]) for i in conv.items if i["type"] == "tab"}
    sub_ids = {str(i["id"]) for i in conv.items if i["type"] == "subflow"}
    containers = tab_ids | sub_ids  # built once: a set union per item is quadratic with many tabs
    loose = {str(i.get("z")) for i in conv.items if i.get("z") and str(i.get("z")) not in containers}
    for z in sorted(loose):
        conv.items.append({"id": z, "type": "tab", "label": "Imported"})
        conv.by_id[z] = conv.items[-1]
    no_z = [i for i in conv.items if not i.get("z") and i["type"] not in CONFIG_TYPES | {"tab", "subflow"}]
    if no_z and not tab_ids:
        z = "imported"
        conv.items.append({"id": z, "type": "tab", "label": "Imported"})
        for i in no_z:
            i["z"] = z
    return conv.run()
