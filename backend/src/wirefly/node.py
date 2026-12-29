"""The `Node` base class — the whole public API a node author needs.

A node is a Python class with some metadata, a Pydantic `Config` model (the UI
builds its configuration form from it) and a few async hooks:

    class Multiply(Node):
        type = "multiply"
        label = "Multiply"
        category = "logic"

        class Config(Node.Config):
            factor: float = 2.0

        async def on_message(self, msg, send):
            msg["payload"] *= self.config.factor
            await send(msg)

Messages are plain dicts (JSON-compatible values plus `bytes`), following the
Node-RED convention: `msg["payload"]`, `msg["topic"]`, free extra keys.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from wirefly.context import Context  # noqa: F401 — kept importable from here (packs)
from wirefly.fields import Field, check_rule_fields

if TYPE_CHECKING:
    from pathlib import Path

    from .runtime import Runtime

Msg = dict[str, Any]
SendFn = Callable[..., Awaitable[None]]
StatusColor = Literal["green", "blue", "yellow", "red", "grey"]
Category = Literal["common", "function", "logic", "network", "home", "parser", "sequence", "dashboard", "storage", "desktop", "voice", "servers"]
# a category of its own (a pack's, such as "docker"): lowercase words joined by "-", shown after the built-in ones
CATEGORY_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")

log = logging.getLogger("wirefly.node")


# What a node's code may raise without taking the node down. SystemExit / KeyboardInterrupt
# (e.g. `sys.exit()` in a Function node) would otherwise silently kill the node's task.
NODE_FAILURES: tuple[type[BaseException], ...] = (Exception, SystemExit, KeyboardInterrupt)


def new_msgid() -> str:
    return uuid.uuid4().hex[:8]


def code_field(default: str = "", title: str = "Code") -> Any:
    """A config field edited with the code editor (stored as a .py file on disk)."""
    return Field(default=default, title=title, json_schema_extra={"format": "code"})


def text_field(default: str = "", title: str | None = None) -> Any:
    """A multi-line text field."""
    return Field(default=default, title=title, json_schema_extra={"format": "textarea"})


def show_if(**conditions: Any) -> dict[str, Any]:
    """Schema extra: only show the field in the editor when other fields have these values.

        interval: float = Field(default=60, json_schema_extra=show_if(repeat="interval"))
        x: str = Field(default="", json_schema_extra={**show_if(mode=["a", "b"]), "format": "textarea"})

    A list means "any of these values".
    """
    return {"x-show-if": conditions}


def show_if_any(*conditions: dict[str, Any]) -> dict[str, Any]:
    """Schema extra: show the field when any of these conditions holds (each one as in `show_if`).

        period: float = Field(default=60, json_schema_extra=show_if_any({"aggregate": ["avg"]}, {"kind": ["candle"]}))
    """
    return {"x-show-if": list(conditions)}


def node_list_field(title: str = "Nodes", **conditions: Any) -> Any:
    """A list of node ids of the same flow, picked in the editor."""
    extra: dict[str, Any] = {"format": "node-list"}
    if conditions:
        extra.update(show_if(**conditions))
    return Field(default=[], title=title, json_schema_extra=extra)  # pydantic copies it per instance


def _check_msg(msg: Any, output: int) -> Msg:
    if not isinstance(msg, dict):
        raise ValueError(
            f"send(): a message must be a dict such as {{'payload': ...}}, got {type(msg).__name__} on output {output}"
        )
    return msg


class WidgetHandle:
    """What a node uses to drive its dashboard widget."""

    def __init__(self, node: Node) -> None:
        self._node = node

    @property
    def value(self) -> Any:
        return self._node._rt.widget_values.get(self._node.id)

    def set(self, value: Any) -> None:
        """Set the widget's value (pushed to every connected dashboard)."""
        self._node._rt.set_widget_value(self._node.id, value)

    def append(
        self,
        value: float | dict[str, float],
        keep: int = 50,
        series: str | None = None,
        *,
        replace: bool = False,
        window: float | None = None,
    ) -> None:
        """Append a point to the widget's time series (charts): to `series` (the default one when None),
        replacing its last point with `replace`, dropping points older than `window` seconds; `keep` points
        at most per series."""
        self._node._rt.append_widget_point(self._node.id, value, keep, series or "", replace=replace, window=window)

    def set_series(self, series: dict[str, list[dict[str, float]]]) -> None:
        """Replace every series of the widget's chart: `{name: [{t, v}, ...]}`, `{}` to clear it."""
        self._node._rt.set_widget_series(self._node.id, series)

    def toast(self, text: str, level: str = "info", duration: float | None = None) -> None:
        """Show a notification on every connected dashboard (`duration` in seconds)."""
        self._node._rt.toast(text, level, duration)


class Node:
    # ---- metadata (override in subclasses) ----
    type: ClassVar[str] = ""
    label: ClassVar[str] = ""
    category: ClassVar[Category | str] = "common"  # a built-in one, or a pack's own (CATEGORY_RE)
    icon: ClassVar[str] = "box"  # a lucide icon name, kebab-case
    description: ClassVar[str] = ""
    inputs: ClassVar[int] = 1
    outputs: ClassVar[int] = 1
    output_labels: ClassVar[list[str]] = []
    widget: ClassVar[str | None] = None  # dashboard widget kind, e.g. "gauge"
    # a node that keeps messages for later (Delay, Link call) reports completion itself, with complete()
    defers_completion: ClassVar[bool] = False
    # servers the node needs, wired to its service ports: slot -> kind, e.g. {"broker": "mqtt"}
    uses: ClassVar[dict[str, str]] = {}
    # Markdown help shown in the editor. By default: the class docstring (its first line is
    # the short description of the palette). Set it explicitly to load it from elsewhere.
    help: ClassVar[str | None] = None

    class Config(BaseModel):
        model_config = ConfigDict(extra="ignore")
        name: str = Field(default="", title="Name")

        @classmethod
        def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
            super().__pydantic_init_subclass__(**kwargs)
            check_rule_fields(cls)  # check=/regex= on a non-str field: refused when the class is defined

    # ---- lifecycle ----

    def __init__(self, id: str, config: BaseModel, runtime: Runtime, flow_id: str) -> None:
        self.id = id
        self.config = config
        self.flow_id = flow_id
        self.servers: dict[str, Server] = {}  # slot -> the running server wired to it (set before start)
        self._rt = runtime
        self._queue: asyncio.Queue[Msg] = asyncio.Queue(maxsize=1000)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._worker: asyncio.Task[None] | None = None
        self._busy = False  # in on_message now
        self.context = runtime.node_context(id)  # kept across redeploys (and restarts, see context.py)
        self.env: dict[str, str] = {}  # parameters of the enclosing subflow instance
        self.ui = WidgetHandle(self)
        self.log = logging.getLogger(f"wirefly.{self.type}.{id}")

    @property
    def name(self) -> str:
        return self.config.name or self.label or self.type  # type: ignore[attr-defined]

    @property
    def flow(self) -> Context:
        """Context shared by every node of the same flow tab."""
        return self._rt.flow_context(self.flow_id)

    @property
    def global_(self) -> Context:
        """Context shared by every node of the runtime."""
        return self._rt.global_context

    async def on_start(self) -> None:
        """Called once when the node is deployed. Open connections, start timers…"""

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        """Called for every incoming message. Default: pass through."""
        await send(msg)

    async def on_widget(self, value: Any, send: SendFn) -> None:
        """Called when a user interacts with the node's dashboard widget."""

    async def on_widget_set(self, topic: str | None, value: Any) -> None:
        """An HTML widget changed the value it shows (`wirefly.set(topic, value)`): every screen gets it, and
        nothing goes out. Default: with a topic, that key of the value (an object); without, the whole value."""
        if topic is None:
            self.ui.set(value)
            return
        current = self.ui.value
        self.ui.set({**current, topic: value} if isinstance(current, dict) else {topic: value})

    async def on_stop(self) -> None:
        """Called when the node is removed or redeployed. Release resources."""

    # ---- helpers for node authors ----

    async def send(self, msg: Msg | list[Msg | None] | None, output: int = 0) -> None:
        """Send a message on an output.

        `send(msg)` → output 0, `send(msg, 1)` → output 1,
        `send([a, None, b])` → one message per output (Node-RED style).
        """
        if msg is None:
            return
        if isinstance(msg, list):
            batch = [(i, _check_msg(m, i)) for i, m in enumerate(msg) if m is not None]  # all or nothing
            for i, m in batch:
                await self._rt.route(self, m, i)
            return
        if isinstance(output, bool) or not isinstance(output, int) or output < 0:
            raise ValueError(f"send(): output must be an index ≥ 0, got {output!r}")
        await self._rt.route(self, _check_msg(msg, output), output)

    def status(self, color: StatusColor, text: str = "") -> None:
        """Show a status under the node in the editor."""
        self._rt.set_status(self.id, {"color": color, "text": text})

    def complete(self, msg: Msg) -> None:
        """Tell the runtime this node has finished with `msg` (feeds the Complete nodes watching it).

        Called for you when on_message returns; a node with `defers_completion = True` calls it when it
        is really done, for example once the message it held back is sent.
        """
        self._rt.completed(self, msg)

    def clear_status(self) -> None:
        self._rt.set_status(self.id, None)

    def new_message(self, payload: Any = None, topic: str = "", **extra: Any) -> Msg:
        return {"_msgid": new_msgid(), "payload": payload, "topic": topic, **extra}

    def create_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Start a background task that is cancelled automatically on stop."""
        task = asyncio.create_task(self._guard(coro))
        self._tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if t.cancelled():
                coro.close()  # cancelled before it ran: avoid "never awaited" warnings

        task.add_done_callback(done)
        return task

    async def _guard(self, coro: Coroutine[Any, Any, Any]) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except NODE_FAILURES as exc:  # surface every error to the user; the node keeps running
            self._rt.report_error(self, exc, None)

    # ---- runtime plumbing (not for node authors) ----

    def _deliver(self, msg: Msg, source: str = "", *, held: bool = False) -> None:
        """Queue a message for on_message. `source`: the node it comes from; `held`: let in by the debugger
        (a breakpoint does not hold it again)."""
        debugger = getattr(self._rt, "debugger", None)
        if not held and debugger is not None and debugger.active and debugger.hold(self, msg, source):
            return
        try:
            self._queue.put_nowait(msg)
        except asyncio.QueueFull:
            self.status("red", "queue full — dropping messages")
            return
        health = getattr(self._rt, "health", None)
        if health is not None:
            health.received[self.id] = time.time()
        recorder = getattr(self._rt, "recorder", None)
        if recorder is not None and self.id in recorder.nodes:
            recorder.add(self, msg)

    async def _wirefly_inputs(self) -> None:  # a name no node defines: a node of its own `_run` broke input
        while True:
            msg = await self._queue.get()
            self._busy = True
            try:
                profiler = getattr(self._rt, "profiler", None)
                if profiler is not None and profiler.running:
                    await profiler.handle(self, self.on_message(msg, self.send))
                else:
                    await self.on_message(msg, self.send)
            except asyncio.CancelledError:
                raise
            except NODE_FAILURES as exc:
                self._rt.report_error(self, exc, msg)
            else:
                if not type(self).defers_completion:
                    self._rt.completed(self, msg)
            finally:
                self._busy = False

    async def _start(self) -> None:
        await self.on_start()
        if self.inputs:
            self._worker = asyncio.create_task(self._wirefly_inputs())

    async def _stop(self) -> None:
        if self._worker:
            self._worker.cancel()
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*([self._worker] if self._worker else []), *self._tasks, return_exceptions=True)
        await self.on_stop()

    @classmethod
    def help_text(cls) -> str:
        """Markdown help: `help` if set, else the class's own docstring (not inherited)."""
        if cls.help:
            return inspect.cleandoc(cls.help)
        doc = cls.__dict__.get("__doc__")
        return inspect.cleandoc(doc) if doc else ""

    @classmethod
    def describe(cls) -> dict[str, Any]:
        """Metadata sent to the editor (palette + auto-generated config form)."""
        if not isinstance(cls.category, str) or len(cls.category) > 32 or not CATEGORY_RE.match(cls.category):
            raise ValueError(f"category {cls.category!r}: lowercase words joined by '-', such as 'docker' or 'home-lab'")
        return {
            "type": cls.type,
            "label": cls.label or cls.type,
            "category": cls.category,
            "icon": cls.icon,
            "description": cls.description or cls.help_text().split("\n")[0],
            "help": cls.help_text(),
            "inputs": cls.inputs,
            "outputs": cls.outputs,
            "outputLabels": cls.output_labels or None,
            "widget": cls.widget,
            "uses": dict(cls.uses) or None,
            "provides": getattr(cls, "provides", None),
            "config": cls.Config.model_json_schema(),
        }

    def data_dir(self, name: str) -> Path:
        """`<project>/<name>/`, created and added to the project's .gitignore: for the node's own files
        (pairing keys, caches…) that must survive a restart. `name`: lowercase letters, digits, - and _."""
        return self._rt.data_dir(name)

    def server(self, slot: str) -> Server | None:
        """The server wired to this node's service port `slot`, or None when nothing is connected."""
        return self.servers.get(slot)


class Server(Node):
    """A shared connection (an MQTT broker, an HTTP endpoint…) that other nodes use through a service wire.

    A server node has no message input or output, only a service port. The nodes wired to it get it
    with `self.server("<slot>")`; it starts before them and they restart when it changes. Subclasses
    set `provides` (the kind of service, e.g. "mqtt") and open/close their connection in
    `on_start` / `on_stop`.
    """

    category: ClassVar[Category | str] = "servers"
    inputs = 0
    outputs = 0
    provides: ClassVar[str] = ""

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        """No input."""
