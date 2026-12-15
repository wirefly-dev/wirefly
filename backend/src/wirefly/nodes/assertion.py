"""Assert node: checks the messages that reach it, for tests written as flows (see flowtests.py)."""

from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Any, Literal, Self

import regex
from pydantic import model_validator

from wirefly.fields import Field
from wirefly.node import Msg, Node, SendFn, show_if
from wirefly.nodes._props import get_prop, has_prop

Check = Literal[
    "equals", "not equals", "contains", "matches", "type is", ">", ">=", "<", "<=", "is true", "is false", "exists", "is missing"
]
_NO_VALUE = ("is true", "is false", "exists", "is missing")
TYPES = ("number", "string", "boolean", "object", "array", "null")
REGEX_TIMEOUT = 1.0
SETTLE = 0.25  # seconds to wait, once enough messages came, for one too many
State = Literal["waiting", "running", "pass", "fail"]


def _no_constant(name: str) -> Any:
    raise ValueError(name)


def parse_expected(text: str) -> Any:
    """JSON when it is JSON (`42`, `"42"`, `[1]`…), the text itself otherwise (NaN and Infinity are text)."""
    try:
        return json.loads(text, parse_constant=_no_constant)
    except ValueError:
        return text


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def same(a: Any, b: Any, tolerance: float = 0.0) -> bool:
    """Strict equality: `1` is not `"1"` nor `true`; numbers within `tolerance`; lists and dicts item by item."""
    if _number(a) and _number(b):
        if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
            return True
        return a == b or abs(a - b) <= tolerance
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return type(a) is type(b) and a == b
    if isinstance(a, list | tuple) and isinstance(b, list | tuple):
        return len(a) == len(b) and all(same(x, y, tolerance) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k], tolerance) for k in a)
    if isinstance(a, bytes | bytearray) and isinstance(b, str):
        return bytes(a) == b.encode()
    return type(a) is type(b) and a == b


def type_of(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if _number(value):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list | tuple):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def show(value: Any, limit: int = 80) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=repr)
    except (ValueError, RecursionError):
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Assert(Node):
    """Checks the messages that reach it: a test written as a flow.

    Wire it after the nodes to test, and an Inject with **Test input** on before them: the Tests tab of the
    editor (or `wirefly test`) fires the test inputs, and each Assert turns green or red.

    ### Inputs
    - The messages to check. Only **Property** is read.

    ### Outputs
    - **Result** — one message per verdict: `ok` (true or false), `payload` (what was received: the
      value, or the list of values when **Messages** is more than 1), `expected`, `text` (why it failed)
      and `topic` (the node's name).

    ### Configuration
    - **Property** — what to check: `msg.payload` (default), `msg.topic` or a path such as `msg.data.temp`.
    - **Check** — `equals` (default), `not equals`, `contains` (text in a text, item in a list, key in an
      object), `matches` (a regular expression found in the text), `type is` (`number`, `string`,
      `boolean`, `object`, `array` or `null`), `>`, `>=`, `<`, `<=` (numbers), `is true`, `is false`,
      `exists` or `is missing` (the property itself).
    - **Expected** — the value to compare with: JSON (`42`, `true`, `null`, `[1, 2]`, `{"a": 1}`, `"42"`
      for the text 42), or plain text when it is not JSON. Not used by `is true`, `is false`, `exists`,
      `is missing`.
    - **Tolerance** — with `equals` and `not equals`: numbers this close count as equal, also inside lists
      and objects. Default 0.
    - **Messages** — how many messages must come, each one passing the check. Default 1.
    - **No more than that** — one message more is a failure (it is waited for 0.25 s). On by default.
    - **Timeout (s)** — during a test run, the time the messages have to come; past it the test fails.
      Default 2. `0` waits for ever.

    ### Details
    - Comparisons are strict: `42` is not `"42"` nor `42.0001` (unless **Tolerance**), `1` is not `true`.
    - The verdict comes as soon as it is known: at the first message that fails the check, or once
      **Messages** messages passed (and, with **No more than that**, 0.25 s without another).
    - Outside a test run the node still checks what comes (an Inject at start, a real sensor…), with no
      timeout. A test run (the Tests tab, `wirefly test`) starts every Assert again from zero.
    - The status under the node: grey waiting, blue while messages come, green passed, red failed with why.
    """

    type = "assert"
    label = "Assert"
    category = "common"
    icon = "badge-check"
    description = "Checks the messages that reach it (tests as flows)."
    inputs = 1
    outputs = 1
    output_labels = ["result"]

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        check: Check = Field(default="equals", title="Check")
        expected: str = Field(
            default="", title="Expected", json_schema_extra={"format": "value", **show_if(check=[c for c in Check.__args__ if c not in _NO_VALUE])}
        )
        tolerance: float = Field(default=0, title="Tolerance", ge=0, json_schema_extra=show_if(check=["equals", "not equals"]))
        count: int = Field(default=1, title="Messages", ge=1, le=10_000)
        exact: bool = Field(default=True, title="No more than that")
        timeout: float = Field(default=2, title="Timeout (s)", ge=0, le=3600)

        @model_validator(mode="after")
        def _check_expected(self) -> Self:
            if self.check == "matches":
                try:
                    regex.compile(self.expected)
                except regex.error as exc:
                    raise ValueError(f"invalid regular expression: {exc}") from exc
            elif self.check == "type is" and self.expected.strip().strip('"') not in TYPES:
                raise ValueError(f"Expected: a type, one of {', '.join(TYPES)}")
            elif self.check in (">", ">=", "<", "<=") and not _number(parse_expected(self.expected)):
                raise ValueError(f"Expected: a number to compare with {self.check}")
            return self

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.expected = parse_expected(self.config.expected)
        if self.config.check == "type is":
            self.expected = self.config.expected.strip().strip('"')
        self.state: State = "waiting"
        self.text = ""
        self.got: list[Any] = []
        self.started = 0.0
        self._timer: asyncio.Task[None] | None = None
        self._settle: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ checks

    def passes(self, msg: Msg) -> tuple[bool, Any]:
        """Does the message pass the check? And the value read."""
        cfg = self.config
        value = get_prop(msg, cfg.property)
        check = cfg.check
        if check == "exists":
            return has_prop(msg, cfg.property), value
        if check == "is missing":
            return not has_prop(msg, cfg.property), value
        if check == "is true":
            return value is True, value
        if check == "is false":
            return value is False, value
        if check in ("equals", "not equals"):
            equal = same(value, self.expected, cfg.tolerance)
            return equal == (check == "equals"), value
        if check == "type is":
            return type_of(value) == self.expected, value
        if check in (">", ">=", "<", "<="):
            if not _number(value) or (isinstance(value, float) and math.isnan(value)):
                return False, value
            e = self.expected
            return {">": value > e, ">=": value >= e, "<": value < e, "<=": value <= e}[check], value
        if check == "contains":
            e = self.expected
            if isinstance(value, str):
                return isinstance(e, str) and e in value, value
            if isinstance(value, list | tuple):
                return any(same(item, e) for item in value), value
            if isinstance(value, dict):
                return isinstance(e, str) and e in value, value
            return False, value
        # matches
        if not isinstance(value, str):
            return False, value
        try:
            return regex.search(self.config.expected, value, timeout=REGEX_TIMEOUT) is not None, value
        except TimeoutError:
            raise TimeoutError(f"the regular expression took more than {REGEX_TIMEOUT:g} s on this value") from None

    def _why(self, value: Any) -> str:
        cfg = self.config
        prop = cfg.property if cfg.property.startswith("msg.") else f"msg.{cfg.property}"
        if cfg.check == "exists":
            return f"{prop} is missing"
        if cfg.check == "is missing":
            return f"{prop} exists: {show(value)}"
        if cfg.check in ("is true", "is false"):
            return f"got {show(value)}, expected {cfg.check.removeprefix('is ')}"
        if cfg.check == "type is":
            return f"got {show(value)}, a {type_of(value)}, expected a {self.expected}"
        return f"got {show(value)}, expected {cfg.check} {show(self.expected) if cfg.check != 'matches' else cfg.expected}"

    # ---------------------------------------------------------------- lifecycle

    async def on_start(self) -> None:
        self._show()

    def reset(self, run: bool = True) -> None:
        """Start again from zero; `run`: a test run, with its timeout."""
        for task in (self._timer, self._settle):
            if task is not None:
                task.cancel()
        self._timer = self._settle = None
        self.got = []
        self.text = ""
        self.started = time.time()
        self.state = "running" if run else "waiting"
        if run and self.config.timeout > 0:
            self._timer = self.create_task(self._time_out(self.config.timeout))
        self._show()

    async def _time_out(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        if self.state == "running":
            n, want = len(self.got), self.config.count
            await self._verdict(False, f"{n} of {want} message{'s' if want > 1 else ''} in {seconds:g} s")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self.state in ("pass", "fail"):
            if self.state == "pass" and self.config.exact:
                value = get_prop(msg, self.config.property)
                self.got.append(value)
                await self._verdict(False, f"one message too many: {show(value)}", force=True)
            return  # a verdict is kept until the next run
        if self.state == "waiting":
            self.state = "running"
            self.started = time.time()
        ok, value = self.passes(msg)
        self.got.append(value)
        if not ok:
            await self._verdict(False, self._why(value))
            return
        n, want = len(self.got), self.config.count
        if n < want:
            self._show()
        elif n == want:
            if self.config.exact:
                self._show()
                self._settle = self.create_task(self._pass_later())
            else:
                await self._verdict(True)
        elif self.config.exact:  # within the settle time
            await self._verdict(False, f"{n} messages, expected {want}")

    async def _pass_later(self) -> None:
        await asyncio.sleep(SETTLE)
        if self.state == "running":
            await self._verdict(True)

    async def _verdict(self, ok: bool, text: str = "", force: bool = False) -> None:
        if self.state != "running" and not force:
            return
        for task in (self._timer, self._settle):
            if task is not None and task is not asyncio.current_task():
                task.cancel()
        self._timer = self._settle = None
        self.state = "pass" if ok else "fail"
        self.text = text
        self._show()
        if self.config.count == 1 and len(self.got) <= 1:
            payload = self.got[0] if self.got else None
        else:
            payload = list(self.got)
        await self.send({"payload": payload, "ok": ok, "expected": self.expected, "text": text, "topic": self.name})

    # ------------------------------------------------------------------- report

    def _show(self) -> None:
        n, want = len(self.got), self.config.count
        if self.state == "pass":
            self.status("green", "passed")
        elif self.state == "fail":
            self.status("red", self.text[:120])
        elif self.state == "running":
            self.status("blue", f"{n}/{want} received" if n or want > 1 else "running")
        else:
            self.status("grey", "waiting")
        tests = self._rt.services.get("tests")
        if tests is not None:
            tests.changed(self)

    def result(self) -> dict[str, Any]:
        return {"node": self.id, "name": self.name, "state": self.state, "text": self.text, "received": len(self.got)}


NODES = [Assert]
