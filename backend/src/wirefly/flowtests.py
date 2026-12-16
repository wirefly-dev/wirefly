"""Tests written as flows: Inject nodes marked **Test input** start them, Assert nodes give the verdicts.

A run starts every Assert of its scope (every tab, or one) from zero, fires the test inputs of that scope,
then waits for the verdicts: until no Assert is running, or the longest timeout of the scope (plus the
0.25 s an Assert waits for one message too many) has passed. Asserts with no timeout are waited for up to
`MAX_WAIT`. The editor's Tests tab and `wirefly test` both run them here.

With `fresh`, every node of the tabs that hold the Asserts of the scope is started again first (its node
context emptied), so a run finds them as a deploy leaves them: counters at zero, nothing remembered.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    from .nodes.assertion import Assert
    from .runtime import Runtime

MAX_WAIT = 60.0  # seconds: a run never lasts longer
GRACE = 0.5  # seconds after the longest timeout: the verdicts it sends are on their way
STATES = ("pass", "fail", "running", "waiting")


class FlowTests:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.running = False
        self.last_run: dict[str, Any] | None = None  # when, the scope, how long it took
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ what is there

    def tab_of(self, node_id: str) -> str:
        d = self.rt.defs.get(node_id)
        flow_id = d.flow_id if d else ""
        return self.rt.scope_tabs.get(flow_id, flow_id)

    def asserts(self, tab: str | None = None) -> list[Assert]:
        from .nodes.assertion import Assert

        found = [n for n in self.rt.nodes.values() if isinstance(n, Assert) and (tab is None or self.tab_of(n.id) == tab)]
        order = {f.id: i for i, f in enumerate(self.rt.flows)}

        def place(n: Assert) -> tuple[int, float, float]:
            d = self.rt.defs.get(n.id)
            x, y = d.position if d else (0.0, 0.0)
            return order.get(self.tab_of(n.id), len(order)), y, x

        return sorted(found, key=place)

    def inputs(self, tab: str | None = None) -> list[str]:
        """The Inject nodes marked Test input, in the scope."""
        return [
            nid
            for nid, n in self.rt.nodes.items()
            if n.type == "inject" and getattr(n.config, "test", False) and (tab is None or self.tab_of(nid) == tab)
        ]

    def row(self, node: Assert) -> dict[str, Any]:
        tab = self.tab_of(node.id)
        label = next((f.label for f in self.rt.flows if f.id == tab), tab)
        return {**node.result(), "tab": tab, "tab_label": label}

    def report(self, tab: str | None = None) -> dict[str, Any]:
        rows = [self.row(n) for n in self.asserts(tab)]
        summary = {s: sum(r["state"] == s for r in rows) for s in STATES}
        return {
            "running": self.running,
            "last_run": self.last_run,
            "summary": summary,
            "inputs": len(self.inputs(tab)),
            "results": rows,
        }

    # ---------------------------------------------------------------- events

    def changed(self, node: Assert) -> None:
        self.rt.bus.emit({"t": "test", **self.row(node)})

    # ------------------------------------------------------------------- run

    async def run(self, tab: str | None = None, max_wait: float | None = None, fresh: bool = False) -> dict[str, Any]:
        """Run the tests of a tab (None: every tab) and return the report once the verdicts are in."""
        max_wait = MAX_WAIT if max_wait is None else max_wait
        async with self._lock:
            self.running = True
            started = time.monotonic()
            self.rt.bus.emit({"t": "tests", "running": True, "tab": tab})
            try:
                if fresh:
                    tabs = {self.tab_of(n.id) for n in self.asserts(tab)}
                    await self.rt.restart([nid for nid in self.rt.defs if self.tab_of(nid) in tabs], clear_context=True)
                asserts = self.asserts(tab)
                for node in asserts:
                    node.reset(run=True)
                for nid in self.inputs(tab):
                    self.rt.inject(nid)
                timeouts = [n.config.timeout for n in asserts]
                limit = max_wait if not timeouts or 0 in timeouts else min(max_wait, max(timeouts) + GRACE)
                from .nodes.assertion import SETTLE

                limit += SETTLE
                while asserts and any(n.state == "running" for n in asserts) and time.monotonic() - started < limit:
                    await asyncio.sleep(0.02)
            finally:
                self.running = False
                self.last_run = {"at": time.time(), "tab": tab, "seconds": round(time.monotonic() - started, 3)}
            report = self.report(tab)
            self.rt.bus.emit({"t": "tests", "running": False, "tab": tab, "summary": report["summary"]})
            return report


def tests_of(runtime: Runtime) -> FlowTests:
    found = runtime.services.get("tests")
    if not isinstance(found, FlowTests):
        found = runtime.services["tests"] = FlowTests(runtime)
    return found


# ------------------------------------------------------------------ wirefly test


async def run_project(root: Path, tab: str | None = None, max_wait: float | None = None) -> dict[str, Any]:
    """Start a project without its web server, run its tests, stop it. The context stays in memory: the
    project's saved context is read, never written."""
    from .project import Project
    from .registry import default_registry
    from .runtime import Runtime
    from .servers import migrate_defs
    from .studio.service import Studio
    from .subflows import sync_types

    registry = default_registry()
    runtime = Runtime(registry)
    runtime.project_root = root
    studio = Studio(root, registry, runtime.bus)
    studio.load_all()
    project = Project(root, registry)
    subflows = project.load_subflows()
    flows = project.load_flows()
    migrate_defs(flows, subflows)
    sync_types(registry, subflows)
    runtime.contexts.open(root)
    runtime.contexts.path = None  # read, never written: a test run leaves the project as it was
    tests = tests_of(runtime)
    try:
        result = await runtime.deploy(flows, subflows)
        if tab is not None and tab not in {f.id for f in flows}:
            raise ValueError(f"no flow tab {tab!r} in {root}: {', '.join(f.id for f in flows) or 'none'}")
        await asyncio.sleep(0.2)  # the Injects "once at start" fire, the servers connect
        report = await tests.run(tab, max_wait)
        report["deploy_errors"] = {nid: str(err) for nid, err in result.errors.items()}
        return report
    finally:
        await runtime.stop()
