"""A recorded message made into a test: a new tab with the message, a copy of the node, and an Assert per result.

The results are what the node gives now, alone in a runtime of its own. The finished tab is then run there once:
a value that is not the same twice (a time, a random number) is checked by its type instead.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import re
import time
from typing import Any

from .flowtests import tests_of
from .node import Msg, Node
from .nodes.assertion import TYPES, type_of
from .recorder import (
    RUNS,
    SETTLE,
    RecordError,
    busy,
    decode,
    encode,
    held_registry,
    title,
)
from .runtime import FlowDef, NodeDef, Runtime

# they need the rest of the flow (links, Catch…), or act: Metric changes the real metrics
NOT_ALONE = {"comment", "env", "catch", "status", "complete", "link-in", "link-out", "link-call", "metric", "subflow-in", "subflow-out"}
TESTABLE = RUNS - NOT_ALONE
MAX_JSON = 100_000  # characters of a value written in the flow
MAX_ASSERTS = 12
WHOLE = "def on_message(msg, send):\n    return msg['payload']\n"
PLAIN_KEY = re.compile(r"[A-Za-z]\w*")
TAB = "wirefly-made-test"


class Bench(Runtime):
    """Where the node is tried: notes what it sends, and its errors."""

    def __init__(self, rt: Runtime) -> None:
        super().__init__(held_registry(rt.registry, set(), RUNS | {"inject", "assert"}))
        self.sent: list[tuple[int, Msg]] = []
        self.errors: list[str] = []
        self.last = time.monotonic()

    async def route(self, node: Node, msg: Msg, output: int) -> None:
        if node.id == "node":
            self.sent.append((output, copy.deepcopy(msg)))
            self.last = time.monotonic()
        await super().route(node, msg, output)

    def report_error(self, node: Node, exc: BaseException, msg: Msg | None) -> None:
        self.errors.append(f"{type(exc).__name__}: {exc}")
        super().report_error(node, exc, msg)


async def bench(rt: Runtime, nodes: list[NodeDef]) -> Bench:
    box = Bench(rt)
    try:
        res = await box.deploy([FlowDef(id=TAB, label="", nodes=copy.deepcopy(nodes))])
        for n in nodes:
            if n.id in res.errors:
                raise RecordError(f"the node does not start alone: {res.errors[n.id]}")
    except BaseException:
        await box.stop()
        raise
    return box


def text_of(value: Any) -> str | None:
    """`value` as the JSON of a setting, or None when JSON does not hold it. `$` is escaped: `${X}` in a setting
    is replaced by the variable X."""
    lost: list[str] = []
    held = encode(value, lost)
    text = json.dumps(held, ensure_ascii=False).replace("${", "\\u0024{")
    try:
        text.encode()
    except UnicodeEncodeError:
        return None
    return text if not lost and same_json(value, held) else None


def same_json(value: Any, held: Any) -> bool:
    if isinstance(value, dict):
        return isinstance(held, dict) and value.keys() == held.keys() and all(same_json(v, held[k]) for k, v in value.items())
    if isinstance(value, list | tuple):
        return isinstance(held, list) and all(same_json(v, h) for v, h in zip(value, held, strict=True))
    return type(value) is type(held)


def check(prop: str, values: list[Any], loose: bool = False) -> dict[str, Any]:
    """The Assert settings all these values pass: equal, or of one type, or at least there."""
    texts = {text_of(v) for v in values}
    if not loose and len(texts) == 1 and None not in texts and len(text := texts.pop() or "") <= MAX_JSON:
        return {"property": prop, "check": "equals", "expected": text}
    kinds = {type_of(v) for v in values}
    if len(kinds) == 1 and (kind := kinds.pop()) in TYPES:
        return {"property": prop, "check": "type is", "expected": kind}
    return {"property": prop, "check": "exists"}


def variables(rt: Runtime, d: NodeDef, live: Node) -> list[dict[str, Any]]:
    """The variables this node reads, for an Env node of the new tab: those of its own tab do not reach there."""
    text = json.dumps(d.config, default=str)
    used = {k: v for k, v in live.env.items() if re.search(rf"\b{re.escape(k)}\b", text)}
    parts = (*rt.flows, *rt.subflows)
    rows = [v for part in parts for n in part.nodes if n.type == "env" for v in n.config.get("vars") or [] if isinstance(v, dict)]
    if hidden := sorted(used.keys() & {v.get("name") for v in rows if v.get("secret")}):
        raise RecordError(f"{title(live)} uses the secret {hidden[0]}: a test would write what it gives in the flow, readable")
    return [{"name": k, "value": v, "secret": False} for k, v in used.items()]


async def make_test(rt: Runtime, node_id: str, recorded: dict[str, Any]) -> dict[str, Any]:
    """`{"title", "tab": {"nodes", "edges"}, "loose": [names of the Asserts that check a type only]}`."""
    d = next((n for f in rt.flows for n in f.nodes if n.id == node_id), None)
    live = rt.nodes.get(node_id)
    if d is None or live is None:
        raise RecordError("this node is not in the deployed flow")
    name = title(live)
    if rt.registry.source(d.type) == "subflow":
        raise RecordError("a test is made from a single node, not from a subflow")
    if d.type not in TESTABLE or rt.registry.source(d.type) != "builtin":
        raise RecordError(f"{name} cannot be tested alone: it acts, asks something outside, or needs the rest of its flow")

    msg = {k: v for k, v in decode(recorded["msg"]).items() if not k.startswith("_")}
    whole = msg.keys() != {"payload", "topic"} or not isinstance(msg["topic"], str) or "${" in msg["topic"]
    given = text_of(msg if whole else msg["payload"])
    if recorded.get("lost") or given is None:
        raise RecordError("this message holds a value a flow cannot: bytes, a date, a connection…")
    if len(given) > MAX_JSON:
        raise RecordError("this message is too big to be written in a flow")

    def nd(id: str, type: str, config: dict[str, Any], wires: list[list[str]]) -> NodeDef:
        return NodeDef(id=id, type=type, flow_id=TAB, config=config, wires=wires)

    first = "whole" if whole else "node"
    nodes = [nd("go", "inject", {"name": "Recorded message", "payload": given, "topic": "" if whole else msg["topic"], "test": True}, [[first]])]
    if whole:
        nodes.append(nd("whole", "function", {"name": "Whole message", "code": WHOLE}, [["node"]]))
    tested = nd("node", d.type, copy.deepcopy(d.config), [])
    nodes.append(tested)

    if used := variables(rt, d, live):
        nodes.append(nd("env", "env", {"name": "Its variables", "scope": "page", "vars": used}, []))

    # what the node gives
    box = await bench(rt, nodes)
    try:
        box.last = began = time.monotonic()
        box.inject("go")
        await asyncio.sleep(0.05)
        while waiting := busy(box):
            if time.monotonic() - box.last > SETTLE:
                raise RecordError(f"no test made: {', '.join(waiting)} still waiting after {SETTLE:g} s")
            await asyncio.sleep(0.02)
        took, sent, errors = box.last - began, box.sent, box.errors
    finally:
        await box.stop()
    if errors:
        raise RecordError(f"no test made: {name} fails on this message ({errors[0][:300]})")
    if not sent:
        raise RecordError(f"no test made: {name} sends nothing for this message alone, and an Assert checks what comes")

    # an Assert for the payload of each output, and for every other property the node set or changed
    timeout = max(2, math.ceil(took * 1.5) + 1)
    asserts: list[tuple[NodeDef, list[Any]]] = []
    labels = live.output_labels or []
    for output in sorted({o for o, _ in sent}):
        got = [m for o, m in sent if o == output]
        keys = [k for k in dict.fromkeys(k for m in got for k in m) if PLAIN_KEY.fullmatch(k) and all(k in m for m in got)]
        for key in sorted(keys, key=lambda k: k != "payload"):
            values = [m[key] for m in got]
            if key != "payload" and key in msg and all(text_of(v) == text_of(msg[key]) for v in values):
                continue
            label = labels[output] if len(labels) > output and len(labels) > 1 else ""
            config = {"name": f"{label} {key}".strip(), **check(f"msg.{key}", values), "count": len(got), "timeout": timeout}
            asserts.append((nd(f"assert{len(asserts)}", "assert", config, [[]]), values))
            while len(tested.wires) <= output:
                tested.wires.append([])
            tested.wires[output].append(asserts[-1][0].id)
    if not asserts:
        raise RecordError(f"no test made: {name} changes nothing an Assert can read")
    if len(asserts) > MAX_ASSERTS:
        raise RecordError(f"no test made: {name} sets {len(asserts)} properties, more than {MAX_ASSERTS}")
    nodes += [a for a, _ in asserts]

    # the finished test, run: what is not the same twice is checked by its type
    loose: list[str] = []
    for again in (True, False):
        box = await bench(rt, nodes)
        try:
            report = await tests_of(box).run()
        finally:
            await box.stop()
        failed = {r["node"]: r["text"] for r in report["results"] if r["state"] != "pass"}
        if not failed:
            break
        if not again:
            raise RecordError(f"no test made: {name} does not give the same result twice ({next(iter(failed.values()))[:200]})")
        for a, values in asserts:
            if a.id in failed:
                a.config = {k: v for k, v in a.config.items() if k != "expected"} | check(a.config["property"], values, loose=True)
    loose = [a.config["name"] for a, _ in asserts if a.config["check"] != "equals"]

    column = {"env": 0, "go": 0, "whole": 260, "node": 520 if whole else 260}
    rows = {"env": -1} | {a.id: i for i, (a, _) in enumerate(asserts)}
    at = column["node"] + 260
    return {
        "title": f"Test {name}"[:60],
        "loose": loose,
        "tab": {
            "wirefly": 1,
            "nodes": [
                {"id": n.id, "type": n.type, "x": column.get(n.id, at), "y": 100 * rows.get(n.id, 0), "config": n.config} for n in nodes
            ],
            "edges": [{"source": n.id, "target": t, "output": o} for n in nodes for o, ts in enumerate(n.wires) for t in ts],
        },
    }
