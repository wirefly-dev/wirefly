"""Builds the test project examples/tests from the cases of cases.py.

    cd backend && uv run python scripts/node_tests/build.py

Each case becomes one self-checking row of its family's flow tab:

    inject ─▶ [feed] ─▶ node(s) under test ─▶ [tags] ─▶ check ─▶ Assert (the editor's Tests tab)
    (Test input)                                          ├──▶ light (dashboard page "Tests")
                                                          └──▶ link out "node-tests" ─▶ summary

The injects are Test inputs: the Tests tab (Run all, with Fresh start so that counters and the like start
from zero), `wirefly test` or the pytest fire them. The check Function collects the messages, waits a
short moment for any message too many, then shows the green status "as expected" (or red with what it
got) and sends `ok`: to its Assert, which gives the verdict, and to its Light. The summary tab counts the
results: one Light for all the tests, one Text with the failures.

The project is written by Wirefly's own Project class, so it is exactly what the editor saves.
Everything in examples/tests is generated: edit cases.py, not the flows.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from wirefly.project import Project, write_file
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef
from wirefly.subflows import SubflowDef, SubflowParam

ROOT = Path(__file__).resolve().parents[3] / "examples" / "tests"
PAGE = "Tests"
WIDGETS_PAGE = "Widgets"
# the widgets laid out on the page Widgets, and their size (columns, rows) when not 3 x 2
WIDGET_TYPES = ("ui-button", "ui-slider", "ui-switch", "ui-text", "ui-gauge", "ui-chart", "ui-clock", "ui-timer", "ui-calendar", "ui-alerts", "ui-html")
CHART_KIND_SIZE = {"pie": (4, 4), "donut": (4, 4), "radar": (4, 4), "funnel": (4, 4), "heatmap": (6, 4), "calendar": (6, 4), "sankey": (6, 4), "treemap": (6, 4)}
WIDGET_SIZE = {"ui-clock": (3, 3), "ui-timer": (4, 3), "ui-calendar": (4, 5), "ui-alerts": (4, 4), "ui-html": (3, 3)}
RESULTS = "node-tests-results"  # link channel from every tab to the summary
COL, ROW, LANE = 230, 90, 70  # editor layout
CHECK_COL = 7  # the check and the light are aligned on these columns, whatever the case
SETTLE = 0.25  # seconds a check waits for a message too many before saying "as expected"
ASSERT_TIMEOUT = 10.0  # seconds a case has to give its verdict, plus what it waits on purpose

# placeholders the flows use: the pytest sets them, `wirefly run` sets WIREFLY_PORT
PORT = "${WIREFLY_PORT:-1890}"
DIR = "${WIREFLY_TEST_DIR:-.test-files}"
BROKER = "${MQTT_TEST_BROKER:-localhost:1883}"
BASE = f"http://127.0.0.1:{PORT}"
WS = f"ws://127.0.0.1:{PORT}"

WATCHERS = ("catch", "status", "complete")  # their input is not where a test starts


@dataclass
class N:
    """A node of a case. `to` lists the targets of each output (local ids, or "check"); None chains it
    to the next node of the case (the last one goes to the check). Config strings "@id" name a node of
    the same case (Catch, Status and Complete lists, server references)."""

    type: str
    cfg: dict[str, Any] = field(default_factory=dict)
    id: str = ""
    to: list[list[str]] | None = None
    lane: int = 0  # row inside the case, for nodes off the main line
    col: int | None = None
    uses: dict[str, str] = field(default_factory=dict)  # service slot -> "@id" of a server
    env_from: list[str] = field(default_factory=list)  # "@id" of Env nodes


@dataclass
class Case:
    """One check. The inject (a Test input) sends `send` when the tests run (or `inject` sets its config directly);
    `msgs` are fed one after the other instead, `gap` seconds apart, after `wait` seconds."""

    name: str
    nodes: list[N]
    expect: Any = None
    send: Any = None
    msgs: list[dict[str, Any]] | None = None
    gap: float = 0.0
    wait: float = 0.0
    inject: dict[str, Any] | None = None
    pick: str = "payload"  # dotted path in the message, "msg" (without _msgid) or "out" ([output, payload])
    count: int = 1  # messages expected: with more than 1, `expect` is the list of their picked values
    exact: bool = True  # False: messages after the first `count` are ignored
    verdict: str | None = None  # Python body of `def verdict(got, times)` returning (ok, shown)
    tag: bool | int = False  # tag each output of the last node with its index (for pick "out"); an int: that many outputs


@dataclass
class Family:
    id: str
    label: str
    about: str
    cases: list[Case]
    fixtures: list[list[N]] = field(default_factory=list)  # helper rows without check (link targets…)


@dataclass
class Subflow:
    id: str
    label: str
    nodes: list[N]
    params: list[SubflowParam] = field(default_factory=list)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-")


def py(value: Any) -> str:
    return repr(value)


# ------------------------------------------------------------------ generated code

FEED = '''import asyncio

MSGS = {msgs}
WAIT, GAP = {wait}, {gap}


async def on_message(msg, send):
    """Sends the messages of this test one after the other."""
    if WAIT:
        await asyncio.sleep(WAIT)
    for i, m in enumerate(MSGS):
        if i and GAP:
            await asyncio.sleep(GAP)
        await send(dict(m))
'''

TAG = '''def on_message(msg, send):
    msg["_out"] = {index}
    return msg
'''

CHECK = '''import asyncio
import time

LABEL = {label}
EXPECTED = {expected}
COUNT, EXACT, PICK, SETTLE = {count}, {exact}, {pick}, {settle}


def pick(msg):
    if PICK == "msg":
        return {{k: v for k, v in msg.items() if k != "_msgid"}}
    if PICK == "out":
        return [msg.get("_out"), msg.get("payload")]
    value = msg
    for key in PICK.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


{verdict}


def result(ok, shown):
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    return {{"payload": shown, "ok": ok, "expected": EXPECTED, "topic": LABEL}}


async def decide(send):
    await asyncio.sleep(SETTLE)  # a message too many would come now
    got, times = context.get("got"), context.get("times")
    if EXACT and len(got) > COUNT:
        return
    context.set("done", True)
    await send(result(*verdict(got[:COUNT], times[:COUNT])))


async def on_message(msg, send):
    if context.get("done"):  # a new run of the test: start from nothing
        context.set("got", [])
        context.set("times", [])
        context.set("done", False)
    if not EXACT and len(context.get("got", [])) >= COUNT:
        return None  # enough: the others are ignored
    got = context.get("got", []) + [pick(msg)]
    times = context.get("times", []) + [time.time()]
    context.set("got", got)
    context.set("times", times)
    if len(got) < COUNT:
        node.status("blue", f"{{len(got)}}/{{COUNT}} received")
    elif len(got) == COUNT:
        context.set("task", asyncio.ensure_future(decide(send)))
    elif EXACT:
        context.set("done", True)
        return result(False, f"{{len(got)}} messages, expected {{COUNT}}: {{got!r}}")
    return None
'''

DEFAULT_VERDICT = '''def verdict(got, times):
    value = got[0] if COUNT == 1 else got
    return value == EXPECTED, value'''

SUMMARY = '''TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


# ------------------------------------------------------------------ building


@dataclass
class Built:
    flows: list[FlowDef] = field(default_factory=list)
    subflows: list[SubflowDef] = field(default_factory=list)
    lights: list[tuple[str, str]] = field(default_factory=list)  # (family label, light id)
    widgets: list[tuple[str, str]] = field(default_factory=list)
    charts: list[tuple[str, str]] = field(default_factory=list)  # (id, kind) of the page Charts  # (id, type) of the widgets of the Widgets page
    checks: int = 0


def node(id_: str, type_: str, flow: str, cfg: dict[str, Any], x: float, y: float, wires: list[list[str]] | None = None, **kw: Any) -> NodeDef:
    return NodeDef(id=id_, type=type_, flow_id=flow, config=cfg, position=(x, y), wires=wires or [], **kw)


def resolve(value: Any, ids: dict[str, str]) -> Any:
    if isinstance(value, str) and value.startswith("@") and value[1:] in ids:
        return ids[value[1:]]
    if isinstance(value, list):
        return [resolve(v, ids) for v in value]
    if isinstance(value, dict):
        return {k: resolve(v, ids) for k, v in value.items()}
    return value


def place(nodes: list[N], prefix: str, flow: str, y0: float, start_col: int, check_id: str | None, extra_targets: dict[str, list[str]] | None = None) -> list[NodeDef]:
    """The NodeDefs of a row of nodes; a None `to` chains to the next node (the last one to the check)."""
    reg = default_registry()
    ids = {}
    for i, n in enumerate(nodes):
        n.id = n.id or f"n{i}"
        ids[n.id] = f"{prefix}-{n.id}"
    if check_id:
        ids["check"] = check_id
    ids.update(extra_targets or {})
    out = []
    col = start_col
    for i, n in enumerate(nodes):
        cls = reg.get(n.type)
        outputs = int(n.cfg.get("outputs", 0) or 0) or (cls.outputs if cls else 1)
        if n.to is not None:
            wires = [[ids[t] for t in targets] for targets in n.to]
        elif outputs == 0:
            wires = []
        elif i + 1 < len(nodes):
            wires = [[ids[nodes[i + 1].id]]] + [[] for _ in range(outputs - 1)]
        elif check_id:
            wires = [[check_id]] + [[] for _ in range(outputs - 1)]
        else:
            wires = []
        x = (n.col if n.col is not None else col) * COL
        if n.lane == 0 and n.col is None:
            col += 1
        elif n.col is None:
            x = (start_col + sum(1 for m in nodes[:i] if m.lane == n.lane)) * COL
        cfg = resolve(n.cfg, ids)
        out.append(
            node(
                ids[n.id], n.type, flow, cfg, x, y0 + n.lane * LANE, wires,
                uses={k: resolve(v, ids) for k, v in n.uses.items()},
                env_from=[resolve(v, ids) for v in n.env_from],
            )
        )
    return out


def build_case(fam: Family, case: Case, y: float, built: Built) -> tuple[list[NodeDef], float]:
    prefix = f"{fam.id}-{slug(case.name)}"
    flow = fam.id
    check_id, light_id, assert_id = f"{prefix}-check", f"{prefix}-light", f"{prefix}-assert"
    label = f"{fam.label} · {case.name}"
    defs: list[NodeDef] = []
    reg = default_registry()
    for i, n in enumerate(case.nodes):
        n.id = n.id or f"n{i}"
    # the inject feeds the first node of the main line that has an input (not an Env, a Catch…)
    def takes_input(n: N) -> bool:
        if n.type.startswith("subflow:"):
            return True
        cls = reg.get(n.type)
        return cls is not None and cls.inputs > 0 and n.type not in WATCHERS

    entry = next((n for n in case.nodes if n.lane == 0 and takes_input(n)), None)
    first = f"{prefix}-{entry.id}" if entry else None

    # the start: an inject, and a feed when several messages are sent or the start waits
    inject_cfg = {"name": case.name, "test": True, "payload": json.dumps(case.send)}
    if case.inject:
        inject_cfg.update(case.inject)
    feed = case.msgs is not None or case.wait
    col = 1
    if feed:
        msgs = case.msgs if case.msgs is not None else [{"payload": case.send}]
        defs.append(node(f"{prefix}-feed", "function", flow, {"name": "feed", "code": FEED.format(msgs=py(msgs), wait=case.wait, gap=case.gap)}, COL, y, [[first or check_id]]))
        inject_cfg["payload"] = "null"
        col = 2
    defs.insert(0, node(f"{prefix}-in", "inject", flow, inject_cfg, 0, y, [[f"{prefix}-feed" if feed else (first or check_id)]]))

    # the nodes under test, then a tag per output when the output index is checked
    tags: dict[str, list[str]] = {}
    under = place(case.nodes, prefix, flow, y, col, None if case.tag else check_id)
    if case.tag and under:
        last = under[-1]
        reg = default_registry()
        cls = reg.get(last.type)
        outputs = case.tag if case.tag is not True else int(last.config.get("outputs", 0) or 0) or (cls.outputs if cls else 1)
        last.wires = [[f"{prefix}-tag{k}"] for k in range(outputs)]
        for k in range(outputs):
            defs.append(node(f"{prefix}-tag{k}", "function", flow, {"name": f"output {k + 1}", "code": TAG.format(index=k)}, (CHECK_COL - 1) * COL, y + k * LANE, [[check_id]]))
    defs.extend(under)
    lanes = max([n.lane for n in case.nodes] + [0]) + 1
    if case.tag and under:
        lanes = max(lanes, len(under[-1].wires))

    # the check and its light
    count = case.count or 1
    verdict = f"def verdict(got, times):\n{indent(case.verdict)}" if case.verdict else DEFAULT_VERDICT
    code = CHECK.format(label=py(label), expected=py(case.expect), count=count, exact=case.exact, pick=py(case.pick), settle=SETTLE, verdict=verdict)
    defs.append(node(check_id, "function", flow, {"name": f"check: {case.name}", "code": code}, CHECK_COL * COL, y, [[assert_id, light_id, f"{fam.id}-results", f"{fam.id}-report"]]))
    waits = case.wait + case.gap * len(case.msgs or [])
    assert_cfg = {"name": case.name, "property": "msg.ok", "check": "is true", "exact": False, "timeout": ASSERT_TIMEOUT + waits}
    defs.append(node(assert_id, "assert", flow, assert_cfg, (CHECK_COL + 1) * COL, y + LANE / 2))
    defs.append(node(light_id, "ui-light", flow, {"name": case.name, "group": PAGE, "label": label, "property": "ok"}, (CHECK_COL + 2) * COL, y))
    built.lights.append((fam.label, light_id))
    built.checks += 1
    return defs, y + lanes * LANE + (ROW - LANE)


def indent(code: str) -> str:
    return "\n".join("    " + line if line else "" for line in code.strip("\n").splitlines())


def build_family(fam: Family, built: Built) -> None:
    flow = fam.id
    defs: list[NodeDef] = [
        node(f"{flow}-about", "comment", flow, {"name": fam.label, "text": fam.about}, 0, -ROW),
        node(f"{flow}-results", "debug", flow, {"name": "Results"}, (CHECK_COL + 2) * COL, -ROW),
        node(f"{flow}-report", "link-out", flow, {"name": "to the summary", "channel": RESULTS}, (CHECK_COL + 3) * COL, -ROW),
    ]
    y = 0.0
    for case in fam.cases:
        nodes, y = build_case(fam, case, y, built)
        defs.extend(nodes)
    for i, fixture in enumerate(fam.fixtures):
        defs.extend(place(fixture, f"{flow}-fx{i}", flow, y, 0, None))
        y += (max([n.lane for n in fixture] + [0]) + 1) * LANE + (ROW - LANE)
    if not fam.cases:  # a tab of helpers only: no results to report
        defs = [d for d in defs if d.id not in (f"{flow}-results", f"{flow}-report")]
    built.flows.append(FlowDef(id=flow, label=fam.label, nodes=defs))


def build_summary(built: Built) -> None:
    flow = "summary"
    defs = [
        node("summary-about", "comment", flow, {"name": "Summary", "text": "Every check reports here through the link channel `node-tests-results`."}, 0, -ROW),
        node("summary-in", "link-in", flow, {"name": "results", "channel": RESULTS}, 0, 0, [["summary-count"]]),
        node("summary-count", "function", flow, {"name": "count the results", "code": SUMMARY.format(total=built.checks)}, COL, 0, [["summary-light", "summary-text"]]),
        node("summary-light", "ui-light", flow, {"name": "All tests", "group": PAGE, "label": "All tests", "property": "ok"}, 2 * COL, 0),
        node("summary-text", "ui-text", flow, {"name": "Results", "group": PAGE, "label": "Results", "format": "{{ payload }}"}, 2 * COL, ROW),
    ]
    built.flows.insert(0, FlowDef(id=flow, label="Summary", nodes=defs))


def build_light_colours(built: Built) -> None:
    """Not a check: the colours a Light takes, to look at on the "Light colours" page."""
    flow = "light-colours"
    defs = [node(f"{flow}-about", "comment", flow, {"name": "Light colours", "text": "Look at the page **Light colours**: each Light shows the colour its payload asks for."}, 0, -ROW)]
    for i, (label, payload) in enumerate([("ok → green", '"ok"'), ("ko → red", '"ko"'), ("orange", '"orange"'), ("#3b7bff", '"#3b7bff"'), ("null → off", "null")]):
        defs.append(node(f"{flow}-in{i}", "inject", flow, {"name": label, "payload": payload, "once": True}, 0, i * ROW, [[f"{flow}-show{i}"]]))
        defs.append(node(f"{flow}-show{i}", "ui-light", flow, {"name": label, "group": "Light colours", "label": label}, COL, i * ROW))
    built.flows.append(FlowDef(id=flow, label="Light colours", nodes=defs))


# sample data of each shape, for the page Charts: a Function feeds every chart once at deploy
CHART_SAMPLES = {
    "time": """import math, time


def on_message(msg, send):
    now = time.time() * 1000
    data = [[{"x": now - (40 - i) * 60000, "y": round(20 + 3 * math.sin(i / 5) + s, 2)} for i in range(40)] for s in (0, 2.5)]
    return {"payload": [{"series": ["Living room", "Kitchen"], "data": data, "labels": [""]}]}
""",
    "categories": """def on_message(msg, send):
    return {"payload": {"Heating": {"Mon": 12, "Tue": 9, "Wed": 14, "Thu": 7, "Fri": 10},
                        "Water": {"Mon": 4, "Tue": 6, "Wed": 3, "Thu": 5, "Fri": 8}}}
""",
    "xy": """import math


def on_message(msg, send):
    points = [[t, round(3 - 0.12 * t + 0.4 * math.sin(t), 2), round(1 + (t + 5) / 5, 1)] for t in range(-5, 21)]
    return {"payload": points}
""",
    "grid": """import math


def on_message(msg, send):
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return {"payload": [{"x": f"{h}h", "y": d, "value": round(max(0, 5 * math.sin((h - 6) / 24 * math.pi * 2)) + (2 if i > 4 else 0), 1)}
                        for i, d in enumerate(days) for h in range(24)]}
""",
    "calendar": """import datetime, math


def on_message(msg, send):
    today = datetime.date.today()
    return {"payload": {(today - datetime.timedelta(days=i)).isoformat(): round(8 + 4 * math.cos(i / 9) + (i % 7 > 4) * 3, 1)
                        for i in range(120)}}
""",
    "links": """def on_message(msg, send):
    return {"payload": [{"from": "Solar", "to": "House", "value": 3.2}, {"from": "Solar", "to": "Battery", "value": 1.4},
                        {"from": "Grid", "to": "House", "value": 1.1}, {"from": "Battery", "to": "House", "value": 0.6},
                        {"from": "House", "to": "Heating", "value": 2.3}, {"from": "House", "to": "Appliances", "value": 2.6}]}
""",
}
# a candlestick builds its candles over time: a value every second, a candle every 5 s
CANDLE_FEED = """import random


def on_message(msg, send):
    last = context.get("last", 20.0)
    value = round(last + random.uniform(-1, 1), 2)
    context.set("last", value)
    return {"payload": value}
"""
CHARTS_PAGE = "Charts"


def build_chart_kinds(built: Built) -> None:
    """Not a check: one chart of each kind, fed with sample data, to look at on the page Charts."""
    from wirefly.charts.kinds import KINDS  # noqa: PLC0415 - the generator runs with the backend on its path

    flow = "chart-kinds"
    defs = [node(f"{flow}-about", "comment", flow, {"name": "Chart kinds", "text": "Look at the page **Charts**: one chart of each kind, fed once with sample data."}, 0, -ROW)]
    feeds = {}
    for i, shape in enumerate(CHART_SAMPLES):
        feeds[shape] = f"{flow}-sample-{shape}"  # not {flow}-{kind}: the calendar kind is named like its shape
        defs.append(node(f"{flow}-go-{shape}", "inject", flow, {"name": f"{shape} data", "once": True}, 0, i * ROW, [[feeds[shape]]]))
    charts: dict[str, list[str]] = {shape: [] for shape in CHART_SAMPLES}
    for j, (name, kind) in enumerate(KINDS.items()):
        cid = f"{flow}-{name}"
        cfg = {"name": kind.label, "group": CHARTS_PAGE, "label": kind.label, "kind": name}
        if name == "candlestick":
            cfg["period"] = 5
            tick = f"{flow}-sample-tick"
            defs.append(node(tick, "inject", flow, {"name": "every second", "repeat": "interval", "interval": 1, "once": True}, 0, len(CHART_SAMPLES) * ROW, [[f"{flow}-sample-walk"]]))
            defs.append(node(f"{flow}-sample-walk", "function", flow, {"name": "random walk", "code": CANDLE_FEED}, COL, len(CHART_SAMPLES) * ROW, [[cid]]))
        elif kind.shape in CHART_SAMPLES:
            charts[kind.shape].append(cid)
        else:
            continue
        defs.append(node(cid, "ui-chart", flow, cfg, 2 * COL, j * ROW * 0.6))
        built.charts.append((cid, name))
    for i, (shape, code) in enumerate(CHART_SAMPLES.items()):
        defs.append(node(feeds[shape], "function", flow, {"name": f"sample {shape}", "code": code}, COL, i * ROW, [charts[shape]]))
    built.flows.append(FlowDef(id=flow, label="Chart kinds", nodes=defs))


def build_subflow(sf: Subflow) -> SubflowDef:
    defs = place(sf.nodes, sf.id, sf.id, 0, 0, None)
    return SubflowDef(id=sf.id, label=sf.label, params=sf.params, nodes=defs)


def dashboard(built: Built) -> dict[str, Any]:
    tests = [{"id": "summary-light", "x": 0, "y": 0, "w": 3, "h": 1}, {"id": "summary-text", "x": 3, "y": 0, "w": 9, "h": 1}]
    y, x, family = 1, 0, None
    for fam, light in built.lights:
        if fam != family or x >= 12:
            if x:
                y += 1
            x, family = 0, fam
        tests.append({"id": light, "x": x, "y": y, "w": 3, "h": 1})
        x += 3
    colours = [{"id": f"light-colours-show{i}", "x": 2 * i, "y": 0, "w": 2, "h": 1} for i in range(5)]
    widgets, x, y, row = [], 0, 0, 0
    for wid, type_ in built.widgets:  # in rows of 12 columns, each widget at its size
        w, h = WIDGET_SIZE.get(type_, (3, 2))
        if x + w > 12:
            x, y, row = 0, y + row, 0
        widgets.append({"id": wid, "x": x, "y": y, "w": w, "h": h})
        x, row = x + w, max(row, h)
    charts, x, y, row = [], 0, 0, 0
    for cid, kind in built.charts:
        w, h = CHART_KIND_SIZE.get(kind, (6, 3))
        if x + w > 12:
            x, y, row = 0, y + row, 0
        charts.append({"id": cid, "x": x, "y": y, "w": w, "h": h})
        x, row = x + w, max(row, h)
    pages = [PAGE, WIDGETS_PAGE, CHARTS_PAGE, "Light colours"]
    return {"pages": pages, "layouts": {PAGE: tests, WIDGETS_PAGE: widgets, CHARTS_PAGE: charts, "Light colours": colours}}


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    from cases import FAMILIES, SUBFLOWS  # noqa: PLC0415 - the cases live next to this script

    built = Built()
    for fam in FAMILIES:
        build_family(fam, built)
    build_summary(built)
    build_light_colours(built)
    build_chart_kinds(built)
    built.widgets = [(n.id, n.type) for f in built.flows for n in f.nodes if n.type in WIDGET_TYPES and n.config.get("group") == WIDGETS_PAGE]

    ids = [n.id for f in built.flows for n in f.nodes]
    twice = sorted({i for i in ids if ids.count(i) > 1})
    if twice:  # two nodes with one id: wires to one of them would reach the other (a loop, once)
        raise SystemExit(f"node ids used twice: {', '.join(twice)}")

    for sub in ("flows", "subflows", "nodes"):
        shutil.rmtree(ROOT / sub, ignore_errors=True)
    ROOT.mkdir(parents=True, exist_ok=True)
    order = [f.id for f in built.flows]
    write_file(ROOT / "wirefly.yaml", yaml.safe_dump({"name": "node-tests", "flows": order}, sort_keys=False))
    write_file(ROOT / ".gitignore", "/.test-files/\n/charts/\n")  # /charts/: the chart kept after restart (not flows/charts/)
    project = Project(ROOT, default_registry())
    project.save_flows(built.flows, [build_subflow(s) for s in SUBFLOWS])
    project.save_dashboard(dashboard(built))
    print(f"{built.checks} checks in {len(FAMILIES)} families → {ROOT}")  # noqa: T201


if __name__ == "__main__":
    main()
