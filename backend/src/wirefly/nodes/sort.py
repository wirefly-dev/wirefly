"""Sort node: orders a list in the message, or a sequence of messages (Node-RED's msg.parts)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field

from ..node import Msg, Node, SendFn, show_if
from ._props import get_prop, has_prop, set_prop
from .sequence import MAX_WAITING, _read_parts

LIST = "a list in the message"
SEQUENCE = "a sequence of messages"
_MISSING: Any = object()  # the key is absent from the item: sorted last


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not (isinstance(value, float) and math.isnan(value))


def _numeric_text(text: str) -> float | None:
    """The value of a text that is a finite number ("10", " 2.5 "), else None."""
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _sort_key(value: Any, as_numbers: bool) -> tuple[Any, ...]:
    """Order of a present value: numbers by value, then text, then other values by repr.

    With `as_numbers`, text that is a number counts with the numbers. Never raises on mixed types.
    """
    if _is_number(value):
        return (0, value)
    if isinstance(value, str):
        number = _numeric_text(value) if as_numbers else None
        if number is not None:
            return (0, number)
        return (1, value)
    return (2, repr(value))


def _key_path(key: str) -> str:
    """The property path of a key; "" (or just "msg.") means the item itself."""
    return "" if key.removeprefix("msg.") == "" else key


def _key_of(item: Any, path: str) -> Any:
    """The value an item is sorted by: the item itself, or the value at `path` (_MISSING when absent)."""
    if path == "":
        return item
    return get_prop(item, path) if has_prop(item, path) else _MISSING


def _ordered(items: list[Any], keys: list[Any], cfg: Sort.Config) -> list[Any]:
    """`items` sorted by their keys; the items with a missing key go last, in their order. Stable."""
    present = [(key, item) for key, item in zip(keys, items) if key is not _MISSING]
    missing = [item for key, item in zip(keys, items) if key is _MISSING]
    present.sort(key=lambda pair: _sort_key(pair[0], cfg.as_numbers), reverse=cfg.order == "descending")
    return [item for _, item in present] + missing


@dataclass
class _Sequence:
    """Sequence mode: the messages of one sequence received so far, by index (the latest kept)."""

    count: int
    pieces: dict[int, Msg] = field(default_factory=dict)


class Sort(Node):
    r"""Sorts a list held in the message, or a sequence of messages, by value or by a key.

    Two targets. **a list in the message** sorts the list at **Property**. **a sequence of messages**
    waits for all the messages of a sequence made by a Split or Batch node, then sends them sorted.

    ### Inputs
    - `payload` — the list to sort (at **Property**), or a message of a sequence (with `msg.parts`).
      A message without `msg.parts` is refused in sequence mode.

    ### Outputs
    - **Output** — the list sorted in place of **Property**, or each message of the sequence, sorted, with
      `msg.parts` renumbered from 0.

    ### Configuration
    - **Sort** — what to sort: `a list in the message` (default), or `a sequence of messages`.
    - **Property** — list mode: the property holding the list. Default `msg.payload`.
    - **Key** — the property path of each element (list mode) or of each message (sequence mode). Empty
      (default): the element itself in list mode, `msg.payload` in sequence mode.
    - **Order** — `ascending` (default) or `descending`.
    - **As numbers** — compare text that is a number as a number: `10` comes after `9`. Off by default.

    ### Details
    - Order: numbers first (by value), then text (by text), then other values (by their repr). With
      **As numbers**, text that is a number sorts with the numbers. Mixed types never raise an error.
    - An item whose key is missing sorts last, whatever the order. Equal keys keep their order (stable).
    - Sequence mode: messages are grouped by `msg.parts.id`. A message whose index is already waiting replaces
      the earlier one, and counts once. When all the indexes of the sequence are in, the messages are sent
      sorted, with the same `msg.parts.id` and `count`, and `index` from 0. The status shows blue `waiting N`
      while messages wait.
    - Sequence mode: at most 1000 messages wait in total. A message beyond that is refused with an error,
      and a Catch node gets it. `msg.reset` drops the waiting messages without sending them.
    - Waiting messages are lost when the node is removed or the flow is redeployed.
    - Example: a Split of the array `[3, 1, 2]` followed by a Sort in sequence mode, then an automatic Join,
      gives `[1, 2, 3]`.
    """

    type = "sort"
    label = "Sort"
    category = "sequence"
    icon = "arrow-down-wide-narrow"
    description = "Sorts a list in a message, or a sequence of messages."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        target: Literal["a list in the message", "a sequence of messages"] = Field(default=LIST, title="Sort")
        property: str = Field(
            default="msg.payload", title="Property", json_schema_extra=show_if(target=LIST)
        )
        key: str = Field(default="", title="Key")
        order: Literal["ascending", "descending"] = Field(default="ascending", title="Order")
        as_numbers: bool = Field(default=False, title="As numbers")

    async def on_start(self) -> None:
        self._sequences: dict[str, _Sequence] = {}  # sequence mode: sequence id -> messages received so far
        self._held = 0  # sequence mode: messages waiting, all sequences together

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self.config.target == LIST:
            await self._sort_list(msg, send)
        else:
            await self._sort_sequence(msg, send)

    async def _sort_list(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        value = get_prop(msg, cfg.property) if has_prop(msg, cfg.property) else None
        if not isinstance(value, list):
            raise ValueError(f"Sort: {cfg.property} must hold a list")
        path = _key_path(cfg.key)
        keys = [_key_of(item, path) for item in value]
        set_prop(msg, cfg.property, _ordered(value, keys, cfg))
        await send(msg)

    async def _sort_sequence(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset"):
            self._sequences.clear()
            self._held = 0
            self._show_status()
            return
        part = _read_parts(msg, "Sort")
        seq = self._sequences.get(part.seq_id)
        if seq is not None and seq.count != part.count:
            raise ValueError("Sort: the messages of one sequence disagree on count")
        fresh = seq is None or part.index not in seq.pieces
        if fresh and self._held >= MAX_WAITING:
            raise OverflowError(f"Sort: {MAX_WAITING} messages are already waiting: message dropped")
        if seq is None:
            seq = self._sequences[part.seq_id] = _Sequence(count=part.count)
        seq.pieces[part.index] = msg
        if fresh:
            self._held += 1
        if len(seq.pieces) < seq.count:
            self._show_status()
            return
        del self._sequences[part.seq_id]
        self._held -= len(seq.pieces)
        self._show_status()
        messages = [seq.pieces[i] for i in range(seq.count)]
        path = _key_path(self.config.key) or "msg.payload"
        keys = [_key_of(m, path) for m in messages]
        for index, m in enumerate(_ordered(messages, keys, self.config)):
            m["parts"] = {**m["parts"], "index": index}
            await send(m)

    def _show_status(self) -> None:
        if self._held:
            self.status("blue", f"waiting {self._held}")
        else:
            self.clear_status()


NODES = [Sort]
