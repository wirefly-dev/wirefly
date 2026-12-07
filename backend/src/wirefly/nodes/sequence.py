"""Sequence nodes: Split cuts a value into parts, Join puts them back together (Node-RED's msg.parts)."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field

from ..node import Msg, Node, SendFn, new_msgid, show_if
from ._props import del_prop, get_prop, has_prop, set_prop
from ._seq import new_parts, unescape

MAX_WAITING = 1000  # join: messages (manual) or parts (automatic) held at once, all groups together
KINDS = ("string", "array", "object", "buffer")
_NOT_COLLECTED = ("parts", "complete", "reset")  # keys left out of a collected whole message


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _whole_message(property: str) -> bool:
    """Join manual: an empty property (or just "msg.") collects the whole message."""
    return property.removeprefix("msg.") == ""


class Split(Node):
    r"""Splits a text, a list, an object or bytes into parts, each sent as its own message.

    Cuts the value at **Property** into pieces and sends each piece as a message, carrying the
    information Node-RED puts in `msg.parts`, so that a Join node can put the pieces back together.

    ### Inputs
    - **Property** (`msg.payload` by default) — the text, list, object or bytes to split. Any other
      value is sent on unchanged.

    ### Outputs
    - **Output** — one message per part, with the property replaced by the part. An empty list or
      object sends nothing.

    ### Configuration
    - **Property** — the property to split: `msg.payload` (default) or a nested path such as `msg.data.raw`.
    - **Split text by** — `separator` (default) cuts the text at **Text separator**; `length` cuts it into
      pieces of **Text length** characters.
    - **Text separator** — what the text is cut at. Default `\n` (a line feed). The escapes `\n`, `\r`,
      `\t` and `\\` are interpreted.
    - **Text length** — the number of characters of each piece when the text is split by length. Default 1.
    - **Array chunk length** — the number of elements in each message. Default 1: one element per message.
    - **Bytes chunk length** — the number of bytes in each piece. Default 1.
    - **Copy key to** — where the key of each value of an object is copied (`msg.topic` by default).
      Leave empty to copy nothing.

    ### Details
    - Each message gets `msg.parts` = `{id, index, count, type, …}`, with `index` from 0. `type` is
      `string`, `array`, `object` or `buffer`. `ch` (the separator of a text), `len` (the chunk length) and
      `key` (of an object) are added where they apply.
    - A message that already has `msg.parts` (it came from another split) keeps it inside the new
      `msg.parts`, so that a second Join restores it.
    - Example: the text `a\nb\nc` gives three messages, with the payloads `a`, `b` and `c`.
    """

    type = "split"
    label = "Split"
    category = "sequence"
    icon = "split"
    description = "Splits text, lists, objects or bytes into messages."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        text_by: Literal["separator", "length"] = Field(default="separator", title="Split text by")
        separator: str = Field(default="\\n", title="Text separator", json_schema_extra=show_if(text_by="separator"))
        text_length: int = Field(default=1, ge=1, title="Text length", json_schema_extra=show_if(text_by="length"))
        array_length: int = Field(default=1, ge=1, title="Array chunk length")
        bytes_length: int = Field(default=1, ge=1, title="Bytes chunk length")
        key_to: str = Field(default="msg.topic", title="Copy key to")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        value = get_prop(msg, cfg.property)
        if not isinstance(value, (str, bytes, list, dict)):
            await send(msg)
            return
        pieces = self._pieces(value)
        if not pieces:
            return
        seq_id = new_msgid()
        has_outer = "parts" in msg
        base = copy.deepcopy({k: v for k, v in msg.items() if k != "parts"})
        del_prop(base, cfg.property)  # the value is replaced piece by piece; keep the rest only once
        built: list[Msg] = []
        for i, (piece, kind, extra) in enumerate(pieces):
            part = copy.deepcopy(base)
            if "key" in extra and cfg.key_to:
                set_prop(part, cfg.key_to, extra["key"])
            set_prop(part, cfg.property, piece)
            if has_outer:
                extra = {**extra, "parts": copy.deepcopy(msg["parts"])}
            part["parts"] = new_parts(seq_id, i, len(pieces), kind, **extra)
            built.append(part)
        for part in built:
            await send(part)

    def _pieces(self, value: Any) -> list[tuple[Any, str, dict[str, Any]]]:
        """(piece, parts type, extra parts fields) for each part of `value`."""
        cfg = self.config
        if isinstance(value, str):
            if cfg.text_by == "separator":
                sep = unescape(cfg.separator)
                if not sep:
                    raise ValueError("Split: the text separator is empty")
                return [(piece, "string", {"ch": sep}) for piece in value.split(sep)]
            n = cfg.text_length
            chunks = [value[i : i + n] for i in range(0, len(value), n)] or [""]
            return [(chunk, "string", {"ch": "", "len": n}) for chunk in chunks]
        if isinstance(value, bytes):
            n = cfg.bytes_length
            slices = [value[i : i + n] for i in range(0, len(value), n)] or [b""]
            return [(chunk, "buffer", {"len": n}) for chunk in slices]
        if isinstance(value, list):
            n = cfg.array_length
            if n == 1:
                return [(copy.deepcopy(item), "array", {"len": 1}) for item in value]
            return [(copy.deepcopy(value[i : i + n]), "array", {"len": n}) for i in range(0, len(value), n)]
        return [(copy.deepcopy(item), "object", {"key": key}) for key, item in value.items()]


@dataclass(frozen=True)
class _Part:
    """The `msg.parts` of one message that Join receives, checked."""

    seq_id: str
    index: int
    count: int
    kind: str
    ch: str | None
    length: int | None
    key: Any
    has_outer: bool
    outer: Any

    @property
    def sig(self) -> tuple[Any, ...]:
        """What every part of one sequence must agree on."""
        return (self.kind, self.count, self.ch, self.length)


@dataclass
class _Group:
    """Automatic mode: the parts of one sequence received so far, by index: (key, value)."""

    first: _Part
    pieces: dict[int, tuple[Any, Any]] = field(default_factory=dict)


def _read_parts(msg: Msg, who: str = "Join") -> _Part:
    """msg.parts, checked; errors name `who` (the node reading them: Join, Sort…)."""
    parts = msg.get("parts")
    if not isinstance(parts, dict):
        raise ValueError(f"{who}: the message has no msg.parts; it must come from a Split node (or a node that makes sequences)")
    seq_id, index, count, kind = parts.get("id"), parts.get("index"), parts.get("count"), parts.get("type")
    if not isinstance(seq_id, str):
        raise ValueError(f"{who}: msg.parts.id must be text")
    if not _is_int(count) or count < 1:
        raise ValueError(f"{who}: msg.parts.count must be a whole number, 1 or more")
    if not _is_int(index) or not 0 <= index < count:
        raise ValueError(f"{who}: msg.parts.index must be a whole number from 0 to {count - 1}")
    if kind not in KINDS:
        raise ValueError(f"{who}: msg.parts.type must be one of {', '.join(KINDS)}")
    ch = length = key = None
    if kind == "string":
        ch = parts.get("ch")
        if not isinstance(ch, str):
            raise ValueError(f"{who}: msg.parts.ch must be text for a string sequence")
    if kind == "array":
        length = parts.get("len", 1)
        if not _is_int(length) or length < 1:
            raise ValueError(f"{who}: msg.parts.len must be a whole number, 1 or more")
    if kind == "object":
        if "key" not in parts:
            raise ValueError(f"{who}: msg.parts.key is missing for an object sequence")
        key = parts["key"]
        try:
            hash(key)
        except TypeError:
            raise ValueError(f"{who}: msg.parts.key must be a hashable value") from None
    return _Part(
        seq_id=seq_id,
        index=index,
        count=count,
        kind=kind,
        ch=ch,
        length=length,
        key=key,
        has_outer="parts" in parts,
        outer=parts.get("parts"),
    )


def _check_piece(part: _Part, value: Any) -> None:
    if part.kind == "string" and not isinstance(value, str):
        raise ValueError("Join: a string part must carry text in msg.payload")
    if part.kind == "array" and part.length is not None and part.length > 1 and not isinstance(value, list):
        raise ValueError("Join: an array part of more than one element must carry a list in msg.payload")
    if part.kind == "buffer" and not isinstance(value, (bytes, bytearray)):
        raise ValueError("Join: a buffer part must carry bytes in msg.payload")


def _rebuild(group: _Group) -> Any:
    first = group.first
    ordered = [group.pieces[i] for i in range(first.count)]
    if first.kind == "string":
        return (first.ch or "").join(value for _, value in ordered)
    if first.kind == "array":
        if first.length is not None and first.length > 1:
            return [item for _, chunk in ordered for item in chunk]
        return [value for _, value in ordered]
    if first.kind == "object":
        return {key: value for key, value in ordered}
    return b"".join(value for _, value in ordered)


class Join(Node):
    r"""Joins the parts sent by a Split node back together, or collects messages into one.

    Two modes. **Automatic** rebuilds what a Split node cut, from `msg.parts`. **Manual** collects the
    messages that arrive, for example to gather several readings into one array.

    ### Inputs
    - Automatic: the parts of a sequence, as sent by a Split node (the piece is in `msg.payload`).
    - Manual: any message. Its **Combine each** value is collected.

    ### Outputs
    - **Output** — the joined message, once the sequence or the group is complete.

    ### Configuration
    - **Mode** — `automatic` (default): rebuild the sequence from `msg.parts`. `manual`: collect the
      messages, as described below.
    - **Combine each** — manual: the property collected from each message. Empty (or `msg.`) collects the
      whole message, without `parts`, `complete` and `reset`.
    - **To create** — manual: `an array` (default); `a text`, the values joined with **Joiner**; `an object`,
      each value keyed by `msg.topic`; `a merged object`, the values (objects) merged into one.
    - **Joiner** — manual, `a text`: what is put between the values. Default `\n`. The escapes `\n`, `\r`,
      `\t` and `\\` are interpreted.
    - **Send after N messages** — manual: send when N messages are collected. 0 (default): never by count.
    - **Send after a timeout (s)** — manual: send this many seconds after the first collected message.
      0 (default): never by time.

    ### Details
    - Automatic: the parts are kept by their `index`; a part that arrives twice replaces the earlier one.
      When all the parts are in, the piece is rebuilt according to `type`: text is joined with the
      separator, arrays are concatenated (chunks are flattened), objects are rebuilt from their keys and
      bytes are joined. The result goes to `msg.payload` of the last message received. `msg.parts` becomes
      the outer parts when the sequence was itself split, and is removed otherwise.
    - Automatic mode works on `msg.payload`: the round trip needs the split **Property** to be `msg.payload`.
    - Manual: `complete` on a message sends the group, that message included when it has **Combine each**.
      `reset` drops the collected messages without sending. The status shows blue `waiting N` while messages
      wait.
    - At most 1000 messages (or parts) wait in total. A message beyond that is refused with an error, and a
      Catch node gets it. A part that never arrives leaves its sequence waiting until the flow is redeployed.
    - Waiting messages are lost when the node is removed or the flow is redeployed.
    - Example: a Split of the array `[1, 2, 3]` followed by an automatic Join gives `[1, 2, 3]` again.
    """

    type = "join"
    label = "Join"
    category = "sequence"
    icon = "merge"
    description = "Joins the parts of a split back together, or collects messages into one."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        mode: Literal["automatic", "manual"] = Field(default="automatic", title="Mode")
        property: str = Field(default="msg.payload", title="Combine each", json_schema_extra=show_if(mode="manual"))
        build: Literal["an array", "a text", "an object", "a merged object"] = Field(
            default="an array", title="To create", json_schema_extra=show_if(mode="manual")
        )
        joiner: str = Field(
            default="\\n", title="Joiner", json_schema_extra=show_if(mode="manual", build="a text")
        )
        count: int = Field(default=0, ge=0, title="Send after N messages", json_schema_extra=show_if(mode="manual"))
        timeout: float = Field(default=0, ge=0, title="Send after a timeout (s)", json_schema_extra=show_if(mode="manual"))

    async def on_start(self) -> None:
        self._groups: dict[str, _Group] = {}  # automatic: sequence id -> the parts received so far
        self._held = 0  # automatic: parts waiting, all groups together
        self._items: list[tuple[Any, Any]] = []  # manual: (key, value) collected so far
        self._last: Msg | None = None  # manual: the message that carries the result
        self._timer: asyncio.Task[Any] | None = None  # manual: the timeout, when one is set

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self.config.mode == "automatic":
            await self._join_part(msg, send)
        else:
            await self._collect(msg, send)

    # ---- automatic

    async def _join_part(self, msg: Msg, send: SendFn) -> None:
        part = _read_parts(msg)
        value = msg.get("payload")
        _check_piece(part, value)
        group = self._groups.get(part.seq_id)
        if group is not None and group.first.sig != part.sig:
            raise ValueError("Join: the parts of one sequence disagree on type, count, ch or len")
        fresh = group is None or part.index not in group.pieces
        if fresh and self._held >= MAX_WAITING:
            raise OverflowError(f"Join: {MAX_WAITING} parts are already waiting: message dropped")
        if group is None:
            group = self._groups[part.seq_id] = _Group(first=part)
        group.pieces[part.index] = (part.key, value)
        if fresh:
            self._held += 1
        if len(group.pieces) < part.count:
            return
        del self._groups[part.seq_id]
        self._held -= len(group.pieces)
        msg["payload"] = _rebuild(group)
        if part.has_outer:
            msg["parts"] = part.outer
        else:
            msg.pop("parts", None)
        await send(msg)

    # ---- manual

    async def _collect(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        if msg.get("reset"):
            self._release()
            return
        complete = bool(msg.get("complete"))
        if _whole_message(cfg.property):
            add = True
            value: Any = {k: copy.deepcopy(v) for k, v in msg.items() if k not in _NOT_COLLECTED}
        else:
            add = not complete or has_prop(msg, cfg.property)
            value = copy.deepcopy(get_prop(msg, cfg.property)) if add else None
        if add:
            entry = self._entry(msg, value)
            if len(self._items) >= MAX_WAITING:
                raise OverflowError(f"Join: {MAX_WAITING} messages are already waiting: message dropped")
            if not self._items and cfg.timeout > 0:
                self._timer = self.create_task(self._timeout())
            self._items.append(entry)
        self._last = msg
        if complete or (cfg.count > 0 and len(self._items) >= cfg.count):
            await self._flush(send)
        else:
            self.status("blue", f"waiting {len(self._items)}")

    def _entry(self, msg: Msg, value: Any) -> tuple[Any, Any]:
        """Check a value against **To create** before it is collected: (key, value)."""
        build = self.config.build
        if build == "a text" and not isinstance(value, str):
            raise ValueError(f"Join: 'a text' needs text values, got {type(value).__name__}")
        if build == "a merged object" and not isinstance(value, dict):
            raise ValueError(f"Join: 'a merged object' needs object values, got {type(value).__name__}")
        if build == "an object":
            topic = msg.get("topic")
            if not isinstance(topic, str):
                raise ValueError("Join: 'an object' needs msg.topic (text) as the key of each value")
            return topic, value
        return None, value

    def _build(self, items: list[tuple[Any, Any]]) -> Any:
        cfg = self.config
        values = [value for _, value in items]
        if cfg.build == "an array":
            return values
        if cfg.build == "a text":
            return unescape(cfg.joiner).join(values)
        if cfg.build == "an object":
            return {key: value for key, value in items}
        merged: dict[Any, Any] = {}
        for value in values:
            merged.update(value)
        return merged

    async def _timeout(self) -> None:
        await asyncio.sleep(self.config.timeout)
        await self._flush(self.send)

    async def _flush(self, send: SendFn) -> None:
        items, last = self._release()
        if last is None:
            return
        last.pop("parts", None)
        last.pop("complete", None)
        result = self._build(items)
        if _whole_message(self.config.property):
            last["payload"] = result
        else:
            set_prop(last, self.config.property, result)
        await send(last)

    def _release(self) -> tuple[list[tuple[Any, Any]], Msg | None]:
        """Forget the collected messages and cancel the timeout (unless it is the running task)."""
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        items, last = self._items, self._last
        self._items, self._last = [], None
        self.clear_status()
        return items, last


NODES = [Split, Join]
