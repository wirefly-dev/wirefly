"""Logic nodes: switch, change, range, delay, trigger and filter."""

import asyncio
import copy
import json
import math
import regex
from collections import deque
from operator import ge, gt, le, lt
from typing import Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from wirefly.node import Msg, Node, SendFn, show_if
from wirefly.nodes._props import del_prop, get_prop, has_prop, set_prop

MAX_BACKLOG = 1000  # rate limit mode: messages waiting their turn

_ORDERING = {">": gt, ">=": ge, "<": lt, "<=": le}
_MISSING = object()


def _to_float(value: Any) -> float | None:
    """A finite number, or None. Booleans are not numbers here."""
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def _parse(text: str) -> Any:
    """Return the JSON value of `text`, or `text` itself when it is not valid JSON.

    NaN/Infinity are not JSON: they stay text.
    """
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return text


REGEX_TIMEOUT = 1.0  # seconds
MAX_TOPICS = 10_000  # topics a Filter remembers (one value each)


def _round_half_up(x: float) -> int:
    return math.floor(x + 0.5)


def _compare(prop: Any, operator: str, value: str) -> bool:
    if operator in _ORDERING:
        a, b = _to_float(prop), _to_float(value)
        return a is not None and b is not None and _ORDERING[operator](a, b)
    if operator in ("==", "!="):
        a, b = _to_float(prop), _to_float(value)
        if a is not None and b is not None:
            equal = a == b
        elif prop is None or isinstance(prop, bool):
            # the Value is typed as text: `true`, `false`, `null` (JSON) — Python's spelling still works
            equal = value in (json.dumps(prop), str(prop))
        else:
            equal = str(prop) == value
        return equal if operator == "==" else not equal
    if prop is None:  # nothing to search in
        return False
    if operator == "contains":
        return value in str(prop)
    try:
        # the `regex` engine does not blow up on patterns like (a+)+$, and gives up after a while:
        # the text comes from the wire (MQTT, HTTP…) and must not be able to freeze every flow
        return regex.search(value, str(prop), timeout=REGEX_TIMEOUT) is not None
    except TimeoutError:
        raise TimeoutError(f"the regular expression took more than {REGEX_TIMEOUT:g} s on this value") from None


class Switch(Node):
    """Routes messages to output 0 when a rule matches, else to output 1.

    Tests one property of the message against a rule: a comparison, a text search or a regular
    expression. Matching messages leave on the first output, the others on the second.

    ### Inputs
    - Any message. Only the property named in **Property** is read; the message is passed on unchanged.

    ### Outputs
    1. **Match** — the messages for which the rule is true.
    2. **Otherwise** — the messages for which the rule is false. Used only when **Add "otherwise" output**
       is on; when it is off, these messages are dropped.

    ### Configuration
    - **Property** — the property to test: `msg.payload` (default), `msg.topic`, or a nested path such as
      `msg.data.temp`. The `msg.` prefix is optional.
    - **Rule** — `>`, `>=`, `<`, `<=` (numbers), `==`, `!=`, `contains` (the text contains **Value**) or
      `regex` (the text contains a match of the regular expression **Value**). Default `>`.
    - **Value** — what to compare with, as text. Default `24`. With `regex`, a Python regular expression.
    - **Add "otherwise" output** — send the non-matching messages on output 2. On by default.

    ### Details
    - Ordering rules compare numbers only. Numeric text such as `"30"` counts as a number; non-numeric text,
      booleans and missing properties never match.
    - `==` and `!=` compare numbers when both sides are numbers, and text otherwise. `!=` is the only rule
      that matches a missing property.
    - `contains` and `regex` work on the text form of the value (`str()`), so a list or an object is matched by its text.
    - An invalid regular expression is refused when the flow is deployed (red status on the node).
    - Example: with **Property** `msg.payload`, **Rule** `>` and **Value** `24`, a payload of `30` goes to
      output 1 and a payload of `12` goes to output 2.
    """

    type = "switch"
    label = "Switch"
    category = "logic"
    icon = "git-fork"
    description = "Routes messages based on rules."
    inputs = 1
    outputs = 2
    output_labels = ["match", "otherwise"]

    class Config(Node.Config):
        model_config = ConfigDict(coerce_numbers_to_str=True)
        property: str = Field(default="msg.payload", title="Property")
        operator: Literal[">", ">=", "<", "<=", "==", "!=", "contains", "regex"] = Field(default=">", title="Rule")
        value: str = Field(default="24", title="Value", json_schema_extra={"format": "value"})
        otherwise: bool = Field(default=True, title='Add "otherwise" output')

        @model_validator(mode="after")
        def _valid_regex(self) -> Self:
            if self.operator == "regex":
                try:
                    regex.compile(self.value)  # the engine that will run it
                except regex.error as exc:
                    raise ValueError(f"invalid regular expression: {exc}") from exc
            return self

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if _compare(get_prop(msg, self.config.property), self.config.operator, self.config.value):
            await send(msg)
        elif self.config.otherwise:
            await send(msg, 1)


class Change(Node):
    """Sets, changes (search & replace), moves or deletes message properties.

    Edits the message before it goes on. Works on any property, including nested ones such as
    `msg.data.temp`.

    ### Inputs
    - Any message.

    ### Outputs
    - **Output** — the edited message. It is always sent, even when nothing changed.

    ### Configuration
    - **Action** — `set` (default), `change`, `move` or `delete`.
    - **Property** — the property to act on: `msg.payload` (default), `msg.topic` or a nested path such as
      `msg.data.temp`.
    - **Search for** — used by `change` only: the text to look for in the property.
    - **To** — the new value for `set`; the replacement text for `change`; the new property path for `move`,
      e.g. `msg.reading`.

    ### Details
    - `set` and **To**: valid JSON becomes that value (`42` a number, `true` a boolean, `{"unit": "C"}` an
      object); any other text is stored as text. Unlike **Inject**, `timestamp` is stored as the text `timestamp`.
    - `change` on a text property replaces every occurrence of **Search for** by **To**. On a value that is
      not text, the whole value is replaced by **To** when its text is exactly **Search for**. An empty
      **Search for** does nothing.
    - `move` copies the value to the new path and removes the old one. A missing source, or a move to the
      same path, does nothing.
    - `delete` removes the property if it exists.
    - `set` and `move` create the missing objects on the way (`msg.data` for `msg.data.temp`). A value on
      the way that is not an object is replaced by one.
    - An invalid path such as `msg..temp` is an error: the message is dropped and a Catch node gets the error.
    - Example: **Action** `set`, **Property** `msg.data.temp` and **To** `21.5` add `data: {"temp": 21.5}`
      to the message.
    """

    type = "change"
    label = "Change"
    category = "logic"
    icon = "replace"
    description = "Sets, changes, moves or deletes message properties."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        action: Literal["set", "change", "move", "delete"] = Field(default="set", title="Action")
        property: str = Field(default="msg.payload", title="Property")
        search: str = Field(
            default="",
            title="Search for",
            description="Text replaced by “To” in the property.",
            json_schema_extra=show_if(action="change"),
        )
        to: str = Field(default="", title="To", json_schema_extra={"format": "value"})

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        if cfg.action == "set":
            set_prop(msg, cfg.property, _parse(cfg.to))
        elif cfg.action == "change":
            current = get_prop(msg, cfg.property)
            if isinstance(current, str) and cfg.search:
                set_prop(msg, cfg.property, current.replace(cfg.search, cfg.to))
            elif cfg.search and current is not None and str(current) == cfg.search:
                set_prop(msg, cfg.property, _parse(cfg.to))  # whole-value replacement for non-strings
        elif cfg.action == "move":
            src, dst = cfg.property.removeprefix("msg."), cfg.to.removeprefix("msg.")
            if dst.startswith(src + "."):
                raise ValueError(f"cannot move {src!r} inside itself ({dst!r})")
            if has_prop(msg, cfg.property) and src != dst:
                value = get_prop(msg, cfg.property)
                set_prop(msg, cfg.to, value)  # may raise: the source is still intact
                if not src.startswith(dst + "."):  # moved onto its own parent: the source is already gone
                    del_prop(msg, cfg.property)
        else:
            del_prop(msg, cfg.property)
        await send(msg)


class Range(Node):
    """Maps a numeric payload from one range to another.

    Scales `msg.payload` linearly from the **From** range to the **To** range, for example a sensor
    reading from 0 to 1023 turned into a percentage from 0 to 100.

    ### Inputs
    - `payload` — a number, or text holding a number such as `"512"`. Anything else is an error.

    ### Outputs
    - **Output** — the same message, with `payload` replaced by the scaled value: a float, or an integer
      when **Round to integer** is on.

    ### Configuration
    - **From min** — lowest value of the input range. Default 0.
    - **From max** — highest value of the input range. Default 1023.
    - **To min** — the value that **From min** becomes. Default 0.
    - **To max** — the value that **From max** becomes. Default 100.
    - **Clamp to target range** — keep the result between **To min** and **To max**. On by default; when off,
      out-of-range inputs give results outside the target range.
    - **Round to integer** — round the result to the nearest integer, halves rounded up. Off by default: the
      result keeps up to 6 decimals.

    ### Details
    - Formula: `to_min + (x - from_min) * (to_max - to_min) / (from_max - from_min)`. Reversed ranges work.
    - A payload that is not a number (booleans included) is an error, `ValueError: payload is not a number: ...`.
      The message is dropped and a Catch node gets the error.
    - **From min** equal to **From max** is an error (the source range is empty).
    - Example: payload `512` with the default ranges gives `50.048876`; with **Round to integer** on, `50`.
    """

    type = "range"
    label = "Range"
    category = "logic"
    icon = "ruler"
    description = "Maps a numeric value from one range to another."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        from_min: float = Field(default=0.0, title="From min")
        from_max: float = Field(default=1023.0, title="From max")
        to_min: float = Field(default=0.0, title="To min")
        to_max: float = Field(default=100.0, title="To max")
        clamp: bool = Field(default=True, title="Clamp to target range")
        round: bool = Field(default=False, title="Round to integer")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        x = _to_float(msg.get("payload"))
        if x is None:
            raise ValueError(f"payload is not a number: {msg.get('payload')!r}")
        if cfg.from_max == cfg.from_min:
            raise ValueError("source range is empty (from min == from max)")
        result = cfg.to_min + (x - cfg.from_min) * (cfg.to_max - cfg.to_min) / (cfg.from_max - cfg.from_min)
        if cfg.clamp:
            result = min(max(result, min(cfg.to_min, cfg.to_max)), max(cfg.to_min, cfg.to_max))
        msg["payload"] = _round_half_up(result) if cfg.round else round(result, 6)
        await send(msg)


class Delay(Node):
    """Delays each message, or rate-limits messages to one per interval.

    Holds messages back: either each one for a fixed time, or as a steady flow with a fixed interval
    between two messages, for example to respect the rate limit of an API.

    ### Inputs
    - Any message. It is sent on unchanged, later.

    ### Outputs
    - **Output** — the same messages, delayed.

    ### Configuration
    - **Mode** — `delay` (default): each message is sent **Seconds** after it arrived, independently of
      the others. `rate limit`: messages are sent one by one, **Seconds** apart; the first one goes out at
      once and the others wait in a queue.
    - **Seconds** — the delay (delay mode) or the interval between two messages (rate limit). 0 or more.
      Default 1.

    ### Details
    - The status under the node shows blue `delaying N` (N messages waiting) in delay mode, or `queued N`
      in rate-limit mode.
    - In rate-limit mode at most 1000 messages wait in memory; when the queue is full, a new message is
      dropped with an error (a Catch node gets it).
    - Waiting messages are lost when the node is removed or the flow is redeployed.
    - A **Complete** node watching this one gets each message when it is sent on, not when it arrives.
    - Example: rate limit with **Seconds** `2`; five messages arriving together go out at 0, 2, 4, 6 and 8 seconds.
    """

    type = "delay"
    label = "Delay"
    category = "logic"
    icon = "timer"
    description = "Delays or rate-limits messages."
    inputs = 1
    outputs = 1
    defers_completion = True  # a Complete node hears of a message once it is sent on, not when it arrives

    class Config(Node.Config):
        mode: Literal["delay", "rate limit"] = Field(default="delay", title="Mode")
        seconds: float = Field(default=1.0, ge=0, title="Seconds")

    async def on_start(self) -> None:
        self._pending = 0
        self._backlog: deque[Msg] = deque()
        self._pump: asyncio.Task[Any] | None = None

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self.config.mode == "delay":
            self._pending += 1
            self._show_pending()
            self.create_task(self._release_later(msg, send))
            return
        if len(self._backlog) >= MAX_BACKLOG:
            raise OverflowError(f"rate limit queue full ({MAX_BACKLOG} messages): message dropped")
        self._backlog.append(msg)
        self._show_backlog()
        if self._pump is None or self._pump.done():
            self._pump = self.create_task(self._drain(send))

    async def _release_later(self, msg: Msg, send: SendFn) -> None:
        await asyncio.sleep(self.config.seconds)
        self._pending -= 1
        self._show_pending()
        await send(msg)
        self.complete(msg)

    async def _drain(self, send: SendFn) -> None:
        while self._backlog:
            msg = self._backlog.popleft()
            await send(msg)
            self.complete(msg)
            self._show_backlog()
            await asyncio.sleep(self.config.seconds)

    def _show_pending(self) -> None:
        if self._pending:
            self.status("blue", f"delaying {self._pending}")
        else:
            self.clear_status()

    def _show_backlog(self) -> None:
        if self._backlog:
            self.status("blue", f"queued {len(self._backlog)}")
        else:
            self.clear_status()


class Trigger(Node):
    """Sends a message, then optionally a second one after a delay.

    Sends a first message at once, then a second one once no new message has come for **After (s)**.
    For example: switch a light on, and off again ten seconds after the last motion.

    ### Inputs
    - Any message. Its properties are copied into the messages the node sends.

    ### Outputs
    - **Output** — a message with `payload` set to **Send** when the node is idle, then a message with
      `payload` set to **Then send** once the timer has run out.

    ### Configuration
    - **Send** — payload of the first message. Valid JSON is parsed (`1` is a number, `true` a boolean);
      other text is sent as text. Default `1`.
    - **Then send** — payload of the second message, same rules. Default `0`.
    - **After (s)** — seconds of silence before **Then send**. 0 or more. Default 5.

    ### Details
    - While the timer runs, incoming messages do not send **Send** again: each one restarts the timer, so
      **Then send** comes **After (s)** after the last message. The second message uses the properties of the
      last message received.
    - The status is blue `triggered` while the timer runs, and is cleared when **Then send** goes out.
    - Removing the node or redeploying the flow cancels a pending **Then send**.
    - Example: **Send** `true`, **Then send** `false` and **After (s)** `10`: a motion sensor turns the light on
      at once, and off 10 seconds after the last motion.
    """

    type = "trigger"
    label = "Trigger"
    category = "logic"
    icon = "hourglass"
    description = "Sends a message, then optionally a second one after a delay."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        first: str = Field(default="1", title="Send", json_schema_extra={"format": "value"})
        then: str = Field(default="0", title="Then send", json_schema_extra={"format": "value"})
        after: float = Field(default=5.0, ge=0, title="After (s)")

    async def on_start(self) -> None:
        self._timer: asyncio.Task[Any] | None = None

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        later = copy.deepcopy(msg)  # the second message must not share objects with the first one
        if self._timer is None or self._timer.done():
            await send({**msg, "payload": _parse(self.config.first)})
        else:
            # Already triggered: extend the delay instead of resending `first`.
            self._timer.cancel()
        self._timer = self.create_task(self._then(later, send))
        self.status("blue", "triggered")

    async def _then(self, msg: Msg, send: SendFn) -> None:
        await asyncio.sleep(self.config.after)
        self.clear_status()
        await send({**msg, "payload": _parse(self.config.then)})


class Filter(Node):
    """Passes messages only when their value changed (report by exception).

    Drops repeated values, so that only changes go on: for example a temperature sensor that reports
    every second but whose value changes only now and then. Each topic is tracked separately.

    ### Inputs
    - `payload` — any value in **on change** mode; a number, or text holding one, in **deadband** mode.
      In deadband mode a non-numeric payload is dropped and the node shows a yellow status.

    ### Outputs
    - **Output** — the message, unchanged, only when its value is new for its topic.

    ### Configuration
    - **Mode** — `on change` (default): pass a message when its payload differs from the last one passed.
      `deadband`: pass a number only when it has moved by at least **Deadband** since the last one passed.
    - **Deadband** — the minimum change for deadband mode. 0 or more. Default 0.5.

    ### Details
    - The first message of each topic always passes.
    - `on change` compares the type as well as the value: `1` and `"1"` are different.
    - In deadband mode the original message is passed, with its payload as it arrived (e.g. the text `"21.3"`).
    - The last values are kept in memory per topic; a restart forgets them.
    - Example: deadband **0.5** with the values `20.0`, `20.2`, `20.6`, `20.4`, `21.2` lets through `20.0`, `20.6` and `21.2`.
    """

    type = "filter"
    label = "Filter"
    category = "logic"
    icon = "filter"
    description = "Only passes messages whose value changed (report by exception)."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        mode: Literal["on change", "deadband"] = Field(default="on change", title="Mode")
        band: float = Field(default=0.5, ge=0, title="Deadband")

    async def on_start(self) -> None:
        self._last: dict[str, Any] = {}

    @staticmethod
    def _same(a: Any, b: Any) -> bool:
        # True == 1 in Python, but they are different values for a flow
        if type(a) is not type(b):
            return False
        if isinstance(a, float) and math.isnan(a) and math.isnan(b):
            return True  # NaN != NaN, yet a sensor repeating NaN has not changed
        return bool(a == b)

    def _remember(self, topic: str, value: Any) -> None:
        self._last.pop(topic, None)
        self._last[topic] = value  # most recent last
        while len(self._last) > MAX_TOPICS:
            del self._last[next(iter(self._last))]  # forget the topic unseen for the longest time

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        topic = msg.get("topic", "")
        if not isinstance(topic, str):  # topics are text; anything else still gets its own slot
            topic = repr(topic)
        if self.config.mode == "on change":
            payload = msg.get("payload")
            if topic in self._last and self._same(self._last[topic], payload):
                return
            # keep our own copy: downstream nodes may mutate the payload in place
            self._remember(topic, copy.deepcopy(payload))
        else:
            value = _to_float(msg.get("payload"))
            if value is None:
                self.status("yellow", "not a number")
                return
            self.clear_status()
            if topic in self._last and abs(value - self._last[topic]) < self.config.band:
                return
            self._remember(topic, value)
        await send(msg)


NODES = [Switch, Change, Range, Delay, Trigger, Filter]
