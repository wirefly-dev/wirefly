"""The Function node: user Python code run on every message."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from pydantic import Field

from ..node import Msg, Node, SendFn, code_field

DEFAULT_CODE = """\
async def on_message(msg, send):
    # msg is a dict: msg["payload"], msg["topic"], …
    # use context / flow / global_ to keep state, node.status(...) to show a status
    await send(msg)
"""


class Function(Node):
    """Runs Python code on each message.

    The code defines `on_message(msg, send)`, called for every incoming message. Use it for logic the
    other nodes cannot express: calculations, custom routing, several outputs, or state kept between messages.

    ### Inputs
    - Any message, passed to `on_message` as a dict: `msg["payload"]`, `msg["topic"]` and any other
      property. The code may change it and return it.

    ### Outputs
    - **Output 1** — sent with `return msg`, `send(msg)` or `send(msg, 0)`.
    - **Output 2 to 10** — exist when **Outputs** is greater than 1: `send(msg, 1)` for output 2,
      `send(msg, 2)` for output 3, and so on.

    ### Configuration
    - **Code** — the Python code. It must define `on_message(msg, send)` (sync or async). It may also
      define `on_start()` and `on_stop()`.
    - **Outputs** — number of outputs, from 1 to 10. Default 1. Each output is wired separately in the editor.

    ### Details
    - Names available in the code: `context`, `flow`, `global_`, `node`, `env` and `send`.
    - `env` holds the parameters of the subflow instance the node runs in (a dict of strings;
      empty outside a subflow). Inside a subflow, `flow` is the instance's own store.
    - The stores `context` (this node only), `flow` (every node of the same flow tab) and `global_` (every
      node) have `get(key, default=None)`, `set(key, value)`, `delete(key)`, `keys()` and `clear()`. They
      are saved in the project (`context/`, kept out of git) and survive a restart of Wirefly, as long as the
      values are JSON (numbers, text, lists, dicts…): anything else is kept in memory only. `context` is kept
      when the node is redeployed and dropped when it is removed. The Context tab of the editor shows them.
    - `node.status(color, text)` shows a status under the node (`green`, `blue`, `yellow`, `red` or `grey`);
      `node.clear_status()` removes it; `node.log` is a logger for the server log.
    - Return value: `None` sends nothing; a dict is sent on output 1; a list sends one message per output,
      so `[a, None, b]` sends `a` on output 1 and `b` on output 3 (`None` entries are skipped).
    - `send(msg, n)` (`n` is the output index, starting at 0) works with or without `await`.
    - `on_start()` runs once when the node is deployed, before any message; `on_stop()` runs when the node
      is removed or redeployed.
    - An exception in `on_message` is an error: the message is dropped and a Catch node gets the error.
      Returning anything other than a dict, a list or `None` is an error too (`TypeError`).
    - A syntax error, or a missing `on_message`, stops the node at deploy time with a red status.
    - A message that comes from an **HTTP in** node must keep its `_msgid` when you return a new dict
      (copy it, or return the same dict), otherwise **HTTP response** cannot answer it.

    Example (set **Outputs** to 2 to use the second output):

    ```python
    async def on_message(msg, send):
        value = msg["payload"]
        if not isinstance(value, (int, float)):
            node.status("red", "not a number")
            return None                          # nothing is sent

        total = context.get("total", 0) + value  # kept by this node
        context.set("total", total)
        flow.set("last", value)                  # shared with the other nodes of the tab

        msg["payload"] = total
        if total > 100:
            send(msg, 1)                         # output 2, no await needed
            return None
        return msg                               # output 1
    ```
    """

    type = "function"
    label = "Function"
    category = "function"
    icon = "code"

    class Config(Node.Config):
        code: str = code_field(DEFAULT_CODE)
        outputs: int = Field(default=1, title="Outputs", ge=1, le=10)

    async def on_start(self) -> None:
        ns: dict[str, Any] = {
            "__name__": f"wirefly_function_{self.id}",
            "context": self.context,
            "flow": self.flow,
            "global_": self.global_,
            "node": self,
            "env": self.env,
            "send": self._user_send,
        }
        try:
            code = compile(self.config.code, f"<function {self.name}>", "exec")
        except SyntaxError as exc:
            self.status("red", f"syntax error line {exc.lineno}: {exc.msg}")
            raise
        exec(code, ns)  # noqa: S102 - running user code is the point of this node
        self._handler = ns.get("on_message")
        if not callable(self._handler):
            self.status("red", "on_message(msg, send) is not defined")
            raise RuntimeError("the code must define on_message(msg, send)")
        self._on_stop = ns.get("on_stop")
        on_start = ns.get("on_start")
        if callable(on_start):
            res = on_start()
            if inspect.isawaitable(res):
                await res

    def _user_send(self, msg: Any, output: int = 0) -> asyncio.Task[None]:
        """`send` given to user code: works with or without `await`, even from a sync function."""
        return self.create_task(self.send(msg, output))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        res = self._handler(msg, self._user_send)
        if inspect.isawaitable(res):
            res = await res
        if res is None:
            return
        if not isinstance(res, dict | list):
            raise TypeError(
                f"on_message must return a message (dict), a list of messages or None — got {type(res).__name__}"
            )
        await send(res)

    async def on_stop(self) -> None:
        if callable(getattr(self, "_on_stop", None)):
            res = self._on_stop()
            if inspect.isawaitable(res):
                await res


NODES = [Function]
