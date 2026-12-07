"""Batch: groups messages into sequences, by count or by time (Node-RED's batch node)."""

from __future__ import annotations

import asyncio
import copy
from typing import Literal, Self

from pydantic import Field, model_validator

from ..node import Msg, Node, SendFn, new_msgid, show_if
from ._seq import new_parts
from .sequence import MAX_WAITING


class Batch(Node):
    """Groups messages into sequences, every N messages or every T seconds.

    Each group is sent as its own messages, one per message received, numbered as the parts of a
    sequence. A Join node in automatic mode puts each group back together as a list of the payloads.

    ### Inputs
    - Any message. Its content is kept; its own `msg.parts` is replaced by the group's.
    - `reset` — drops the messages waiting in the group, sends nothing.

    ### Outputs
    - **Output** — one message per message of each group, with `msg.parts` (`id`, `index`, `count`, `type` `array`).

    ### Configuration
    - **Mode** — `count` (default): send a group every N messages. `interval`: send the messages received
      in each period of T seconds, starting with the first message of the group.
    - **Messages per group** — `count` mode: the number N of messages in each group. Default 10.
    - **Overlap** — `count` mode: how many of the last messages of a group start the next one. Default 0.
      Must be smaller than **Messages per group**.
    - **Interval (s)** — `interval` mode: the length of each period, in seconds. Default 10.

    ### Details
    - Count mode: when N messages are waiting, they are sent as a group. With an **Overlap** of M, the
      last M messages of the group stay for the next one.
    - Interval mode: the timer starts with the first message of a group. At the end of the period the
      messages received are sent as a group. When no message came, nothing is sent.
    - The status shows blue `waiting N` while messages wait.
    - At most 1000 messages wait in total. A message beyond that is refused with an error, and a Catch
      node gets it.
    - Waiting messages are lost when the node is removed or the flow is redeployed.
    - Example: a Batch of 3 messages followed by an automatic Join gives the payloads as one list of 3.
    """

    type = "batch"
    label = "Batch"
    category = "sequence"
    icon = "layers"
    description = "Groups messages into sequences, every N messages or every T seconds."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        mode: Literal["count", "interval"] = Field(default="count", title="Mode")
        # at most MAX_WAITING: a bigger group could never be sent (the waiting messages are bounded)
        count: int = Field(default=10, ge=1, le=MAX_WAITING, title="Messages per group", json_schema_extra=show_if(mode="count"))
        overlap: int = Field(default=0, ge=0, title="Overlap", json_schema_extra=show_if(mode="count"))
        interval: float = Field(default=10.0, gt=0, title="Interval (s)", json_schema_extra=show_if(mode="interval"))

        @model_validator(mode="after")
        def _overlap_smaller(self) -> Self:
            if self.mode == "count" and self.overlap >= self.count:  # hidden in interval mode: not checked there
                raise ValueError("Overlap must be smaller than Messages per group")
            return self

    async def on_start(self) -> None:
        self._held: list[Msg] = []  # the messages waiting, in order
        self._timer: asyncio.Task[None] | None = None  # interval mode: the period in progress

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset"):
            self._release()
            return
        if len(self._held) >= MAX_WAITING:
            raise OverflowError(f"Batch: {MAX_WAITING} messages are already waiting: message dropped")
        cfg = self.config
        if cfg.mode == "interval":
            if not self._held:
                self._timer = self.create_task(self._timeout())
            self._held.append(copy.deepcopy(msg))
            self.status("blue", f"waiting {len(self._held)}")
            return
        self._held.append(copy.deepcopy(msg))
        if len(self._held) < cfg.count:
            self.status("blue", f"waiting {len(self._held)}")
            return
        group = self._held
        self._held = group[len(group) - cfg.overlap :]  # the last messages start the next group
        await self._send_group(group, send)
        if self._held:
            self.status("blue", f"waiting {len(self._held)}")
        else:
            self.clear_status()

    async def _timeout(self) -> None:
        await asyncio.sleep(self.config.interval)
        await self._flush(self.send)

    async def _flush(self, send: SendFn) -> None:
        group = self._release()
        if group:
            await self._send_group(group, send)

    async def _send_group(self, group: list[Msg], send: SendFn) -> None:
        seq_id = new_msgid()
        for i, member in enumerate(group):
            part = copy.deepcopy(member)
            part["parts"] = new_parts(seq_id, i, len(group), "array")
            await send(part)

    def _release(self) -> list[Msg]:
        """Forget the waiting messages and cancel the period (unless it is the running task)."""
        timer, self._timer = self._timer, None
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()
        group, self._held = self._held, []
        self.clear_status()
        return group


NODES = [Batch]
