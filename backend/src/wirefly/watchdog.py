"""Event-loop watchdog: finds the node that freezes Wirefly.

Everything in Wirefly runs on one asyncio loop. A node that blocks it —
`time.sleep()`, a heavy computation, a synchronous network call in a Function
node — freezes every flow, the dashboard and the editor, silently.

A heartbeat task ticks on the loop; a separate thread watches it. When the loop
stops ticking for more than `threshold` seconds, the thread looks at the loop
thread's stack to find the Node being executed and logs it. When the loop is free
again, that node gets a status and every editor a notification explaining what
happened and how to fix it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from types import FrameType
from typing import TYPE_CHECKING

from .node import Node

if TYPE_CHECKING:
    from .runtime import Runtime

log = logging.getLogger("wirefly.watchdog")


def node_in_stack(frame: FrameType | None) -> Node | None:
    """Innermost frame belonging to a Node: a method (`self`) or Function-node code (`node`)."""
    while frame is not None:
        try:
            local_self = frame.f_locals.get("self")
        except Exception:  # noqa: BLE001 - frame may be changing under us
            local_self = None
        if isinstance(local_self, Node):
            return local_self
        node = frame.f_globals.get("node")
        if isinstance(node, Node) and frame.f_code.co_filename.startswith("<function"):
            return node
        frame = frame.f_back
    return None


class LoopWatchdog:
    def __init__(self, runtime: Runtime, threshold: float = 1.0, tick: float = 0.25) -> None:
        self.runtime = runtime
        self.threshold = threshold
        self.tick = tick
        self._beat = time.monotonic()
        self._stop = threading.Event()
        self._task: asyncio.Task[None] | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread = 0
        # current episode: (node or None, when it started)
        self._episode: tuple[Node | None, float] | None = None
        self.incidents: list[tuple[str | None, float]] = []  # (node id, seconds) — for tests/diagnostics

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._beat = time.monotonic()
        self._task = asyncio.create_task(self._heartbeat())
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, name="wirefly-watchdog", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._thread:
            await asyncio.to_thread(self._thread.join, 2)

    async def _heartbeat(self) -> None:
        while True:
            self._beat = time.monotonic()
            await asyncio.sleep(self.tick)

    def _watch(self) -> None:
        while not self._stop.wait(self.tick / 2):
            lag = time.monotonic() - self._beat
            if lag > self.threshold and self._episode is None:
                frame = sys._current_frames().get(self._loop_thread)
                culprit = node_in_stack(frame)
                self._episode = (culprit, self._beat)
                who = f"node {culprit.name!r} ({culprit.type}, id {culprit.id})" if culprit else "unknown code"
                log.warning("event loop blocked for %.1fs by %s — every flow is frozen", lag, who)
            elif lag < self.threshold and self._episode is not None:
                culprit, since = self._episode
                blocked = self._beat - since
                self._episode = None
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self._report, culprit, blocked)

    def _report(self, node: Node | None, seconds: float) -> None:
        self.incidents.append((node.id if node else None, seconds))
        hint = "use `await asyncio.sleep()` instead of `time.sleep()`, or `await asyncio.to_thread(...)` for slow work"
        if node is not None:
            log.warning("node %r blocked Wirefly for %.1fs — %s", node.name, seconds, hint)
            if node.id in self.runtime.nodes:
                self.runtime.set_status(node.id, {"color": "yellow", "text": f"blocked Wirefly for {seconds:.1f}s"})
            self.runtime.toast(f"“{node.name}” froze Wirefly for {seconds:.1f}s — {hint}.", "warning", 10, admins=True)
        else:
            log.warning("Wirefly was blocked for %.1fs by code outside any node", seconds)
