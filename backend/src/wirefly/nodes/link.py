"""Link nodes: Link in, Link out and Link call, which reach each other by channel name."""

from __future__ import annotations

import asyncio
import copy
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from ..node import Msg, Node, SendFn, new_msgid, show_if

if TYPE_CHECKING:
    from ..runtime import Runtime


class LinkIn(Node):
    """Receives the messages that Link out and Link call nodes send to its channel, from any tab.

    A link is a wire without a wire: the channel name joins a Link out (or Link call) to this node,
    even when they are on different tabs.

    ### Outputs
    - **Output** — the messages sent to this channel, as they were sent.

    ### Configuration
    - **Channel** — the name that joins this node to the Link out and Link call nodes with the same name.

    ### Details
    - A Link out reaches the Link in nodes of every tab of the project. A node inside a subflow instance
      only reaches the Link in nodes of the same instance, and a Link in inside an instance is only reached
      from inside it.
    - Spaces around the channel name are ignored, and names are case-sensitive: `alerts` and ` alerts ` are
      the same channel, `Alerts` is not.
    - Node-RED has the same kind of node, called link in.
    """

    type = "link-in"
    label = "Link in"
    category = "common"
    icon = "log-in"
    inputs = 1  # fed by the link nodes, not by wires
    outputs = 1

    class Config(Node.Config):
        channel: str = Field(default="", title="Channel", json_schema_extra={"format": "link-channel"})

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        await send(msg)

    @classmethod
    def describe(cls) -> dict[str, Any]:
        return {**super().describe(), "inputs": 0}


class LinkOut(Node):
    """Sends each message to its channel's Link in nodes, or returns it to a Link call.

    ### Inputs
    - `payload` — any message. It is sent on unchanged; when several Link in nodes have the channel, each
      one gets its own copy.

    ### Configuration
    - **Mode** — `send` (default) sends the message to the Link in nodes of the channel; `return` sends it
      back to the Link call it came from.
    - **Channel** — the channel of the Link in nodes to reach. Not used in `return` mode.

    ### Details
    - When no Link in node has the channel, the node shows `no link in "<channel>"` in red and the message is
      dropped without an error.
    - In `return` mode the message answers the Link call it came from: the call keeps the path it took in
      `msg._linkSource`. A message that did not come from a Link call is an error.
    - A link loop (a message that goes around through links) works like a loop of wires: messages are queued,
      nothing recurses.
    - Node-RED has the same kind of node, called link out.
    """

    type = "link-out"
    label = "Link out"
    category = "common"
    icon = "log-out"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        mode: Literal["send", "return"] = Field(default="send", title="Mode")
        channel: str = Field(default="", title="Channel", json_schema_extra={**show_if(mode="send"), "format": "link-channel"})

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self.config.mode == "return":
            self._rt.link_return(self, msg)
            return
        targets = self._rt.link_targets(self, self.config.channel)
        if not targets:
            self.status("red", f'no link in "{self.config.channel}"')
            return
        self.clear_status()
        for i, target in enumerate(targets):
            self._rt.link_deliver(self, target, msg if i == 0 else copy.deepcopy(msg))


class LinkCall(Node):
    """Calls the Link in of its channel and waits for the answer of a Link out.

    Use it to call a part of the project that answers, such as a function that computes a value, and go on
    with the answer.

    ### Inputs
    - `payload` — any message. It is kept until the answer comes back or the call times out.

    ### Outputs
    - **Output** — the answer: the message that the Link out in return mode sent back.

    ### Configuration
    - **Channel** — the channel of the Link in to call. When empty, the channel is read from `msg.target`.
    - **Timeout (s)** — how long to wait for the answer. After that, the call fails with an error and the
      message is dropped.

    ### Details
    - The channel must have exactly one Link in: no Link in or several are an error.
    - Calls can be nested: the called part may call another one, and each call gets its own answer.
    - A second answer to the same call, or one that comes after the timeout, is ignored.
    - The node is finished with the message when the answer comes back: a **Complete** node can watch it for that.
    - While calls are pending, the node shows `waiting <n>` in blue.
    - Node-RED has the same kind of node, called link call.
    """

    type = "link-call"
    label = "Link call"
    category = "common"
    icon = "phone-outgoing"
    inputs = 1
    outputs = 1
    defers_completion = True  # finished when the answer comes back, not when the call is sent

    class Config(Node.Config):
        channel: str = Field(default="", title="Channel", json_schema_extra={"format": "link-channel"})
        timeout: float = Field(default=30, gt=0, title="Timeout (s)")

    def __init__(self, id: str, config: BaseModel, runtime: Runtime, flow_id: str) -> None:
        super().__init__(id, config, runtime, flow_id)
        # pending calls: call id → (the message as it was sent, the timer that fails the call)
        self._calls: dict[str, tuple[Msg, asyncio.Task[Any]]] = {}

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        channel = self.config.channel
        if not channel.strip():
            channel = msg.get("target")
            if channel is None:
                raise ValueError("a link call needs a channel: set Channel, or msg.target")
            if not isinstance(channel, str):
                raise ValueError(f"msg.target must be the channel name as text, got {type(channel).__name__}")
        targets = self._rt.link_targets(self, channel)
        if not targets:
            raise ValueError(f'no link in "{channel}"')
        if len(targets) > 1:
            raise ValueError(f'{len(targets)} link in nodes named "{channel}": a link call needs exactly one')
        stack = msg.get("_linkSource", [])
        if not isinstance(stack, list):
            raise ValueError("msg._linkSource must be a list (the path of the link calls)")
        call_id = new_msgid()
        original = copy.deepcopy(msg)
        timer = self.create_task(self._expire(call_id, channel, self.config.timeout))
        self._calls[call_id] = (original, timer)
        msg["_linkSource"] = [*stack, {"node": self.id, "id": call_id}]
        self._show_waiting()
        self._rt.link_deliver(self, targets[0], msg)

    def answer(self, call_id: str, msg: Msg) -> None:
        """The called side has answered call `call_id`. An unknown or finished call is ignored."""
        pending = self._calls.pop(call_id, None)
        if pending is None:
            return
        pending[1].cancel()
        self._show_waiting()
        self.create_task(self.send(msg))
        self.complete(msg)

    async def _expire(self, call_id: str, channel: str, timeout: float) -> None:
        await asyncio.sleep(timeout)
        pending = self._calls.pop(call_id, None)
        if pending is None:
            return
        self._show_waiting()
        exc = TimeoutError(f'no answer from "{channel}" within {timeout:g} s')
        self._rt.report_error(self, exc, pending[0])

    def _show_waiting(self) -> None:
        if self._calls:
            self.status("blue", f"waiting {len(self._calls)}")
        else:
            self.clear_status()

    async def on_stop(self) -> None:
        self._calls.clear()


NODES = [LinkIn, LinkOut, LinkCall]
