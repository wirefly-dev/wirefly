"""Server nodes: migration of flows written before they existed.

MQTT in/out nodes used to hold their broker as a `broker: "host:port"` setting. They now take an
MQTT broker node on their service port. `migrate_brokers` rewrites such flows: one broker node per
address (in the first tab that uses it), a shortcut to it in the other tabs, the service wires, and
the old setting removed. Already-migrated flows are left alone, so it can run on every load.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("wirefly.servers")

MQTT_CONSUMERS = ("mqtt-in", "mqtt-out")
BROKER_TYPE = "mqtt-broker"
REF_TYPE = "server-ref"


@dataclass
class GraphNode:
    """The parts of a node the migration reads and writes (adapted from NodeDef or API dicts)."""

    id: str
    type: str
    x: float
    y: float
    config: dict[str, Any]
    uses: dict[str, str] = field(default_factory=dict)


@dataclass
class Migration:
    added: dict[str, list[GraphNode]] = field(default_factory=dict)  # graph id -> new server / shortcut nodes
    changed: int = 0  # consumers rewired
    groups: dict[str, str] = field(default_factory=dict)  # new broker node id -> its group key

    def __bool__(self) -> bool:
        return self.changed > 0


def _slug(address: str) -> str:
    host = address.split(":")[0].strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", host).strip("-")
    return s[:40] or "broker"


def _unique(base: str, taken: set[str]) -> str:
    candidate, n = base, 2
    while candidate in taken:
        candidate = f"{base}-{n}"
        n += 1
    taken.add(candidate)
    return candidate


def migrate_brokers(
    graphs: Iterable[tuple[str, list[GraphNode]]],
    taken: set[str],
    subflow_ids: set[str] | None = None,
    groups: dict[str, str] | None = None,
) -> Migration:
    """Rewrite the MQTT nodes of `graphs` (in order: tabs, then subflows) to use broker nodes.

    Mutates the consumers (config, uses); returns the nodes to add per graph. `taken` holds every
    node id of the project and receives the new ones. The shared broker of an address lives in the
    first tab using it; a subflow refers to it through a shortcut, or — when no tab uses that address —
    gets a broker of its own (a subflow's nodes are copied into each instance, so a broker inside it
    cannot be shared with other graphs).

    Consumers share a broker node when they have the same address, or — with `groups` (consumer id
    -> key) — the same key: two Node-RED brokers on one address with different logins stay two.
    """
    subflow_ids = subflow_ids or set()
    graphs = list(graphs)
    result = Migration()
    groups = groups or {}
    home: dict[str, str] = {}  # group key -> shared broker node id (in a tab)
    for graph_id, nodes in graphs:
        todo = {
            n.id: str(n.config.get("broker") or "localhost:1883").strip() or "localhost:1883"
            for n in nodes
            if n.type in MQTT_CONSUMERS and "broker" in n.config and "broker" not in n.uses
        }
        key_of = {nid: groups.get(nid, address) for nid, address in todo.items()}
        local: dict[str, str] = {}  # group key -> node to wire in this graph (broker or shortcut)
        for n in nodes:
            if n.id not in todo:
                continue
            address, key = todo[n.id], key_of[n.id]
            n.config.pop("broker", None)
            result.changed += 1
            if key not in local:
                users = [m for m in nodes if key_of.get(m.id) == key]
                # above its nodes, centred on them: service wires leave its bottom for their top
                x = sum(m.x for m in users) / len(users)
                y = min(m.y for m in users) - 110
                # an address read from the environment ("${MQTT_BROKER:-…}") makes a poor name
                from_env = "${" in address
                name = "MQTT broker" if from_env else address
                if key in home:
                    sid = _unique(f"{home[key]}-ref", taken)
                    server = GraphNode(sid, REF_TYPE, x, y, {"name": name, "server": home[key]})
                else:
                    sid = _unique("broker" if from_env else f"broker-{_slug(address)}", taken)
                    server = GraphNode(sid, BROKER_TYPE, x, y, {"name": name, "address": address})
                    result.groups[sid] = key
                    if graph_id not in subflow_ids:
                        home[key] = sid
                result.added.setdefault(graph_id, []).append(server)
                local[key] = sid
            n.uses["broker"] = local[key]
    if result:
        log.info("MQTT: %d node(s) now wired to broker nodes", result.changed)
    return result


def migrate_defs(flows: list[Any], subflows: list[Any]) -> int:
    """`migrate_brokers` on loaded flows and subflows (FlowDef / SubflowDef with NodeDef nodes), in place."""
    from .runtime import NodeDef

    graphs = [*flows, *subflows]
    views = {g.id: [GraphNode(n.id, n.type, n.position[0], n.position[1], n.config, n.uses) for n in g.nodes] for g in graphs}
    taken = {n.id for g in graphs for n in g.nodes}
    result = migrate_brokers(((g.id, views[g.id]) for g in graphs), taken, {sf.id for sf in subflows})
    for g in graphs:
        for new in result.added.get(g.id, []):
            g.nodes.append(NodeDef(id=new.id, type=new.type, flow_id=g.id, config=new.config, position=(new.x, new.y)))
    return result.changed
