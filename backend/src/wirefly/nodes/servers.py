"""The shortcut to a server of another flow tab (service wires stay within a tab)."""

from __future__ import annotations

from pydantic import Field

from ..node import Msg, Node, SendFn


class ServerRef(Node):
    """A shortcut to a server node of another flow tab.

    Service wires connect nodes of the same tab. To use a server from another tab, drop a shortcut to
    it from the palette (**Servers** › the server's name) and wire the shortcut instead: the nodes
    get the server itself, one shared connection.

    ### Configuration
    - **Server** — the server node this shortcut stands for. Set when the shortcut is created.

    ### Details
    - Editing the server (in its own tab) changes it everywhere its shortcuts are wired.
    - A shortcut whose server was deleted connects nothing: the nodes wired to it say that no server
      is connected.
    """

    type = "server-ref"
    label = "Server shortcut"
    category = "servers"
    icon = "link"
    inputs = 0
    outputs = 0
    provides = "*"  # whatever its server provides (the editor checks the kind of the server itself)

    class Config(Node.Config):
        server: str = Field(default="", title="Server", max_length=200, json_schema_extra={"format": "server-ref"})

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        """No input."""


NODES: list[type[Node]] = [ServerRef]
