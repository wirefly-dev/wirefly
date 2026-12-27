"""Profiling: how long each node takes with its messages, and how much of that time it holds Wirefly.

Every node runs on the same event loop. A node that waits (a web request, a delay) lets the others work; one that
computes, or calls something that blocks, stops them all. So two times are kept: from the message's arrival in
`on_message` to its end, and, within it, the time spent running code.

Only `on_message` is timed: what a node does in the background (`create_task`, a source listening to a server) is not.
"""

from __future__ import annotations

import time
from collections.abc import Coroutine, Generator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .node import Node
    from .runtime import Runtime

clock = time.perf_counter


@dataclass(slots=True)
class Stat:
    count: int = 0  # messages handled to their end
    total: float = 0.0  # seconds, waits included
    longest: float = 0.0
    busy: float = 0.0  # seconds running code: nothing else ran
    block: float = 0.0  # the longest time without letting the others work
    queue: int = 0  # the most messages seen waiting


class _Timed:
    """Awaits a coroutine, timing each of its steps."""

    __slots__ = ("coro", "stat")

    def __init__(self, coro: Coroutine[Any, Any, None], stat: Stat) -> None:
        self.coro, self.stat = coro, stat

    def __await__(self) -> Generator[Any, Any]:
        stat = self.stat
        step, arg = self.coro.send, None
        while True:
            t0 = clock()
            try:
                waiting_for = step(arg)
            except StopIteration:
                return
            finally:
                took = clock() - t0
                stat.busy += took
                stat.block = max(stat.block, took)
            try:
                arg = yield waiting_for
                step = self.coro.send
            except BaseException as exc:  # noqa: BLE001 - a cancellation too: the node's code decides
                step, arg = self.coro.throw, exc


class Profiler:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.running = False
        self.stats: dict[str, Stat] = {}
        self._from = 0.0
        self._sent: dict[str, int] = {}  # the runtime's counts when it began
        self._errors: dict[str, int] = {}
        self._last: dict[str, Any] | None = None  # the report, once stopped

    def start(self) -> None:
        """From zero."""
        self.stats = {}
        self._sent, self._errors = dict(self.rt.sent_count), dict(self.rt.error_count)
        self._from, self._last = clock(), None
        self.running = True
        self.rt.bus.emit({"t": "profile", "running": True})

    def stop(self) -> None:
        if self.running:
            self._last = {**self.report(), "running": False}
            self.running = False
            self.rt.bus.emit({"t": "profile", "running": False})

    async def handle(self, node: Node, coro: Coroutine[Any, Any, None]) -> None:
        """Run `node`'s on_message, timed."""
        stat = self.stats.setdefault(node.id, Stat())
        stat.queue = max(stat.queue, node._queue.qsize())
        t0 = clock()
        try:
            await _Timed(coro, stat)
        finally:
            took = clock() - t0
            stat.count += 1
            stat.total += took
            stat.longest = max(stat.longest, took)

    def report(self) -> dict[str, Any]:
        """Per running node that did something, times in milliseconds. Kept as it was once stopped."""
        if not self.running:
            return self._last or {"running": False, "seconds": 0, "nodes": {}}
        nodes = {}
        for id, node in self.rt.nodes.items():
            s = self.stats.get(id) or Stat()
            sent = self.rt.sent_count.get(id, 0) - self._sent.get(id, 0)
            errors = self.rt.error_count.get(id, 0) - self._errors.get(id, 0)
            if not (s.count or s.busy or sent or errors):
                continue
            nodes[id] = {
                "name": node.name,
                "count": s.count,
                "sent": sent,
                "errors": errors,
                "total": round(s.total * 1000, 3),
                "longest": round(s.longest * 1000, 3),
                "busy": round(s.busy * 1000, 3),
                "block": round(s.block * 1000, 3),
                "queue": s.queue,
                "waiting": node._queue.qsize(),
            }
        return {"running": True, "seconds": round(clock() - self._from, 1), "nodes": nodes}
