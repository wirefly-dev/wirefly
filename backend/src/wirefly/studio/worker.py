"""Isolated worker for the Node Studio: `python -m wirefly.studio.worker`.

Reads one JSON request on stdin, writes one JSON report on stdout. It runs in its
own process so that broken user code (infinite loop, crash, blocking call) can
never affect the runtime — the parent simply kills it after a timeout.

Requests:
    {"action": "describe", "code": "...", "filename": "my_node.py"}
    {"action": "run", "code": "...", "filename": "...", "type": "my-node",
     "config": {...}, "steps": [{"input": {...}} | {"wait": 0.5} | {"widget": value}]}

Both may carry "paths": folders appended to sys.path first (packs' packages and dependencies).
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import sys
import time
import traceback
import types
from typing import Any

from pydantic import ValidationError

from ..events import sanitize
from ..fields import validate_config
from ..node import Node
from ..testing import NodeHarness

MAX_WAIT = 30.0


# ------------------------------------------------------------------ loading


def problem(message: str, line: int | None = None, column: int | None = None, kind: str = "error") -> dict[str, Any]:
    return {"message": message, "line": line, "column": column, "kind": kind}


def user_line(exc: BaseException, filename: str) -> int | None:
    """Deepest traceback line that belongs to the user's file."""
    line = None
    for frame in traceback.extract_tb(exc.__traceback__):
        if frame.filename == filename:
            line = frame.lineno
    return line


def load_module(code: str, filename: str) -> tuple[types.ModuleType | None, list[dict[str, Any]]]:
    try:
        compiled = compile(code, filename, "exec")
    except SyntaxError as exc:
        return None, [problem(f"SyntaxError: {exc.msg}", exc.lineno, exc.offset)]
    module = types.ModuleType("wirefly_studio_node")
    module.__file__ = filename
    sys.modules[module.__name__] = module  # pydantic resolves annotations through sys.modules
    try:
        exec(compiled, module.__dict__)  # noqa: S102 - running the user's node is the point
    except Exception as exc:  # noqa: BLE001
        return None, [problem(f"{type(exc).__name__}: {exc}", user_line(exc, filename))]
    return module, []


def node_classes(module: types.ModuleType) -> list[type[Node]]:
    declared = getattr(module, "NODES", None)
    if declared is not None:
        return [c for c in declared if isinstance(c, type) and issubclass(c, Node)]
    return [
        obj
        for obj in vars(module).values()
        if isinstance(obj, type) and issubclass(obj, Node) and obj.__module__ == module.__name__
    ]


def typed(classes: list[type[Node]]) -> list[type[Node]]:
    """The real nodes: classes with a `type` (others are helper/base classes)."""
    return [c for c in classes if c.type]


def check_class(cls: type[Node]) -> list[dict[str, Any]]:
    """Static checks that would otherwise only fail at deploy time."""
    out = []
    if not cls.help_text():
        out.append(problem(f"{cls.__name__}: add a docstring — it becomes the node's help in the editor", kind="warning"))
    if not cls.label:
        out.append(problem(f"{cls.__name__}: no `label` — the palette will show the type", kind="warning"))
    try:
        defaults = cls.Config()
    except ValidationError as exc:
        missing = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
        out.append(problem(f"{cls.__name__}.Config: every field needs a default ({missing})"))
    else:
        # pydantic does not validate defaults: a default that breaks its own rule is checked here
        for error in validate_config(cls, defaults.model_dump()):
            out.append(
                problem(
                    f"{cls.__name__}.Config: default of '{error['field']}' breaks its own rule — {error['message']}"
                )
            )
    return out


def describe(code: str, filename: str) -> dict[str, Any]:
    module, problems = load_module(code, filename)
    if module is None:
        return {"ok": False, "nodes": [], "problems": problems}
    found = node_classes(module)
    classes = typed(found)
    if not found:
        problems.append(problem("no Node subclass found — define `class MyNode(Node): ...`"))
    elif not classes:
        problems.append(problem(f"{found[0].__name__}: set a `type` (unique id, e.g. 'my-node')"))
    for helper in (c for c in found if not c.type and classes):
        problems.append(problem(f"{helper.__name__} has no `type`: treated as a helper class, not a node", kind="warning"))
    seen: dict[str, str] = {}
    for cls in classes:
        if cls.type in seen:
            problems.append(problem(f"{cls.__name__} and {seen[cls.type]} both use type {cls.type!r}"))
        seen[cls.type] = cls.__name__
    nodes = []
    for cls in classes:
        problems += check_class(cls)
        try:
            nodes.append(cls.describe())
        except Exception as exc:  # noqa: BLE001
            problems.append(problem(f"{cls.__name__}.describe(): {type(exc).__name__}: {exc}", user_line(exc, filename)))
    ok = not any(p["kind"] == "error" for p in problems)
    return {"ok": ok, "nodes": nodes, "problems": problems}


# ---------------------------------------------------------------------- run


class _Collector(logging.Handler):
    def __init__(self, sink: list[dict[str, Any]], t0: float) -> None:
        super().__init__()
        self.sink, self.t0 = sink, t0

    def emit(self, record: logging.LogRecord) -> None:
        self.sink.append({"t": ms(self.t0), "level": record.levelname.lower(), "text": record.getMessage()})


def ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


async def run(req: dict[str, Any]) -> dict[str, Any]:
    code, filename = req["code"], req.get("filename", "node.py")
    module, problems = load_module(code, filename)
    if module is None:
        return {"ok": False, "problems": problems}
    classes = typed(node_classes(module))
    wanted = req.get("type")
    cls = next((c for c in classes if c.type == wanted), None) if wanted else (classes[0] if classes else None)
    if cls is None:
        return {"ok": False, "problems": [problem(f"node type {wanted!r} not found in the file")]}

    config = req.get("config") or {}
    config_errors = validate_config(cls, config)
    if config_errors:
        return {
            "ok": False,
            "problems": [
                problem(f"config{'.' + e['field'] if e['field'] else ''}: {e['message']}", kind="config")
                for e in config_errors
            ],
        }
    h = NodeHarness(cls, config, node_id="studio")

    t0 = time.perf_counter()
    events: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    rt = h.rt

    # record every interaction of the node with the (fake) runtime, timestamped
    async def route(node: Node, msg: dict[str, Any], output: int) -> None:
        events.append({"t": ms(t0), "kind": "output", "output": output, "msg": sanitize(msg)})

    def set_status(node_id: str, status: dict[str, str] | None) -> None:
        events.append({"t": ms(t0), "kind": "status", "status": sanitize(status)})

    def report_error(node: Node, exc: Exception, msg: dict[str, Any] | None) -> None:
        events.append(error_event(exc, filename, t0))

    def set_widget_value(node_id: str, value: Any) -> None:
        rt.widget_values[node_id] = value  # self.ui.value reads it back, as in the runtime
        events.append({"t": ms(t0), "kind": "widget", "value": sanitize(value)})

    def append_widget_point(node_id: str, value: float | dict[str, float], keep: int = 50, series: str = "", **_: Any) -> None:
        event = {"t": ms(t0), "kind": "point", "value": sanitize(value)}
        if series:
            event["series"] = series
        events.append(event)

    def toast(text: str, level: str = "info", duration: float | None = None) -> None:
        events.append({"t": ms(t0), "kind": "toast", "text": sanitize(text), "level": sanitize(level)})

    rt.route, rt.set_status, rt.report_error = route, set_status, report_error  # type: ignore[method-assign]
    rt.set_widget_value, rt.toast = set_widget_value, toast  # type: ignore[method-assign]
    def set_widget_series(node_id: str, series: dict[str, Any]) -> None:
        events.append({"t": ms(t0), "kind": "series", "value": sanitize(series)})

    rt.append_widget_point = append_widget_point  # type: ignore[method-assign]
    rt.set_widget_series = set_widget_series  # type: ignore[method-assign]

    handler = _Collector(logs, t0)
    logging.getLogger("wirefly").addHandler(handler)
    logging.getLogger("wirefly").setLevel(logging.DEBUG)
    stdout = io.StringIO()

    with contextlib.redirect_stdout(stdout):
        try:
            await h.node.on_start()  # inputs are then fed step by step, not through the queue
        except Exception as exc:  # noqa: BLE001
            events.append(error_event(exc, filename, t0, phase="on_start"))
            return finish(events, logs, stdout, t0, ok=False)

        for i, step in enumerate(req.get("steps") or []):
            events.append({"t": ms(t0), "kind": "step", "index": i})
            try:
                if "input" in step:
                    msg = step["input"] if isinstance(step["input"], dict) else {"payload": step["input"]}
                    msg.setdefault("_msgid", f"test{i}")
                    await h.node.on_message(msg, h.node.send)
                elif "wait" in step:
                    await asyncio.sleep(min(float(step["wait"]), MAX_WAIT))
                elif "widget" in step:
                    await h.node.on_widget(step["widget"], h.node.send)
            except Exception as exc:  # noqa: BLE001
                events.append(error_event(exc, filename, t0, step=i))
            await asyncio.sleep(0)  # let tasks started by the step run

        try:
            await h.stop()
        except Exception as exc:  # noqa: BLE001
            events.append(error_event(exc, filename, t0, phase="on_stop"))

    return finish(events, logs, stdout, t0, ok=True)


def error_event(exc: BaseException, filename: str, t0: float, **extra: Any) -> dict[str, Any]:
    tb = "".join(traceback.format_exception(exc))
    return {
        "t": ms(t0),
        "kind": "error",
        "message": f"{type(exc).__name__}: {exc}",
        "line": user_line(exc, filename),
        "traceback": tb,
        **extra,
    }


def finish(
    events: list[dict[str, Any]], logs: list[dict[str, Any]], stdout: io.StringIO, t0: float, ok: bool
) -> dict[str, Any]:
    printed = stdout.getvalue()
    if printed:
        logs.append({"t": ms(t0), "level": "print", "text": printed.rstrip("\n")})
    return {"ok": ok, "events": events, "logs": logs, "duration_ms": ms(t0)}


# --------------------------------------------------------------------- main


def main() -> None:
    req = json.loads(sys.stdin.read())
    # The report is written to a private copy of stdout; fd 1 itself is pointed at stderr so that
    # nothing the user's code writes (print, os.write(1, …), C extensions) can corrupt it.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = io.StringIO()
    for path in req.get("paths") or []:  # appended: Wirefly's own packages always win
        if isinstance(path, str) and path not in sys.path:
            sys.path.append(path)
    try:
        if req.get("action") == "describe":
            report = describe(req["code"], req.get("filename", "node.py"))
        else:
            report = asyncio.run(run(req))
    finally:
        sys.stdout = sys.__stdout__
    try:
        text = json.dumps(report, default=str, allow_nan=False)
    except ValueError:  # NaN, an integer too large to print…: the report must stay readable JSON
        text = json.dumps(sanitize(report), allow_nan=False)
    out.write(text)
    out.flush()


if __name__ == "__main__":
    main()
