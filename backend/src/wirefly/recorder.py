"""Record and replay: the real messages that reach some nodes, kept in the project, sent again after a change.

A recording is `recordings/<id>.jsonl`: a line about it, then one line per message. The folder is kept out of
git, as real messages may be private.

A replay sends the messages to the nodes they were recorded at, in one of two ways:

- held (the default): in a copy of the deployed flows, a runtime of its own. Only the built-in nodes that work
  on messages run in it (`RUNS`). Any other node, one that shows, sends, writes or asks, and every node of a pack
  or of the project, is replaced by a witness that notes what it would have received. A copy rather than a mark on
  the messages: a node that keeps messages and sends them from a timer would lose the mark, and act for real;
- for real: in the running flows, as if the messages had just come.

A Function node runs in both: Wirefly cannot tell what its code does.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import json
import logging
import math
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar

from .events import sanitize
from .node import Msg, Node, SendFn
from .project import data_dir, write_file
from .registry import Registry
from .runtime import NODE_FAILURES, Runtime, new_msgid

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger("wirefly.recorder")

FOLDER = "recordings"
MAX_MESSAGES = 500
MAX_SIZE = 5 * 1024 * 1024  # characters of JSON in a recording
MAX_NODES = 50
MAX_STEPS = 2000  # of a held replay: a flow that loops stops there
SETTLE = 10.0  # seconds without anything new, while a node still waits (a Delay), before a held replay ends
ID_RE = re.compile(r"\d{4}-\d{2}-\d{2}-\d{6}(-\d+)?")
TAG = "$wirefly"  # {TAG: kind, "v": …} stands for a value JSON does not have

# the built-in nodes that only work on messages: what is not here is held
RUNS = {
    "comment", "env", "catch", "status", "complete", "link-in", "link-out", "link-call",
    "function", "template", "switch", "change", "range", "delay", "trigger", "filter", "silence", "metric",
    "json", "yaml", "xml", "csv", "html", "split", "join", "sort", "batch",
    "subflow-in", "subflow-out",
}  # fmt: skip


class RecordError(ValueError):
    """Why a recording or a replay cannot be done, in words for the user."""


# ------------------------------------------------------------------ messages as JSON


def encode(value: Any, lost: list[str], path: str = "msg", depth: int = 0) -> Any:
    """`value` as JSON holds it. `lost` gets the places of what cannot be kept, replaced by their text."""
    if value is None or isinstance(value, bool | str) or (isinstance(value, int) and value.bit_length() < 10_000):
        return value  # Python refuses to write a longer integer
    if isinstance(value, float):
        return value if math.isfinite(value) else {TAG: "float", "v": repr(value)}
    if isinstance(value, bytes | bytearray | memoryview):
        return {TAG: "bytes", "v": base64.b64encode(bytes(value)).decode()}
    if isinstance(value, datetime):
        return {TAG: "datetime", "v": value.isoformat()}
    if depth < 50:
        if isinstance(value, list | tuple):
            return [encode(v, lost, f"{path}[{i}]", depth + 1) for i, v in enumerate(value)]
        if isinstance(value, dict) and all(isinstance(k, str) for k in value):
            out = {k: encode(v, lost, f"{path}.{k}", depth + 1) for k, v in value.items()}
            return {TAG: "dict", "v": out} if TAG in value else out
    lost.append(path[:200])
    return sanitize(value)


def decode(value: Any) -> Any:
    if isinstance(value, list):
        return [decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if TAG not in value:
        return {k: decode(v) for k, v in value.items()}
    kind, v = value[TAG], value["v"]
    if kind == "bytes":
        return base64.b64decode(v)
    if kind == "float":
        return float(v)
    if kind == "datetime":
        return datetime.fromisoformat(v)
    return {k: decode(x) for k, x in v.items()}


# ------------------------------------------------------------------ recording


class Recorder:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.nodes: set[str] = set()  # recorded now: read at every message, empty most of the time
        self.about: dict[str, Any] = {}
        self._lines: list[str] = []
        self._size = 0
        self._began = 0.0
        self._ending: asyncio.Task[None] | None = None
        self.replay: Replay | None = None  # the last one

    # what is on disk

    def _root(self) -> Path:
        if self.rt.project_root is None:
            raise RecordError("no project folder: there is nowhere to keep a recording")
        return self.rt.project_root

    def _path(self, rid: str) -> Path:
        if not ID_RE.fullmatch(rid):
            raise KeyError(rid)
        path = self._root() / FOLDER / f"{rid}.jsonl"
        if not path.is_file():
            raise KeyError(rid)
        return path

    def list(self) -> list[dict[str, Any]]:
        """What is known of each recording, the newest first."""
        out = []
        for path in sorted((self._root() / FOLDER).glob("*.jsonl"), key=lambda p: p.stem, reverse=True):
            try:
                with path.open(encoding="utf-8") as f:
                    about = json.loads(f.readline())
                out.append({**about, "id": path.stem, "size": path.stat().st_size})
            except (OSError, ValueError, TypeError):
                log.warning("unreadable recording: %s", path)
        return out

    def load(self, rid: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        try:
            lines = self._path(rid).read_text(encoding="utf-8").splitlines()
            return {**json.loads(lines[0]), "id": rid}, [json.loads(line) for line in lines[1:]]
        except (OSError, ValueError, IndexError, TypeError) as exc:
            raise RecordError(f"this recording cannot be read: {exc}") from exc

    def delete(self, rid: str) -> None:
        self._path(rid).unlink()
        self.changed()

    # now

    def start(self, nodes: list[str]) -> None:
        if self.nodes or self._ending:
            raise RecordError("a recording is already running: stop it first")
        self._root()
        nodes = list(dict.fromkeys(nodes))
        if not nodes:
            raise RecordError("select the nodes to record")
        if len(nodes) > MAX_NODES:
            raise RecordError(f"at most {MAX_NODES} nodes at a time")
        names = {}
        for nid in nodes:
            node = self.rt.nodes.get(nid)
            if node is None:
                raise RecordError(f"{nid} is not running: deploy it first (in a subflow, record the nodes around it)")
            if not node.inputs:
                raise RecordError(f"{title(node)} receives no messages: record the node after it")
            names[nid] = {"name": title(node), "type": node.type}
        self._lines, self._size, self._began = [], 0, time.monotonic()
        self.about = {
            "created": datetime.now().astimezone().isoformat(timespec="seconds"),
            "nodes": names,
            "count": 0,
            "skipped": 0,
            "full": False,
        }
        self.nodes = set(nodes)
        self.changed()

    def add(self, node: Node, msg: Msg) -> None:
        """A message enters a recorded node. Written as JSON now: the node may change it."""
        lost: list[str] = []
        try:
            entry = {"at": round(time.monotonic() - self._began, 3), "node": node.id, "msg": encode(msg, lost)}
            if lost:
                entry["lost"] = lost[:20]
            line = json.dumps(entry)  # ASCII: a lone surrogate cannot be written otherwise
        except Exception:  # whatever a node sends, recording it must not stop the message
            log.exception("message not recorded")
            line = ""
        if not line or len(line) > MAX_SIZE:
            self.about["skipped"] += 1
        elif self._size + len(line) > MAX_SIZE:
            self._finish()
            return
        else:
            self._lines.append(line)
            self._size += len(line)
            self.about["count"] += 1
        self.changed()
        if len(self._lines) >= MAX_MESSAGES:
            self._finish()

    def _finish(self) -> None:
        self.nodes = set()
        self.about["full"] = True
        self._ending = asyncio.get_running_loop().create_task(self._end())

    async def _end(self) -> None:
        try:
            await self._save()
        except OSError as exc:
            log.exception("recording not saved")
            self.rt.bus.emit({"t": "toast", "text": f"The recording could not be saved: {exc}", "level": "error", "admins": True})
        finally:
            self._ending = None
            self.changed()

    async def stop(self) -> str | None:
        """End the recording and keep it. Its id, or None when no message came (nothing is kept)."""
        if self._ending:
            await self._ending
            return None
        if not self.nodes:
            raise RecordError("nothing is being recorded")
        self.nodes = set()
        try:
            return await self._save()
        finally:
            self.changed()

    async def _save(self) -> str | None:
        lines, about = self._lines, self.about
        self._lines, self.about = [], {}
        if not lines:
            return None
        root = self._root()

        def write() -> str:
            folder = data_dir(root, FOLDER)
            base = rid = f"{datetime.now():%Y-%m-%d-%H%M%S}"
            n = 1
            while (folder / f"{rid}.jsonl").exists():
                n += 1
                rid = f"{base}-{n}"
            text = "\n".join([json.dumps(about, ensure_ascii=False), *lines]) + "\n"
            write_file(folder / f"{rid}.jsonl", text, 0o600)
            return rid

        return await asyncio.to_thread(write)

    async def close(self) -> None:
        """Wirefly stops: what is recorded is kept."""
        if self.replay:
            await self.replay.stop()
        if self.nodes or self._ending:
            await self.stop()

    def state(self) -> dict[str, Any]:
        return {"recording": {**self.about, "nodes": self.about["nodes"]} if self.nodes else None}

    def changed(self) -> None:
        self.rt.bus.emit({"t": "recording", **self.state()})

    # again

    def start_replay(self, rid: str, index: int | None = None, pace: str = "fast", hold: bool = True) -> Replay:
        if self.replay and self.replay.running:
            raise RecordError("a replay is already running: stop it first")
        _, messages = self.load(rid)
        if index is not None:
            if not 0 <= index < len(messages):
                raise KeyError(index)
            messages = [messages[index]]
        self.replay = Replay(self.rt, rid, messages, pace == "recorded", hold)
        self.replay.start()
        return self.replay


def title(node: Node) -> str:
    return node.name or node.label or node.type


# ------------------------------------------------------------------ replay


class Witness(Node):
    """In place of a node that would act: notes what it would have received."""

    held_label: ClassVar[str] = ""

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        self._rt.note("held", self, msg)  # type: ignore[attr-defined]


def held_registry(real: Registry, used: set[str], runs: set[str] = RUNS) -> Registry:
    """The registry of a held replay: the nodes of `runs` as they are, a witness for every other."""
    out = copy.copy(real)
    out._types, out._sources, out._packs = dict(real._types), dict(real._sources), dict(real._packs)
    for t in used | set(real._types):
        cls = real.get(t)
        if cls is not None and (real.source(t) == "subflow" or (t in runs and real.source(t) == "builtin")):
            continue
        out._types[t] = type(
            "Witness",
            (Witness,),
            {
                "type": t,
                "label": cls.label if cls else t,
                "inputs": cls.inputs if cls else 1,
                "outputs": cls.outputs if cls else 1,
            },
        )
    return out


class Sandbox(Runtime):
    """The copy of the flows a held replay runs in."""

    def __init__(self, registry: Registry, replay: Replay) -> None:
        super().__init__(registry)
        self.replay = replay

    def note(self, kind: str, node: Node, msg: Msg | None, **more: Any) -> None:
        self.replay.note(kind, node.id, title(node), node.type, msg, **more)

    async def route(self, node: Node, msg: Msg, output: int) -> None:
        self.note("sent", node, msg, output=output)
        await super().route(node, msg, output)

    def report_error(self, node: Node, exc: BaseException, msg: Msg | None) -> None:
        self.note("error", node, msg, text=f"{type(exc).__name__}: {exc}")
        super().report_error(node, exc, msg)


def busy(rt: Runtime) -> list[str]:
    """The nodes that have not finished."""
    return [title(n) for n in rt.nodes.values() if n._busy or n._tasks or not n._queue.empty()]


class Replay:
    def __init__(self, runtime: Runtime, rid: str, messages: list[dict[str, Any]], paced: bool, hold: bool) -> None:
        self.rt, self.rid, self.messages, self.paced, self.hold = runtime, rid, messages, paced, hold
        self.running = False
        self.sent = 0
        self.steps: list[dict[str, Any]] = []
        self.ending = ""  # why it ended before its natural end
        self._task: asyncio.Task[None] | None = None
        self._full = asyncio.Event()

    def start(self) -> None:
        self.running = True
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self.ending = "stopped"
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def note(self, kind: str, node: str, name: str, type_: str, msg: Msg | None, **more: Any) -> None:
        if len(self.steps) >= MAX_STEPS:
            self._full.set()
            return
        self.steps.append({"kind": kind, "node": node, "name": name, "type": type_, "msg": sanitize(msg), **more})

    def report(self, steps: bool = True) -> dict[str, Any]:
        out = {
            "recording": self.rid,
            "running": self.running,
            "hold": self.hold,
            "sent": self.sent,
            "total": len(self.messages),
            "ending": self.ending,
            "step_count": len(self.steps),
        }
        return {**out, "steps": self.steps} if steps else out

    def _tell(self) -> None:
        self.rt.bus.emit({"t": "replay", **self.report(steps=False)})

    async def _run(self) -> None:
        target: Runtime = self.rt
        try:
            self._tell()
            if self.hold:
                target = await self._sandbox()
            await self._feed(target)
            if isinstance(target, Sandbox):
                await self._settle(target)
        except NODE_FAILURES as exc:
            log.exception("replay failed")
            self.ending = f"failed: {exc}"
        finally:
            if target is not self.rt:
                await target.stop()
            self.running = False
            self._tell()

    async def _sandbox(self) -> Sandbox:
        rt = self.rt
        used = {n.type for part in (*rt.flows, *rt.subflows) for n in part.nodes}
        box = Sandbox(held_registry(rt.registry, used), self)
        # the values the flows keep, copied: what the replay changes is not seen by the real ones
        for scope in ("flow", "node"):
            for cid, ctx in getattr(rt.contexts, f"{scope}s").items():
                _copy_context(ctx, getattr(box.contexts, scope)(cid))
        _copy_context(rt.contexts.global_, box.contexts.global_)
        await box.deploy(copy.deepcopy(rt.flows), copy.deepcopy(rt.subflows))
        self.steps.clear()  # a node that sends at start: not an answer to a message
        return box

    async def _feed(self, target: Runtime) -> None:
        told, before = time.monotonic(), None
        for m in self.messages:
            if self.paced and before is not None:
                await asyncio.sleep(max(0.0, m["at"] - before))
            before = m["at"]
            if self._full.is_set():
                return
            node = target.nodes.get(m["node"])
            if node is None:
                self.note("missing", m["node"], m["node"], "", None, text="this node is not in the deployed flow")
            else:
                while node._queue.full():  # not a message lost because we are faster than the node
                    await asyncio.sleep(0.01)
                node._deliver({**decode(m["msg"]), "_msgid": new_msgid()})
            self.sent += 1
            await asyncio.sleep(0)
            if self.paced or time.monotonic() - told > 0.25:
                told = time.monotonic()
                self._tell()

    async def _settle(self, box: Sandbox) -> None:
        """Until every node is done, or only waits."""
        seen, since = -1, time.monotonic()
        while working := busy(box):
            if self._full.is_set():
                self.ending = f"stopped after {MAX_STEPS} steps: does the flow loop?"
                return
            if len(self.steps) != seen:
                seen, since = len(self.steps), time.monotonic()
            elif time.monotonic() - since > SETTLE:
                self.ending = f"not finished: {', '.join(working[:3])} still waiting"
                return
            await asyncio.sleep(0.02)
        if self._full.is_set():
            self.ending = f"stopped after {MAX_STEPS} steps: does the flow loop?"


def _copy_context(source: Any, target: Any) -> None:
    for key, value in source.items().items():
        try:
            target.set(key, copy.deepcopy(value))
        except Exception:  # noqa: BLE001 - a connection, a lock…: the copy does without
            log.debug("context value %r not copied for the replay", key)
