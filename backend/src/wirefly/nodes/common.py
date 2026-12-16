"""Common nodes: inject, debug, comment, catch, status, complete."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator

from .. import cron as cronlib
from ..node import Msg, Node, SendFn, node_list_field, show_if, text_field


def parse_value(raw: str) -> Any:
    """'timestamp' → ms timestamp, valid JSON → parsed value, otherwise the string."""
    if raw == "timestamp":
        return int(time.time() * 1000)
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return raw


class Inject(Node):
    """Injects a message manually or on a schedule.

    Starts a flow: press the node's button in the editor to send a message at once, let it fire once
    when the flow is deployed, or make it repeat at an interval.

    ### Outputs
    - **Output** — the injected message: `payload` and `topic` as configured, plus a new `_msgid`.

    ### Configuration
    - **Payload** — the value sent. `timestamp` (default) is the current time in milliseconds since
      1970. Valid JSON is parsed (`42`, `true`, `null`, `{"a": 1}`); any other text is sent as text.
    - **Topic** — sent as `msg.topic`. Empty by default.
    - **Repeat** — `none` (default: only the button, or **Inject once at start**), `interval` (every
      **Interval (s)** seconds) or `cron` (at the times of **Cron**).
    - **Interval (s)** — seconds between two injections when **Repeat** is `interval`. Minimum 0.1,
      default 60. The first injection comes one interval after the deploy, not at once.
    - **Cron** — when **Repeat** is `cron`: five fields, *minute hour day-of-month month day-of-week*,
      in the server's local time. Default `0 8 * * *` (every day at 8:00). Each field takes `*`, a
      value, a range `1-5`, a list `1,15`, a step `*/15`; months and days also take names
      (`jan`, `mon-fri`). `@hourly`, `@daily`, `@weekly`, `@monthly` and `@yearly` are shorthands.
    - **Inject once at start** — send one message about 0.1 s after the flow is deployed. Off by default.
    - **Test input** — also send a message when tests are run (the Tests tab of the editor, or
      `wirefly test`): the start of a test checked by Assert nodes. Off by default.

    ### Details
    - With `interval`, the status under the node reads `every 60s` (grey).
    - With `cron`, the status shows the next time it fires (`next 08:00`, `next Mon 08:00`). A cron that
      cannot be read, or a date that never comes (`0 0 30 2 *`), is refused at deploy.
    - Examples: `*/5 * * * *` every 5 minutes; `30 7 * * mon-fri` at 7:30 on weekdays; `0 0 1 * *` at
      midnight on the first of each month. When both day fields are set, either one matches (as in crontab).
    - A time skipped by a daylight saving change fires at the next match; a repeated hour fires once.
    - Timers stop when the node is removed or the flow is redeployed.
    """

    type = "inject"
    label = "Inject"
    category = "common"
    icon = "zap"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        payload: str = Field(default="timestamp", title="Payload", json_schema_extra={"format": "value"})
        topic: str = Field(default="", title="Topic")
        repeat: Literal["none", "interval", "cron"] = Field(default="none", title="Repeat")
        interval: float = Field(default=60, title="Interval (s)", ge=0.1, json_schema_extra=show_if(repeat="interval"))
        cron: str = Field(
            default="0 8 * * *",
            title="Cron",
            max_length=cronlib.MAX_LEN,
            json_schema_extra={"hint": "minute hour day month weekday, e.g. 30 7 * * mon-fri", **show_if(repeat="cron")},
        )
        once: bool = Field(default=False, title="Inject once at start")
        test: bool = Field(default=False, title="Test input")

        @field_validator("cron")
        @classmethod
        def _cron(cls, v: str, info: ValidationInfo) -> str:
            # only read when it is used: a leftover text from an earlier setting does not block a deploy
            if info.data.get("repeat") == "cron":
                cronlib.parse(v)
            return v

    async def on_start(self) -> None:
        cfg = self.config
        if cfg.once:
            self.create_task(self._later(0.1))
        if cfg.repeat == "interval":
            self.create_task(self._every(cfg.interval))
            self.status("grey", f"every {cfg.interval:g}s")
        elif cfg.repeat == "cron":
            cron = cronlib.parse(cfg.cron)
            now = local_now()
            if (nxt := cron.next_after(now)) is not None:
                self.status("grey", f"next {when(nxt, now)}")  # at once, not when the task first runs
            self.create_task(self._on_schedule(cron))

    async def _later(self, delay: float) -> None:
        await asyncio.sleep(delay)
        await self.trigger()

    async def _every(self, seconds: float) -> None:
        while True:
            await asyncio.sleep(seconds)
            await self.trigger()

    async def _on_schedule(self, cron: cronlib.Cron) -> None:
        last: datetime | None = None
        while True:
            now = local_now()
            # after a fire, never before it again: the hour repeated when clocks go back fires once
            nxt = cron.next_after(max(now, last) if last else now)
            if nxt is None:  # parse() refused these: kept for safety
                self.status("red", "never happens")
                return
            self.status("grey", f"next {when(nxt, now)}")
            # short sleeps against the wall clock: a suspended machine or a changed clock catches up
            while (left := nxt.timestamp() - local_now().timestamp()) > 0:
                await asyncio.sleep(min(left, CRON_TICK))
            last = nxt
            await self.trigger()

    async def trigger(self) -> None:
        await self.send(self.new_message(parse_value(self.config.payload), self.config.topic))


CRON_TICK = 30.0


def local_now() -> datetime:
    """The server's local time, naive (cron fields are local). Tests replace it."""
    return datetime.now()


def when(at: datetime, now: datetime) -> str:
    """`08:00` today, `Mon 08:00` within a week, `15 Mar 08:00` later, with the year when it is not this one."""
    hm = at.strftime("%H:%M")
    days = (at.date() - now.date()).days
    if days == 0:
        return hm
    if days < 7:
        return f"{cronlib.DAYS[(at.weekday() + 1) % 7].capitalize()} {hm}"
    year = f" {at.year}" if at.year != now.year else ""
    return f"{at.day} {cronlib.MONTHS[at.month - 1].capitalize()}{year} {hm}"


class Debug(Node):
    """Displays messages in the debug console.

    Every message that reaches the node is listed in the editor's debug panel, with the node name,
    the time, the topic and the whole message, so you can see what travels along a wire.

    ### Inputs
    - Any message. Nothing is changed and nothing is sent on.

    ### Configuration
    - **Output** — what goes to the server console when **Also log to server console** is on:
      `msg.payload` (default) for the payload only, or `msg` for the whole message. The debug panel
      always shows the whole message.
    - **Active** — when off, the node ignores its messages. On by default.
    - **Also log to server console** — also write the output to the server log (info level). Off by default.

    ### Details
    - Debug has no output: it never sends a message on.
    - Turn **Active** off to silence a debug node without removing it.
    """

    type = "debug"
    label = "Debug"
    category = "common"
    icon = "bug"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        output: str = Field(default="msg.payload", title="Output")
        active: bool = Field(default=True, title="Active")
        console: bool = Field(default=False, title="Also log to server console")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if not self.config.active:
            return
        self._rt.debug(self, msg)
        if self.config.console:
            self.log.info("%s", msg.get("payload") if self.config.output == "msg.payload" else msg)


class Comment(Node):
    """A note on the canvas. Does nothing.

    Use comments to document a flow: the text is shown on the canvas, and the runtime ignores the node.
    A comment has no input and no output, so it cannot be wired.

    ### Configuration
    - **Text** — the note. Several lines are allowed.
    """

    type = "comment"
    label = "Comment"
    category = "common"
    icon = "message-square-text"
    inputs = 0
    outputs = 0

    class Config(Node.Config):
        text: str = text_field(title="Text")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        """A comment never forwards anything."""


class Catch(Node):
    """Catches errors thrown by nodes in the same flow.

    When a node fails (an exception in its code, a value it cannot use, a failed request...), the error is
    logged and, for each Catch node that watches the failing node, a message is sent on its output.
    Use it to notify, log or retry instead of letting errors pass unnoticed.

    ### Outputs
    - **Output** — a copy of the message that failed, with an `error` property: `error.message` (for example
      `"ValueError: payload is not a number: 'abc'"`) and `error.source` (`id`, `type` and `name` of the failing node).
      If the error did not come from a message (e.g. a node that failed to start), the message has only
      `_msgid` and `error`.

    ### Configuration
    - **Scope** — `all nodes` (default) catches errors from every node of the flow; `selected nodes` only
      from the nodes listed in **Catch errors from**.
    - **Catch errors from** — the nodes to watch. Only used when **Scope** is `selected nodes`; pick them in the editor.

    ### Details
    - A Catch node never catches its own errors, and it only watches nodes of its own flow tab.
    - The failing message is dropped, and the node keeps processing the next messages.
    - Without a watching Catch node, the error is only shown in the debug panel.
    - Example of an output message:

    ```json
    {
      "_msgid": "9c1d2e3f",
      "payload": "abc",
      "topic": "sensor/1",
      "error": {
        "message": "ValueError: payload is not a number: 'abc'",
        "source": {"id": "a1b2c3d4", "type": "range", "name": "Range"}
      }
    }
    ```
    """

    type = "catch"
    label = "Catch"
    category = "common"
    icon = "shield-alert"
    inputs = 1  # fed by the runtime, not by wires
    outputs = 1

    class Config(Node.Config):
        scope: Literal["all nodes", "selected nodes"] = Field(default="all nodes", title="Scope")
        nodes: list[str] = node_list_field("Catch errors from", scope="selected nodes")

    def watches(self, node_id: str) -> bool:
        return self.config.scope == "all nodes" or node_id in self.config.nodes

    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {**super().describe(), "inputs": 0}


class Status(Node):
    """Reports status changes of the other nodes of the flow.

    Every status shown under another node of the flow (for example `connected` or `disconnected`) is also
    sent on the output of this node, so you can react to it, log it or send an alert.

    ### Outputs
    - **Output** — one message per status change: `payload` is the status text, and `status` holds `color`
      (`green`, `blue`, `yellow`, `red` or `grey`), `text`, and `source` (`id`, `type` and `name` of the node).

    ### Configuration
    - **Scope** — `all nodes` (default) reports every node of the flow; `selected nodes` only the nodes listed in **Report status of**.
    - **Report status of** — the nodes to watch. Only used when **Scope** is `selected nodes`.

    ### Details
    - A status that is cleared (the node shows no status any more) is not reported.
    - A status identical to the previous one is not sent again.
    - A Status node does not report its own status.
    - When the flow is deployed, a new Status node receives the current status of the nodes it watches.
    - Example of an output message:

    ```json
    {
      "_msgid": "7e8f9a0b",
      "payload": "connected",
      "status": {
        "color": "green",
        "text": "connected",
        "source": {"id": "c3d4e5f6", "type": "mqtt-in", "name": "MQTT in"}
      }
    }
    ```
    """

    type = "status"
    label = "Status"
    category = "common"
    icon = "activity"
    inputs = 1  # fed by the runtime, not by wires
    outputs = 1

    class Config(Node.Config):
        scope: Literal["all nodes", "selected nodes"] = Field(default="all nodes", title="Scope")
        nodes: list[str] = node_list_field("Report status of", scope="selected nodes")

    def watches(self, node_id: str) -> bool:
        return self.config.scope == "all nodes" or node_id in self.config.nodes

    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {**super().describe(), "inputs": 0}


class Complete(Node):
    """Sends a message when one of the watched nodes has finished with it.

    Use it to go on once a node is done: start the next step after a file is written, count the requests
    sent, or log that a message has been handled. Node-RED's Complete node does the same.

    ### Outputs
    - **Output** — a copy of the message the watched node has finished with, as it was at that moment.

    ### Configuration
    - **Complete from** — the nodes of this flow to watch. A node that is not listed is ignored.

    ### Details
    - A node has finished with a message when it has handled it without error: most nodes as soon as
      they have sent it on (or decided not to). A node that keeps messages for later finishes when it
      lets them go: **Delay** when it sends the message on, **Link call** when the answer comes back.
    - A message that ends in an error does not reach this node: a **Catch** node gets the error instead.
    - Only nodes of the same flow (or of the same subflow instance) can be watched; a Complete node never
      watches itself.
    - Example: watch a **File out** node, and wire this node to a **Debug** to see each file written.
    """

    type = "complete"
    label = "Complete"
    category = "common"
    icon = "circle-check"
    inputs = 1  # fed by the runtime, not by wires
    outputs = 1

    class Config(Node.Config):
        nodes: list[str] = node_list_field("Complete from")

    def watches(self, node_id: str) -> bool:
        return node_id in self.config.nodes

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        await send(msg)

    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {**super().describe(), "inputs": 0}


NODES = [Inject, Debug, Comment, Catch, Status, Complete]
