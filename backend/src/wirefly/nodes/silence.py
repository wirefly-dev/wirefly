"""Silence: tells when a sensor has stopped sending, and when it is back."""

from __future__ import annotations

import asyncio
import math
import time
from typing import Any, ClassVar, Literal

from pydantic import Field

from wirefly.node import Msg, Node, SendFn

MAX_TOPICS = 1000
UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}
LONG = [(86400, "d"), (3600, "h"), (60, "min")]


def span(seconds: float) -> str:
    """2 h, 1 d 4 h, 45 min, 30 s."""
    left, parts = round(seconds), []
    for size, unit in LONG:
        if left >= size:
            parts.append(f"{left // size} {unit}")
            left %= size
    return " ".join(parts[:2]) or f"{left} s"


class Silence(Node):
    """Tells when a sensor has stopped sending, and when it is back.

    A flat battery or a lost connection makes no error: the messages just stop. Wire your sensors to this node,
    and it sends a message when one of them has been silent for too long.

    ### Inputs
    - Any message: its topic has just been heard. The payload does not matter.

    ### Outputs
    1. **Silent** — once, when a topic has sent nothing for **Silent after**. `payload` is a sentence such as
       `home/kitchen/temp has been silent for 2 h`, ready for a **Notify** node; `topic` is the topic, `silent` is `true` and
       `last` the time of its last message (seconds since 1970), or `null` if it never sent any.
    2. **Back** — when a silent topic sends again: the same properties, with `silent` `false`. `last` is the time of
       the message before the silence.

    ### Configuration
    - **Silent after** and **Unit** — how long without a message is too long. Choose more than twice the time between two
      messages of your slowest sensor. Default: 2 hours.
    - **Watch** — `each topic` apart (default), or `all messages` together: silent when nothing at all comes in.
    - **Expected topics** — comma-separated topics to watch even if they never send anything. Empty: a topic is watched from
      its first message on. Used with `each topic`.

    ### Details
    - The status is green with the number of topics heard, or red with the silent ones.
    - The topics are kept after a restart. Each one then gets the whole delay again, so Wirefly being off is not
      taken for a silence; a topic already told as silent is not told again.
    - A retained MQTT message (`msg.retain` is `true`) is an old one, which the broker repeats: its topic is watched, but not
      taken as heard.
    - A sensor you removed for good stays red. To forget it, delete this node's `topics` in the **Context** panel: from the next
      message on, the node starts again from nothing.
    - At most 1000 topics are watched: beyond, the one heard longest ago is forgotten.
    - Example: **MQTT in** on `zigbee2mqtt/+` → **Silence** → **Notify** on the first output.
    """

    type = "silence"
    label = "Silence"
    category = "logic"
    icon = "bell-ring"
    description = "Tells when a sensor has stopped sending, and when it is back."
    inputs = 1
    outputs = 2
    output_labels: ClassVar[list[str]] = ["Silent", "Back"]

    class Config(Node.Config):
        after: float = Field(default=2, gt=0, le=10000, title="Silent after")
        unit: Literal["seconds", "minutes", "hours", "days"] = Field(default="hours", title="Unit")
        watch: Literal["each topic", "all messages"] = Field(default="each topic", title="Watch")
        expected: str = Field(default="", title="Expected topics")

    async def on_start(self) -> None:
        self._after = self.config.after * UNITS[self.config.unit]
        self._new = asyncio.Event()
        self._load()
        self._keep()
        self.create_task(self._watch())

    def _load(self) -> None:
        each = self.config.watch == "each topic"
        kept = self.context.get("topics")
        # topic -> {"last": time of its last message or None, "silent": bool}; the one heard longest ago first
        self._topics: dict[str, dict[str, Any]] = {}
        for topic, state in kept.items() if isinstance(kept, dict) else ():
            if isinstance(state, dict) and (topic != "") == each:
                last = state.get("last")
                self._topics[topic] = {"last": last if isinstance(last, int | float) else None, "silent": state.get("silent") is True}
        for topic in (t.strip() for t in self.config.expected.split(",")) if each else [""]:
            if topic or not each:
                self._topics.setdefault(topic, {"last": None, "silent": False})
        # monotonic times: a change of the clock is not a silence
        self._due = {t: time.monotonic() + self._after for t, s in self._topics.items() if not s["silent"]}

    def _reload_if_deleted(self) -> None:
        """The user deleted what is kept, in the Context panel: forget every topic."""
        if self.context.get("topics") is None:
            self._load()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        self._reload_if_deleted()
        topic = ""
        if self.config.watch == "each topic":
            topic = str(msg.get("topic") or "") or "(no topic)"
        state = self._topics.pop(topic, None)
        known = state is not None
        state = state or {"last": None, "silent": False}
        self._topics[topic] = state  # heard last
        if msg.get("retain") is True:
            if known:
                return
            self._due[topic] = time.monotonic() + self._after
        else:
            before, was_silent = state["last"], state["silent"]
            state.update(last=time.time(), silent=False)
            self._due[topic] = time.monotonic() + self._after
            if was_silent:
                away = f" after {span(state['last'] - before)}" if before else ""
                await send(self._about(topic, f"is back{away}", False, before), 1)
        while len(self._topics) > MAX_TOPICS:
            oldest = next(iter(self._topics))
            del self._topics[oldest]
            self._due.pop(oldest, None)
        self._new.set()
        self._keep()

    async def _watch(self) -> None:
        while True:
            self._reload_if_deleted()
            now = time.monotonic()
            for topic in [t for t, due in self._due.items() if due <= now]:
                if self._due.get(topic, math.inf) > now:
                    continue  # heard, or forgotten, while the one before was sent
                del self._due[topic]
                state = self._topics[topic]
                state["silent"] = True
                self._keep()
                last = state["last"]
                text = f"has been silent for {span(max(time.time() - last, self._after))}" if last else "has not sent anything yet"
                await self.send(self._about(topic, text, True, last), 0)
            if self._due:  # a message only moves a time further away: nothing is due before
                await asyncio.sleep(max(0.0, min(self._due.values()) - time.monotonic()))
            else:
                self._new.clear()
                await self._new.wait()

    def _about(self, topic: str, text: str, silent: bool, last: float | None) -> Msg:
        return self.new_message(f"{topic or self.name} {text}", topic, silent=silent, last=last)

    def _keep(self) -> None:
        self.context.set("topics", {t: dict(s) for t, s in self._topics.items()})
        self._show()

    def _show(self) -> None:
        silent = [t for t, s in self._topics.items() if s["silent"]]
        heard = sum(s["last"] is not None for s in self._topics.values())
        if silent:
            self.status("red", f"silent: {', '.join(silent)}".rstrip(": "))
        elif not heard:
            self.status("grey", "waiting for messages")
        else:
            self.status("green", f"{heard} heard" if self.config.watch == "each topic" else "heard")


NODES = [Silence]
