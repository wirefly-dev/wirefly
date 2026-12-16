"""Breakpoints: messages held on their way into a node, to look at them, change them, step through a flow.

A message is held when it arrives at a node that has a breakpoint, or when it leaves a node being stepped
through (Step: the message goes in, and what the node sends next is held at the nodes it reaches). A held
message waits until it is continued (as it is, or changed), stepped, or dropped. Breakpoints belong to the
running Wirefly: they are not saved with the flows, and go with their node.

At most `MAX_HELD` messages wait at once: past that, messages go through (a breakpoint on a busy wire must
not eat the memory), and the editor is told once.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .events import sanitize

if TYPE_CHECKING:
    from .node import Msg, Node
    from .runtime import Runtime

MAX_HELD = 200


@dataclass
class Held:
    id: int
    node: str  # where it is going
    source: str  # where it comes from ("" when not from a wire: an inject button, a link…)
    msg: Msg
    at: float = field(default_factory=time.time)


class Debugger:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.breakpoints: set[str] = set()
        self.stepping: set[str] = set()  # nodes whose next messages out are held
        self.held: list[Held] = []
        self._ids = itertools.count(1)
        self._overflow_told = False
        self.rev = 0  # counts the changes: the editor keeps the newest state, whichever way it came

    @property
    def active(self) -> bool:
        return bool(self.breakpoints or self.stepping)

    # ------------------------------------------------------------------ holding

    def hold(self, node: Node, msg: Msg, source: str = "") -> bool:
        """Called for every message about to enter `node`: True when it is held here instead."""
        if node.id not in self.breakpoints and source not in self.stepping:
            return False
        if len(self.held) >= MAX_HELD:
            if not self._overflow_told:
                self._overflow_told = True
                self.rt.toast(f"{MAX_HELD} messages wait at breakpoints: the next ones go through", "warning", admins=True)
            return False
        self.held.append(Held(next(self._ids), node.id, source, msg))
        self._changed()
        return True

    def sent_out(self, node_id: str) -> None:
        """`node_id` sent a message (all its targets were offered it): a step from it is over."""
        if node_id in self.stepping:
            self.stepping.discard(node_id)
            self._changed()

    # ------------------------------------------------------------------ actions

    def set_breakpoint(self, node_id: str, on: bool) -> None:
        (self.breakpoints.add if on else self.breakpoints.discard)(node_id)
        self._changed()

    def _take(self, held_id: int) -> Held:
        for i, h in enumerate(self.held):
            if h.id == held_id:
                return self.held.pop(i)
        raise KeyError(held_id)

    def release(self, held_id: int, msg: Msg | None = None, step: bool = False) -> bool:
        """Let a held message in (changed: `msg`). `step`: what the node sends next is held. False when its node
        is gone (the message is dropped)."""
        h = self._take(held_id)
        if msg is not None:
            msg.setdefault("_msgid", h.msg.get("_msgid"))
            h.msg = msg
        node = self.rt.nodes.get(h.node)
        if step and node is not None:
            self.stepping.add(h.node)
        self.stepping.discard(h.source)  # the step that held it is over
        if node is not None:
            node._deliver(h.msg, held=True)
        self._overflow_told = False
        self._changed()
        return node is not None

    def drop(self, held_id: int) -> None:
        h = self._take(held_id)
        self.stepping.discard(h.source)
        self._changed()

    def release_all(self) -> int:
        """Every held message goes on, and stepping stops (the breakpoints stay)."""
        held, self.held = self.held, []
        self.stepping.clear()
        for h in held:
            node = self.rt.nodes.get(h.node)
            if node is not None:
                node._deliver(h.msg, held=True)
        self._overflow_told = False
        self._changed()
        return len(held)

    def clear(self) -> int:
        """No breakpoint any more, and every held message goes on."""
        self.breakpoints.clear()
        return self.release_all()

    def prune(self, nodes: set[str]) -> None:
        """After a deploy: forget the nodes that are gone, and drop what waited for them."""
        before = (len(self.breakpoints), len(self.stepping), len(self.held))
        self.breakpoints &= nodes
        self.stepping &= nodes
        self.held = [h for h in self.held if h.node in nodes]
        if before != (len(self.breakpoints), len(self.stepping), len(self.held)):
            self._changed()

    # ------------------------------------------------------------------ report

    def report(self) -> dict[str, Any]:
        return {
            "rev": self.rev,
            "breakpoints": sorted(self.breakpoints),
            "stepping": sorted(self.stepping),
            "held": [{"id": h.id, "node": h.node, "source": h.source, "at": h.at, "msg": sanitize(h.msg)} for h in self.held],
        }

    def _changed(self) -> None:
        self.rev += 1
        self.rt.bus.emit({"t": "debugger", **self.report()})
