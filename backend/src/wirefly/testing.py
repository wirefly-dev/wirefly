"""Helpers to unit-test a node in isolation, without the full runtime.

    async def test_multiply():
        h = NodeHarness(Multiply, {"factor": 3})
        await h.start()
        await h.input({"payload": 2})
        assert h.sent == [(0, {"payload": 6})]
        await h.stop()
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

from .context import Context, ContextStores
from .node import Msg, Node
from .runtime import add_chart_point


class FakeRuntime:
    def __init__(self) -> None:
        self.sent: list[tuple[int, Msg]] = []
        self.statuses: dict[str, dict[str, str] | None] = {}
        self.errors: list[tuple[str, Exception, Msg | None]] = []
        self.widget_values: dict[str, Any] = {}
        self.widget_exists = lambda _name: True  # HTML widget files: all exist here
        self.widget_series: dict[str, dict[str, list[dict[str, float]]]] = {}  # node -> series -> points
        self.point_events: list[dict[str, Any]] = []
        self.toasts: list[tuple[str, str]] = []
        self.debugged: list[Msg] = []
        self.contexts = ContextStores()
        self.global_context = self.contexts.global_
        self.services: dict[str, Any] = {}
        self.error_hooks: list[Any] = []
        self.completions: list[tuple[str, Msg]] = []
        self._data_root: Path | None = None
        self.links: list[tuple[str, str, Msg]] = []  # ("deliver", target id, msg) or ("return", "", msg)

    async def route(self, node: Node, msg: Msg, output: int) -> None:
        self.sent.append((output, msg))

    def set_status(self, node_id: str, status: dict[str, str] | None) -> None:
        self.statuses[node_id] = status

    def report_error(self, node: Node, exc: Exception, msg: Msg | None) -> None:
        self.errors.append((node.id, exc, msg))

    def completed(self, node: Node, msg: Msg) -> None:
        self.completions.append((node.id, msg))

    def link_ins(self, node: Node) -> list[Node]:
        return []  # no other node runs here

    def link_targets(self, node: Node, channel: str) -> list[Node]:
        return []

    def link_deliver(self, src: Node, target: Node, msg: Msg) -> None:
        self.links.append(("deliver", target.id, msg))

    def link_return(self, src: Node, msg: Msg) -> None:
        self.links.append(("return", "", msg))

    def flow_context(self, flow_id: str) -> Context:
        return self.contexts.flow(flow_id)

    def node_context(self, node_id: str) -> Context:
        return self.contexts.node(node_id)

    def set_widget_value(self, node_id: str, value: Any) -> None:
        self.widget_values[node_id] = value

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
        self.point_events.append(add_chart_point(self.widget_series, node_id, point, keep, series, replace=replace, window=window))

    def set_widget_series(self, node_id: str, series: dict[str, list[dict[str, float]]]) -> None:
        self.widget_series[node_id] = {k: list(v) for k, v in series.items()}

    def points(self, node_id: str, series: str = "") -> list[float]:
        """The values of a chart's series, oldest first."""
        return [p["v"] for p in self.widget_series.get(node_id, {}).get(series, [])]

    def debug(self, node: Node, value: Any) -> None:
        self.debugged.append(value if isinstance(value, dict) else {"payload": value})

    def data_dir(self, name: str) -> Path:
        """Like the runtime's, in a temporary folder of this harness."""
        from .project import data_dir

        if self._data_root is None:
            self._data_root = Path(tempfile.mkdtemp(prefix="wirefly-data-"))
        return data_dir(self._data_root, name)

    def toast(self, text: str, level: str, duration: float | None = None) -> None:
        self.toasts.append((text, level))


class NodeHarness:
    def __init__(self, node_cls: type[Node], config: dict[str, Any] | None = None, node_id: str = "n1") -> None:
        self.rt = FakeRuntime()
        cfg = node_cls.Config.model_validate(config or {})
        self.node = node_cls(node_id, cfg, self.rt, "flow1")  # type: ignore[arg-type]

    @property
    def sent(self) -> list[tuple[int, Msg]]:
        return self.rt.sent

    @property
    def status(self) -> dict[str, str] | None:
        return self.rt.statuses.get(self.node.id)

    async def start(self) -> None:
        await self.node.on_start()

    async def stop(self) -> None:
        await self.node._stop()

    async def input(self, msg: Msg) -> None:
        """Feed one message directly to on_message (synchronously awaited)."""
        await self.node.on_message(msg, self.node.send)

    async def widget(self, value: Any) -> None:
        await self.node.on_widget(value, self.node.send)

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
