"""Ready-made dashboard widgets: Clock, Timer, Calendar, Alerts, Thermostat, Form, Heatmap, Status, Image and File.

Each node but Image and File shows one of Wirefly's own HTML widgets (`assets/widgets/<name>.html`, named
`wirefly/<name>`) and keeps what it shows in its widget value, as the other dashboard nodes do; the
widget's buttons come back through `on_widget`. Image is a widget of the dashboard itself: a picture does not
fit in a widget value, so the browser fetches it from `/api/widgets/<node id>/image`. So is File, whose files
come in at `/api/widgets/<node id>/file`.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import field_validator

from ..node import Field, Msg, Node, SendFn
from ..project import write_file
from .dashboard import page_field

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LEVELS = ("info", "success", "warning", "error")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt(seconds: float) -> str:
    s = max(
        0, int(seconds + 0.999)
    )  # round up, as the widget does: 0:00 only at the very end
    h, m, sec = s // 3600, s % 3600 // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


# ------------------------------------------------------------------ Clock


class UiClock(Node):
    """A clock on the dashboard, with hands or digits.

    Shows the time and date of the screen it is on. A click on the clock switches between hands and digits,
    on every screen.

    ### Inputs
    - `payload` `analog` or `digital` — shows hands or digits.

    ### Configuration
    - **Dashboard page** — the dashboard page where the clock appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Display** — `analog` (hands, default) or `digital` (digits and the date).

    ### Details
    - The time and the date are those of the browser showing the dashboard, in its language.
    - The display chosen by a click or a message is kept until the flow is redeployed.
    """

    type = "ui-clock"
    label = "Clock"
    category = "dashboard"
    icon = "clock"
    outputs = 0
    widget = "html:wirefly/clock"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        display: Literal["analog", "digital"] = Field(
            default="analog",
            title="Display",
            json_schema_extra={"enumLabels": ["Hands", "Digits"]},
        )

    async def on_start(self) -> None:
        self.ui.set({"mode": self.config.display})

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        mode = msg.get("payload")
        if mode not in ("analog", "digital"):
            raise ValueError(f"payload {mode!r}: the clock shows 'analog' or 'digital'")
        self.ui.set({"mode": mode})


# ------------------------------------------------------------------ Timer


class UiTimer(Node):
    """A countdown timer on the dashboard, with preset buttons.

    The countdown runs here, on the server: it goes on when no dashboard is open, and ends once, on the
    **done** output. Start it from the widget's buttons or with a message.

    ### Inputs
    - `topic` `start` and `payload` seconds — starts a countdown (a number `payload` without `topic` does too).
    - `topic` `add` and `payload` seconds — adds time to the running countdown.
    - `topic` `pause`, `resume` or `stop` — pauses, resumes or stops it.

    ### Outputs
    1. **state** — after every change: `payload` `{status, left, duration}`, `status` being `running`,
       `paused`, `done` or `idle` and the times in seconds. `topic` is `timer`.
    2. **done** — when the countdown ends: `payload` is its duration in seconds, `topic` is `timer`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the timer appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Presets (min)** — the minutes of the widget's preset buttons, separated by commas. Default `1, 5, 10, 25`.

    ### Details
    - The widget's buttons do what the messages do. **OK**, shown when the countdown has ended, stops it.
    - A countdown lasts at most 24 hours. A start while one runs starts again with the new time.
    - The status shows the time left (blue), `paused` (yellow) or `done` (green).
    - The countdown stops when the flow is redeployed.
    """

    type = "ui-timer"
    label = "Timer"
    category = "dashboard"
    icon = "alarm-clock"
    outputs = 2
    output_labels = ["state", "done"]
    widget = "html:wirefly/timer"
    MAX_SECONDS = 24 * 3600

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        presets: str = Field(default="1, 5, 10, 25", title="Presets (min)")

        @field_validator("presets")
        @classmethod
        def _presets(cls, v: str) -> str:
            UiTimer.preset_minutes(v)
            return v

    @staticmethod
    def preset_minutes(text: str) -> list[float]:
        out: list[float] = []
        for part in (p.strip() for p in text.split(",")):
            if not part:
                continue
            try:
                n = float(part)
            except ValueError:
                raise ValueError(
                    f"preset {part!r}: minutes, such as 5 or 0.5"
                ) from None
            if not 0 < n <= 24 * 60:
                raise ValueError(f"preset {part!r}: between 0 and 1440 minutes")
            out.append(int(n) if n == int(n) else n)
        return out

    async def on_start(self) -> None:
        self._presets = self.preset_minutes(self.config.presets)
        self._state: dict[str, Any] = {"status": "idle"}
        self._task: asyncio.Task[Any] | None = None
        self._show()

    async def on_stop(self) -> None:
        self._cancel()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        topic, payload = msg.get("topic"), msg.get("payload")
        if (
            not topic
            and isinstance(payload, int | float)
            and not isinstance(payload, bool)
        ):
            topic = "start"
        await self._command(topic, payload, send)

    async def on_widget(self, value: Any, send: SendFn) -> None:
        if isinstance(value, dict):
            await self._command(value.get("topic"), value.get("payload"), send)

    # ---- the countdown

    def _seconds(self, value: Any, what: str) -> float:
        try:
            s = float(value)
        except (TypeError, ValueError):
            raise ValueError(
                f"{what}: payload {value!r} is not a number of seconds"
            ) from None
        if s != s or s < 0 or s > self.MAX_SECONDS:
            raise ValueError(f"{what}: {value!r} seconds, between 0 and 24 hours")
        return s

    async def _command(self, topic: Any, payload: Any, send: SendFn) -> None:
        st = self._state
        if topic == "start":
            s = self._seconds(payload, "start")
            self._begin(s, s)
        elif topic == "add":
            s = self._seconds(payload, "add")
            if st["status"] != "running":
                return
            left = min(self.MAX_SECONDS, self._left() + s)
            self._begin(left, st["duration"] + s)
        elif topic == "pause":
            if st["status"] != "running":
                return
            left = self._left()
            self._cancel()
            self._state = {"status": "paused", "left": left, "duration": st["duration"]}
        elif topic == "resume":
            if st["status"] != "paused":
                return
            self._begin(st["left"], st["duration"])
        elif topic == "stop":
            if st["status"] == "idle":
                return
            self._cancel()
            self._state = {"status": "idle"}
        else:
            raise ValueError(f"topic {topic!r}: start, add, pause, resume or stop")
        self._show()
        await send(self._state_msg(), 0)

    def _left(self) -> float:
        st = self._state
        if st["status"] == "running":
            return max(0.0, (st["end"] - _now_ms()) / 1000)
        return float(st.get("left", 0))

    def _begin(self, seconds: float, duration: float) -> None:
        self._cancel()
        self._state = {
            "status": "running",
            "end": _now_ms() + int(seconds * 1000),
            "duration": duration,
        }
        self._task = self.create_task(self._finish(seconds))

    def _cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _finish(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._task = None
        duration = self._state["duration"]
        self._state = {"status": "done", "duration": duration}
        self._show()
        await self.send(self._state_msg(), 0)
        await self.send({"topic": "timer", "payload": duration}, 1)

    def _state_msg(self) -> Msg:
        st = self._state
        payload: dict[str, Any] = {
            "status": st["status"],
            "left": round(self._left(), 3),
            "duration": st.get("duration", 0),
        }
        return {"topic": "timer", "payload": payload}

    def _show(self) -> None:
        self.ui.set({**self._state, "now": _now_ms(), "presets": self._presets})
        status = self._state["status"]
        if status == "running":
            self.status("blue", _fmt(self._left()))
        elif status == "paused":
            self.status("yellow", "paused")
        elif status == "done":
            self.status("green", "done")
        else:
            self.clear_status()


# ------------------------------------------------------------------ Calendar


class UiCalendar(Node):
    """A month calendar on the dashboard, showing your events and public holidays.

    Days with events have a dot; a click on a day shows its events and sends the day into the flow.

    ### Inputs
    - `payload` an object of dates — the events, replacing those shown: `{"2026-12-24": "Christmas Eve",
      "2026-12-31": ["Party", "Fireworks"]}`.
    - `topic` a date (`2026-12-24`) and `payload` a text or a list — the events of that day; an empty
      `payload` removes them.
    - `reset` true — removes every event.

    ### Outputs
    - **Output** — one message per day clicked: `payload` is the date (`YYYY-MM-DD`), `events` the list of its
      events, `topic` is `day`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the calendar appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Public holidays** — `none` (default) or the holidays of `France`, shown in colour with their name.
    - **Week starts on** — `monday` (default) or `sunday`.

    ### Details
    - Dates are written `YYYY-MM-DD`. A date in another form, or events that are not text, are an error:
      the message is dropped and a Catch node gets the error.
    - Month and day names are in the language of the browser showing the dashboard.
    - The events are kept in memory: they are lost when the flow is redeployed.
    """

    type = "ui-calendar"
    label = "Calendar"
    category = "dashboard"
    icon = "calendar-days"
    widget = "html:wirefly/calendar"
    MAX_EVENTS = 5000

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        holidays: Literal["none", "fr"] = Field(
            default="none",
            title="Public holidays",
            json_schema_extra={"enumLabels": ["None", "France"]},
        )
        week_start: Literal["monday", "sunday"] = Field(
            default="monday",
            title="Week starts on",
            json_schema_extra={"enumLabels": ["Monday", "Sunday"]},
        )

    async def on_start(self) -> None:
        self._events: dict[str, list[str]] = {}
        self._show()

    @staticmethod
    def _date(key: Any) -> str:
        if not isinstance(key, str) or not DATE_RE.match(key):
            raise ValueError(f"date {key!r}: write it YYYY-MM-DD, such as 2026-12-24")
        try:
            datetime.date.fromisoformat(key)
        except ValueError:
            raise ValueError(f"date {key!r}: no such day") from None
        return key

    @staticmethod
    def _list(date: str, value: Any) -> list[str]:
        if value is None or value == "":
            return []
        items = value if isinstance(value, list) else [value]
        if not all(
            isinstance(i, str | int | float) and not isinstance(i, bool) for i in items
        ):
            raise ValueError(f"events of {date}: a text or a list of texts")
        return [str(i) for i in items]

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        topic, payload = msg.get("topic"), msg.get("payload")
        if msg.get("reset") is True:
            self._events = {}
        elif isinstance(topic, str) and DATE_RE.match(topic):
            date = self._date(topic)
            events = self._list(date, payload)
            if events:
                self._events[date] = events
            else:
                self._events.pop(date, None)
        elif isinstance(payload, dict):
            new = {self._date(k): self._list(k, v) for k, v in payload.items()}
            self._events = {k: v for k, v in new.items() if v}
        else:
            raise ValueError(
                'payload: an object of dates such as {"2026-12-24": "Christmas Eve"}, or topic a date'
            )
        if sum(len(v) for v in self._events.values()) > self.MAX_EVENTS:
            raise ValueError(f"at most {self.MAX_EVENTS} events")
        self._show()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        day = value.get("payload") if isinstance(value, dict) else value
        if isinstance(day, str) and DATE_RE.match(day):
            await send(
                {
                    "topic": "day",
                    "payload": day,
                    "events": list(self._events.get(day, [])),
                }
            )

    def _show(self) -> None:
        self.ui.set(
            {
                "events": self._events,
                "holidays": self.config.holidays,
                "weekStart": self.config.week_start,
            }
        )
        n = sum(len(v) for v in self._events.values())
        if n:
            self.status("green", "1 event" if n == 1 else f"{n} events")
        else:
            self.clear_status()


# ------------------------------------------------------------------ Alerts


class UiAlerts(Node):
    """A list of alerts on the dashboard, to acknowledge one by one.

    Every message received adds an alert at the top of the list. On the widget, a click on an alert
    acknowledges it; **Acknowledge all** and **Clear** act on the whole list.

    ### Inputs
    - `payload` a text — an alert of level `msg.level` (`info` by default), from `msg.topic`.
    - `payload` `{level, text, source}` — an alert; `level` is `info`, `success`, `warning` or `error`.
    - The output of a **Catch** node (`msg.error`) — an `error` alert from the failing node.
    - `reset` true — removes every alert.

    ### Outputs
    - **Output** — one message per action on the widget: `topic` `ack` and `payload` the alert, `topic`
      `ack_all` and `payload` the number of alerts acknowledged, or `topic` `clear`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the alerts appear. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Alerts kept** — how many alerts the list keeps, the newest. Default 100.

    ### Details
    - Each alert has an `id`, its `level`, `text`, `source`, `time` (in ms) and `ack`.
    - Wire a Link in to the node to receive alerts from every tab, and a Catch node to see the errors.
    - The status shows the number of alerts to acknowledge: red when there are some, green otherwise.
    - The alerts are kept in memory: they are lost when the flow is redeployed.
    """

    type = "ui-alerts"
    label = "Alerts"
    category = "dashboard"
    icon = "bell-ring"
    widget = "html:wirefly/alerts"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        keep: int = Field(default=100, ge=1, le=1000, title="Alerts kept")

    async def on_start(self) -> None:
        self._alerts: list[dict[str, Any]] = []
        self._seq = 0
        self._show()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._alerts = []
            self._show()
            return
        topic, payload = msg.get("topic"), msg.get("payload")
        source: Any = topic if isinstance(topic, str) and topic else None
        err = msg.get("error")
        if isinstance(err, dict):
            src = err.get("source") if isinstance(err.get("source"), dict) else {}
            level, text = "error", err.get("message") or "Error"
            source = src.get("name") or src.get("type") or source
        elif isinstance(payload, dict):
            level = payload.get("level", "info")
            text = payload.get("text", payload.get("message"))
            source = payload.get("source") or source
            if text is None:
                raise ValueError(
                    'payload: an object with a \'text\', such as {"level": "warning", "text": "Door open"}'
                )
        else:
            if payload is None or payload == "":
                raise ValueError("payload: the text of the alert")
            level, text = msg.get("level", "info"), payload
        if level not in LEVELS:
            raise ValueError(f"level {level!r}: info, success, warning or error")
        self._seq += 1
        alert = {
            "id": self._seq,
            "level": level,
            "text": str(text),
            "source": None if source is None else str(source),
            "time": _now_ms(),
            "ack": False,
        }
        self._alerts = [alert, *self._alerts][: self.config.keep]
        self._show()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        if not isinstance(value, dict):
            return
        action = value.get("topic")
        if action == "ack":
            for a in self._alerts:
                if a["id"] == value.get("payload") and not a["ack"]:
                    a["ack"] = True
                    self._show()
                    await send({"topic": "ack", "payload": dict(a)})
        elif action == "ack_all":
            n = sum(1 for a in self._alerts if not a["ack"])
            for a in self._alerts:
                a["ack"] = True
            self._show()
            await send({"topic": "ack_all", "payload": n})
        elif action == "clear":
            self._alerts = []
            self._show()
            await send({"topic": "clear", "payload": None})

    def _show(self) -> None:
        self.ui.set({"alerts": [dict(a) for a in self._alerts]})
        n = sum(1 for a in self._alerts if not a["ack"])
        self.status(
            "red" if n else "green",
            f"{n} to acknowledge" if n else "nothing to acknowledge",
        )


# ------------------------------------------------------------------ Thermostat

MODES_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


def _number(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        raise ValueError(f"{what}: a number, got {v!r}")
    return float(v)


class UiThermostat(Node):
    """A thermostat dial on the dashboard: target and room temperatures, and the mode.

    The dial shows the target; **−** and **+** change it, the mode buttons change the mode. What is changed on
    the widget goes out, in the format of a HomeKit thermostat and of the LG air conditioner node: wire the
    output to the device, and the device's state back into this node.

    ### Inputs
    - `payload` a number — the room temperature.
    - `payload` `{current, target, mode}` — any of them; other keys are ignored, so a device's whole state
      can come in as it is.

    ### Outputs
    - **Output** — `{"target": 21.5}` when the target changes on the widget, `{"mode": "heat"}` when the mode
      changes; `topic` is the node's **Topic**.

    ### Configuration
    - **Dashboard page** — the dashboard page where the thermostat appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Minimum** / **Maximum** — the range of the target. Default 10 to 30.
    - **Step** — what one press of − or + changes. Default 0.5.
    - **Unit** — shown after the temperatures. Default `°C`.
    - **Modes** — the mode buttons, comma-separated. Default `off, heat, cool, auto`; empty for none.
    - **Topic** — `topic` of the messages sent.

    ### Details
    - A press changes the dial at once; the message goes out after half a second without a press, so five
      presses send one message.
    - A mode the device reports that is not in **Modes** (`fan`, `dry`…) is shown as it is.
    """

    type = "ui-thermostat"
    label = "Thermostat"
    category = "dashboard"
    icon = "thermometer"
    widget = "html:wirefly/thermostat"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        min: float = Field(default=10, title="Minimum")
        max: float = Field(default=30, title="Maximum")
        step: float = Field(default=0.5, gt=0, le=10, title="Step")
        unit: str = Field(default="°C", title="Unit", max_length=10)
        modes: str = Field(
            default="off, heat, cool, auto",
            title="Modes",
            hint="comma-separated; empty for none",
        )
        topic: str = Field(default="", title="Topic")

        @field_validator("modes")
        @classmethod
        def _modes(cls, v: str) -> str:
            for m in (x.strip() for x in v.split(",") if x.strip()):
                if not MODES_RE.match(m):
                    raise ValueError(f"mode {m!r}: lowercase letters, digits, - or _")
            return v

        @field_validator("max")
        @classmethod
        def _range(cls, v: float, info: Any) -> float:
            if v <= info.data.get("min", v - 1):
                raise ValueError("above the minimum")
            return v

    async def on_start(self) -> None:
        self._state: dict[str, Any] = {"current": None, "target": None, "mode": None}
        self._show()

    def _modes(self) -> list[str]:
        return [m.strip() for m in self.config.modes.split(",") if m.strip()]

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        p = msg.get("payload")
        if isinstance(p, dict):
            new = dict(self._state)
            if p.get("current") is not None:
                new["current"] = _number(p["current"], "current")
            if p.get("target") is not None:
                new["target"] = _number(p["target"], "target")
            if p.get("mode") is not None:
                if not isinstance(p["mode"], str):
                    raise ValueError(f"mode: a text such as 'heat', got {p['mode']!r}")
                new["mode"] = p["mode"]
            if new == self._state and not ({"current", "target", "mode"} & set(p)):
                raise ValueError("payload: an object with current, target or mode")
            self._state = new
        else:
            self._state["current"] = _number(p, "payload (the room temperature)")
        self._show()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        if not isinstance(value, dict):
            return
        c = self.config
        if value.get("topic") == "target":
            try:
                t = _number(value.get("payload"), "target")
            except ValueError:
                return
            t = round(min(c.max, max(c.min, t)) / c.step) * c.step
            t = round(t, 3)
            self._state["target"] = t
            self._show()
            await send({"topic": c.topic, "payload": {"target": t}})
        elif value.get("topic") == "mode" and value.get("payload") in self._modes():
            self._state["mode"] = value["payload"]
            self._show()
            await send({"topic": c.topic, "payload": {"mode": value["payload"]}})

    def _show(self) -> None:
        c = self.config
        self.ui.set(
            {
                **self._state,
                "min": c.min,
                "max": c.max,
                "step": c.step,
                "unit": c.unit,
                "modes": self._modes(),
            }
        )
        s = self._state
        if s["target"] is None and s["current"] is None:
            self.clear_status()
            return
        parts = [
            s["mode"] or "",
            f"→ {s['target']:g}{c.unit}" if s["target"] is not None else "",
        ]
        parts.append(
            f"room {s['current']:g}{c.unit}" if s["current"] is not None else ""
        )
        self.status(
            "grey" if s["mode"] == "off" else "green", " ".join(p for p in parts if p)
        )


# ------------------------------------------------------------------ Form

FIELD_TYPES = (
    "text",
    "number",
    "select",
    "date",
    "time",
    "datetime",
    "checkbox",
    "textarea",
    "password",
)
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_fields(text: str) -> list[dict[str, Any]]:
    """The fields of a form, one per line: `key | Label | type | options` (only the key is needed)."""
    fields: list[dict[str, Any]] = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        key = parts[0]
        if not KEY_RE.match(key):
            raise ValueError(f"line {n}: {key!r} is not a key (letters, digits, _)")
        if key in {f["key"] for f in fields}:
            raise ValueError(f"line {n}: {key!r} twice")
        kind = (parts[2] if len(parts) > 2 and parts[2] else "text").lower()
        if kind not in FIELD_TYPES:
            raise ValueError(f"line {n}: type {kind!r}: {', '.join(FIELD_TYPES)}")
        options = (
            [o.strip() for o in parts[3].split(",") if o.strip()]
            if len(parts) > 3
            else []
        )
        if kind == "select" and not options:
            raise ValueError(
                f"line {n}: a select needs its options: key | Label | select | a, b, c"
            )
        fields.append(
            {
                "key": key,
                "label": (parts[1] if len(parts) > 1 and parts[1] else key),
                "type": kind,
                "options": options,
            }
        )
    if not fields:
        raise ValueError("at least one field: key | Label | type | options")
    if len(fields) > 40:
        raise ValueError("at most 40 fields")
    return fields


class UiForm(Node):
    """A form on the dashboard: text, numbers, lists and dates, sent to the flow in one message.

    One line of **Fields** per field: `key | Label | type | options`. The type is `text` (default), `number`,
    `select` (its options comma-separated), `date`, `time`, `datetime`, `checkbox`, `textarea` or `password`.
    A form of one field is a simple input box.

    ### Inputs
    - `payload` `{key: value}` — fills these fields (prefill, or the values a device reports).
    - `reset` true — empties the form.

    ### Outputs
    - **Output** — when **Send** is pressed: `payload` = `{key: value}` for every field, `topic` the node's
      **Topic**. A number is a number (`null` when empty), a checkbox `true`/`false`, a date `2026-12-24`, a
      time `07:30`, a date and time `2026-12-24T07:30`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the form appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Fields** — one field per line, as above. Lines starting with `#` are ignored.
    - **Button** — the text of the send button. Default `Send`.
    - **Clear after sending** — empties the form once sent. Off by default.
    - **Topic** — `topic` of the messages sent.

    ### Details
    - Every field may be left empty: check the values in the flow (a Switch, a Function) before using them.
    - The values typed are only in the browser until **Send**; values sent or set by a message are shown on
      every screen.
    """

    type = "ui-form"
    label = "Form"
    category = "dashboard"
    icon = "text-cursor-input"
    widget = "html:wirefly/form"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        fields: str = Field(
            default="name | Name\nwhen | When | datetime",
            title="Fields",
            hint="key | Label | type | options, one per line",
            json_schema_extra={"format": "textarea"},
        )
        button: str = Field(default="Send", title="Button", max_length=40)
        clear: bool = Field(default=False, title="Clear after sending")
        topic: str = Field(default="", title="Topic")

        @field_validator("fields")
        @classmethod
        def _fields(cls, v: str) -> str:
            parse_fields(v)
            return v

    async def on_start(self) -> None:
        self._fields = parse_fields(self.config.fields)
        self._values: dict[str, Any] = {}
        self._seq = 0
        self._show()

    def _value(self, f: dict[str, Any], v: Any) -> Any:
        """A value of field f, as the output gives it; ValueError when it cannot be one."""
        kind, key = f["type"], f["key"]
        if v is None or v == "":
            return False if kind == "checkbox" else None
        if kind == "number":
            if isinstance(v, str):
                try:
                    v = float(v)
                except ValueError:
                    raise ValueError(f"{key}: a number, got {v!r}") from None
            n = _number(v, key)
            return int(n) if n.is_integer() and abs(n) < 2**53 else n
        if kind == "checkbox":
            if not isinstance(v, bool):
                raise ValueError(f"{key}: true or false, got {v!r}")
            return v
        if isinstance(v, dict | list | bytes):
            raise ValueError(f"{key}: a text, got {type(v).__name__}")
        v = str(v)
        if kind == "select" and v not in f["options"]:
            raise ValueError(f"{key}: one of {', '.join(f['options'])}, got {v!r}")
        return v

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._values = {}
            self._show()
            return
        p = msg.get("payload")
        if not isinstance(p, dict):
            raise ValueError(
                'payload: an object of field values, such as {"name": "Ada"}'
            )
        by_key = {f["key"]: f for f in self._fields}
        unknown = set(p) - set(by_key)
        if unknown:
            raise ValueError(f"no field {min(unknown)!r} in this form")
        self._values = {
            **self._values,
            **{k: self._value(by_key[k], v) for k, v in p.items()},
        }
        self._show()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        if (
            not isinstance(value, dict)
            or value.get("topic") != "submit"
            or not isinstance(value.get("payload"), dict)
        ):
            return
        got = value["payload"]
        try:
            out = {f["key"]: self._value(f, got.get(f["key"])) for f in self._fields}
        except ValueError as exc:
            self.status("red", str(exc)[:120])
            return
        self._values = {} if self.config.clear else out
        self._show()
        self.status("green", f"sent {time.strftime('%H:%M:%S')}")
        await send({"topic": self.config.topic, "payload": out})

    def _show(self) -> None:
        self._seq += 1  # the browser replaces what is typed only when this changes
        self.ui.set(
            {
                "fields": self._fields,
                "values": self._values,
                "button": self.config.button,
                "seq": self._seq,
            }
        )


# ------------------------------------------------------------------ Heatmap


def _today() -> str:
    return datetime.date.today().isoformat()


class UiHeatmap(Node):
    """A calendar heatmap on the dashboard: one square per day, darker for a bigger value.

    Each number received counts for today; **Aggregate** says how the numbers of a day make its value (their
    sum, the largest, the last…). Energy produced per day, steps, commits, coffees.

    ### Inputs
    - `payload` a number — counts for today (the server's date).
    - `topic` a date (`2026-12-24`) and `payload` a number — sets that day's value.
    - `payload` `{"2026-12-24": 4, ...}` — sets these days (a history from a database, for instance).
    - `reset` true — removes every value.

    ### Outputs
    - **Output** — a click on a day: `topic` `day`, `payload` the date, `value` its value (`null` if none).

    ### Configuration
    - **Dashboard page** — the dashboard page where the heatmap appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Aggregate** — `sum` (default), `max`, `min`, `last`, `avg` or `count` (messages per day).
    - **Days** — how many days the map shows and keeps, up to today. Default 365.
    - **Unit** — shown after the values. Empty by default.
    - **Keep after restart** — saves the values in the project's data folder. On by default.

    ### Details
    - The colours go from the lightest to the darkest between the smallest and the largest value shown.
    - Days older than **Days**, and days after today, are dropped.
    """

    type = "ui-heatmap"
    label = "Heatmap"
    category = "dashboard"
    icon = "grid-3x3"
    widget = "html:wirefly/heatmap"
    SAVE_EVERY = 5.0

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        aggregate: Literal["sum", "max", "min", "last", "avg", "count"] = Field(
            default="sum", title="Aggregate"
        )
        days: int = Field(default=365, ge=7, le=1100, title="Days")
        unit: str = Field(default="", title="Unit", max_length=12)
        persist: bool = Field(default=True, title="Keep after restart")

    async def on_start(self) -> None:
        self._days: dict[str, list[float]] = {}  # date -> [value, count]
        self._saving: asyncio.Task[None] | None = None
        if self.config.persist:
            self._restore()
        self._show()

    async def on_stop(self) -> None:
        if self._saving is not None:
            self._saving.cancel()
            self._saving = None
            self._save_now()

    def _add(self, day: str, v: float) -> None:
        agg = self.config.aggregate
        old = self._days.get(day)
        if old is None:
            self._days[day] = [1.0 if agg == "count" else v, 1]
            return
        value, n = old
        if agg == "sum":
            value += v
        elif agg == "max":
            value = max(value, v)
        elif agg == "min":
            value = min(value, v)
        elif agg == "last":
            value = v
        elif agg == "avg":
            value = (value * n + v) / (n + 1)
        else:
            value += 1
        self._days[day] = [value, n + 1]

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._days = {}
            self._changed()
            return
        p, topic = msg.get("payload"), msg.get("topic")
        if isinstance(p, dict):
            new = {UiCalendar._date(k): _number(v, k) for k, v in p.items()}
            for day, v in new.items():
                self._days[day] = [v, 1]
        elif isinstance(topic, str) and DATE_RE.match(topic):
            self._days[UiCalendar._date(topic)] = [_number(p, "payload"), 1]
        else:
            self._add(
                _today(),
                1.0
                if self.config.aggregate == "count" and p is None
                else _number(p, "payload"),
            )
        self._changed()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        day = value.get("payload") if isinstance(value, dict) else value
        if isinstance(day, str) and DATE_RE.match(day):
            v = self._days.get(day)
            await send({"topic": "day", "payload": day, "value": v[0] if v else None})

    def _changed(self) -> None:
        first = (
            datetime.date.today() - datetime.timedelta(days=self.config.days - 1)
        ).isoformat()
        today = _today()
        self._days = {d: v for d, v in self._days.items() if first <= d <= today}
        self._show()
        if self.config.persist and self._saving is None:
            self._saving = self.create_task(self._save_later())

    def _show(self) -> None:
        c = self.config
        self.ui.set(
            {
                "days": {d: round(v[0], 6) for d, v in sorted(self._days.items())},
                "span": c.days,
                "unit": c.unit,
                "today": _today(),
            }
        )
        today = self._days.get(_today())
        if today:
            self.status(
                "green", f"today {today[0]:g}{(' ' + c.unit) if c.unit else ''}"
            )
        else:
            self.clear_status()

    # ---- keep after restart: data_dir("heatmaps")/<node id>.json = {"days": {date: [value, count]}}

    def _file(self) -> Path:
        return self.data_dir("heatmaps") / f"{self.id}.json"

    def _restore(self) -> None:
        path = self._file()
        if not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))["days"]
            self._days = {
                UiCalendar._date(d): [float(v[0]), int(v[1])] for d, v in saved.items()
            }
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            self.log.warning(
                "heatmap data in %s not read, the heatmap starts empty: %s", path, exc
            )
            self._days = {}

    async def _save_later(self) -> None:
        await asyncio.sleep(self.SAVE_EVERY)
        self._saving = None
        self._save_now()

    def _save_now(self) -> None:
        try:
            write_file(self._file(), json.dumps({"days": self._days}))
        except (OSError, ValueError) as exc:
            self.log.warning("heatmap data not saved: %s", exc)


# ------------------------------------------------------------------ Status

UP_WORDS = {"up", "ok", "on", "online", "alive", "true", "running", "healthy", "open"}
DOWN_WORDS = {
    "down",
    "ko",
    "off",
    "offline",
    "dead",
    "false",
    "stopped",
    "error",
    "unhealthy",
    "closed",
    "fail",
    "failed",
}
DAY_MS = 24 * 3600 * 1000


def up_of(msg: Msg) -> tuple[bool, str | None]:
    """Is it up, and a detail to show (12 ms), from a message: msg.ok (Ping), or the payload."""
    p = msg.get("payload")
    if isinstance(msg.get("ok"), bool):
        return msg["ok"], f"{p:g} ms" if msg["ok"] and isinstance(
            p, int | float
        ) and not isinstance(p, bool) else None
    if isinstance(p, bool):
        return p, None
    if isinstance(p, int | float) and math.isfinite(p):
        return True, f"{p:g}"
    if isinstance(p, str) and p.strip().lower() in UP_WORDS | DOWN_WORDS:
        return p.strip().lower() in UP_WORDS, None
    raise ValueError(
        f"payload {p!r}: true/false, up/down, online/offline, a number (up), or msg.ok from a Ping"
    )


class UiStatus(Node):
    """Status lights on the dashboard: one line per device, green when up, red when down.

    Each message gives the state of one item, named by `msg.host` (a **Ping**) or `msg.topic`. The line shows
    for how long it has been in that state and how much of the last 24 hours it was up.

    ### Inputs
    - `msg.ok` `true`/`false` — a Ping's outputs (both of them): up or down, the round trip as detail.
    - `payload` `true`/`false`, `up`/`down`, `online`/`offline`, `on`/`off`, `ok`/`error`… — the state.
    - `payload` a number — up, the number shown as detail (a response time, a temperature).
    - `reset` true — forgets every item.

    ### Outputs
    - **Output** — one message per change of state: `topic` the item, `payload` `up` or `down`, `since` the
      time (ms) it was in the previous state.

    ### Configuration
    - **Dashboard page** — the dashboard page where the lights appear. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Silent after (s)** — an item heard from for longer is shown grey, as unknown. 0 (default): never.
      Set it a little above the Ping's interval to see a watcher that stopped.

    ### Details
    - Items keep the order they first came in. The uptime counts from the first message of each item.
    - The node's status shows how many items are down.
    - The states are kept in memory: they are lost when the flow is redeployed.
    """

    type = "ui-status"
    label = "Status"
    category = "dashboard"
    icon = "activity"
    widget = "html:wirefly/status"
    MAX_ITEMS = 200

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        silent: float = Field(default=0, ge=0, le=7 * 86400, title="Silent after (s)")

    async def on_start(self) -> None:
        # name -> {"up", "since", "last", "detail", "first", "changes": [[t, up], ...] of the last 24 h}
        self._items: dict[str, dict[str, Any]] = {}
        self._show()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._items = {}
            self._show()
            return
        up, detail = up_of(msg)
        name = msg.get("host") or msg.get("topic") or "status"
        name = str(name)[:80]
        now = _now_ms()
        item = self._items.get(name)
        if item is None:
            if len(self._items) >= self.MAX_ITEMS:
                raise ValueError(
                    f"at most {self.MAX_ITEMS} items: send reset, or use fewer names"
                )
            item = self._items[name] = {
                "up": up,
                "since": now,
                "first": now,
                "changes": [[now, up]],
            }
        elif item["up"] != up:
            before = item["since"]
            item.update(up=up, since=now)
            item["changes"].append([now, up])
            await send(
                {"topic": name, "payload": "up" if up else "down", "since": before}
            )
        item["last"], item["detail"] = now, detail
        self._show()

    @staticmethod
    def uptime(item: dict[str, Any], now: int) -> float:
        """The share (0-100) of the last 24 hours (or since the first message) the item was up."""
        start = max(item["first"], now - DAY_MS)
        changes = item["changes"]
        # keep the last change before the window: it says the state at its start
        while len(changes) > 1 and changes[1][0] <= start:
            changes.pop(0)
        total = now - start
        if total <= 0:
            return 100.0 if item["up"] else 0.0
        up_ms = 0
        for i, (t, up) in enumerate(changes):
            end = changes[i + 1][0] if i + 1 < len(changes) else now
            if up:
                up_ms += max(0, end - max(t, start))
        return round(100 * up_ms / total, 2)

    def _show(self) -> None:
        now = _now_ms()
        items = [
            {
                "name": k,
                "up": v["up"],
                "since": v["since"],
                "last": v["last"],
                "detail": v["detail"],
                "uptime": self.uptime(v, now),
            }
            for k, v in self._items.items()
        ]
        self.ui.set({"items": items, "silent": self.config.silent, "now": now})
        down = [i["name"] for i in items if not i["up"]]
        if not items:
            self.clear_status()
        elif down:
            self.status("red", f"{len(down)} down: {', '.join(down)}"[:120])
        else:
            self.status("green", f"{len(items)} up")


# ------------------------------------------------------------------ Image

IMAGE_TYPES = {
    b"\xff\xd8\xff": "image/jpeg",
    b"\x89PNG": "image/png",
    b"GIF8": "image/gif",
    b"RIFF": "image/webp",
}
MAX_IMAGE = 8 * 1024 * 1024


def image_type(data: bytes) -> str | None:
    for magic, kind in IMAGE_TYPES.items():
        if data.startswith(magic) and (kind != "image/webp" or data[8:12] == b"WEBP"):
            return kind
    if data.lstrip()[:5].lower() in (b"<svg ", b"<?xml"):
        return "image/svg+xml"
    return None


def jpeg_frames(buf: bytearray) -> list[bytes]:
    """Takes the whole JPEG frames out of an MJPEG stream's buffer (what follows stays in it)."""
    # shortcut: cuts at the first end-of-image marker; a frame with an embedded JPEG thumbnail would be cut
    # short (MJPEG cameras send none), parse the multipart headers if one ever does
    frames = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            del buf[: max(0, len(buf) - 1)]
            return frames
        end = buf.find(b"\xff\xd9", start + 2)
        if end < 0:
            del buf[:start]
            return frames
        frames.append(bytes(buf[start : end + 2]))
        del buf[: end + 2]


class UiImage(Node):
    """An image on the dashboard: a camera snapshot, refreshed, or a picture from the flow.

    With a **URL**, the node fetches it every **Refresh** seconds; an MJPEG stream (a `multipart/x-mixed-replace`
    answer) is read continuously and its newest frame shown every **Refresh** seconds. Without a URL, the
    images come from the flow: a camera node, a File in node, an HTTP request.

    ### Inputs
    - `payload` bytes — a JPEG, PNG, GIF, WebP or SVG image: shown.
    - Anything else — with a **URL**: fetches the snapshot now.

    ### Configuration
    - **Dashboard page** — the dashboard page where the image appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **URL** — the snapshot or MJPEG address of the camera, `http://user:password@camera/snapshot.jpg`
      included. Empty: only the images received.
    - **Refresh (s)** — seconds between two snapshots, or between two frames shown of a stream. Default 5.
    - **Fit** — `contain` (the whole image, default) or `cover` (fills the card, cut at the edges).

    ### Details
    - The image goes from Wirefly to the browser, never from the camera to the browser: a camera of the
      local network shows on a dashboard opened from outside, and its password stays in Wirefly.
    - The status shows when the last image came. A camera that does not answer turns it red, and the widget
      keeps the last image.
    - Images over 8 MB are refused.
    """

    type = "ui-image"
    outputs = 0
    label = "Image"
    category = "dashboard"
    icon = "camera"
    widget = "image"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        url: str = Field(
            default="",
            title="URL",
            hint="snapshot or MJPEG; empty: images from the flow",
        )
        refresh: float = Field(default=5, ge=0.2, le=3600, title="Refresh (s)")
        fit: Literal["contain", "cover"] = Field(default="contain", title="Fit")

        @field_validator("url")
        @classmethod
        def _url(cls, v: str) -> str:
            v = v.strip()
            if v and not v.startswith(("http://", "https://")):
                raise ValueError("an http:// or https:// address")
            return v

    async def on_start(self) -> None:
        self.image: tuple[bytes, str] | None = None
        self._version = 0
        self._shown = 0.0
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(10, read=30), follow_redirects=True
        )
        self._show(None)
        if self.config.url:
            self.create_task(self._watch())

    async def on_stop(self) -> None:
        await self._http.aclose()

    def _set(self, data: bytes) -> None:
        if len(data) > MAX_IMAGE:
            raise ValueError(f"image of {len(data)} bytes: at most {MAX_IMAGE}")
        kind = image_type(data)
        if kind is None:
            raise ValueError("not an image: JPEG, PNG, GIF, WebP or SVG")
        self.image = (data, kind)
        self._version += 1
        self._shown = time.monotonic()
        self._show(None)

    def _show(self, error: str | None) -> None:
        self.ui.set(
            {
                "v": self._version,
                "fit": self.config.fit,
                "at": _now_ms() if self.image else None,
                "error": error,
            }
        )
        if error:
            self.status("red", error[:120])
        elif self.image:
            self.status(
                "green", f"{self.image[1].split('/')[1]} · {time.strftime('%H:%M:%S')}"
            )

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        p = msg.get("payload")
        if isinstance(p, bytes | bytearray | memoryview):
            self._set(bytes(p))
        elif self.config.url:
            await self._snapshot()
        else:
            raise ValueError("payload: an image (bytes), or set a URL to fetch")

    async def _snapshot(self) -> None:
        r = await self._http.get(self.config.url)
        if r.status_code >= 400:
            raise ConnectionError(f"{self.config.url}: HTTP {r.status_code}")
        self._set(r.content)

    async def _watch(self) -> None:
        while True:
            try:
                async with self._http.stream("GET", self.config.url) as r:
                    if r.status_code >= 400:
                        raise ConnectionError(f"HTTP {r.status_code}")
                    if r.headers.get("content-type", "").startswith("multipart/"):
                        await self._stream(r)
                    else:
                        self._set(await r.aread())
            except (httpx.HTTPError, ConnectionError, ValueError) as exc:
                self._show(f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(self.config.refresh)

    async def _stream(self, r: httpx.Response) -> None:
        buf = bytearray()
        async for chunk in r.aiter_bytes():
            buf += chunk
            if len(buf) > MAX_IMAGE:
                raise ValueError("no whole JPEG frame in 8 MB of stream")
            frames = jpeg_frames(buf)
            if frames and time.monotonic() - self._shown >= self.config.refresh:
                self._set(frames[-1])


# --------------------------------------------------------------------- File


EXTENSION_RE = re.compile(r"\.[a-z0-9]+(\.[a-z0-9]+)*")
MEDIA_TYPE_RE = re.compile(r"[a-z]+/(\*|[a-z0-9][a-z0-9.+-]*)")


def parse_accept(text: str) -> list[str]:
    """`.csv, TXT image/*` → [".csv", ".txt", "image/*"]; ValueError on what is neither an extension nor a type."""
    found = []
    for part in text.lower().replace(",", " ").split():
        if MEDIA_TYPE_RE.fullmatch(part):
            found.append(part)
            continue
        ext = "." + part.removeprefix("*").removeprefix(".")
        if not EXTENSION_RE.fullmatch(ext):
            raise ValueError(f"{part!r} is neither a file extension, such as .csv, nor a type, such as image/*")
        found.append(ext)
    return found


def file_name(name: str) -> str:
    """The name alone, whatever the browser says: a flow may write a file under it."""
    base = re.split(r"[/\\]", name)[-1]
    base = "".join(c for c in base if c.isprintable()).strip()[-200:]
    return "file" if base in ("", ".", "..") else base


class UiFile(Node):
    """Sends a file from the dashboard to the flow: dropped on the widget, or picked on a phone.

    ### Outputs
    - **Output** — one message per file: `payload` is its content (bytes), `filename` its name, `type` its
      media type as the browser gives it (`text/csv`; `application/octet-stream` when it does not know), and
      `topic` the node's **Topic**.

    ### Configuration
    - **Dashboard page** — the dashboard page where the widget appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Accepted files** — extensions and types, separated by commas: `.csv, .txt`, `image/*`, `application/pdf`.
      Empty (default): every file.
    - **Largest file (MB)** — a larger file is refused. Default 10, at most 100.
    - **Files at once** — how many files can be dropped or picked together. Default 1, at most 100. With more,
      nothing is sent.
    - **Topic** — `topic` of the messages sent.

    ### Details
    - Several files are sent one after the other, a message each.
    - The file stays in memory: nothing is written on the server's disk. To keep it, wire a File out node.
    - `payload` is bytes, even for a text file. In a Function node, `msg["payload"].decode()` gives the text.
    - The extension and the type are what the browser says: a flow that opens the file must expect any content.
    - **Files at once** is kept by the widget: it does not limit how many files are sent in a day.
    - Accounts that may only look at the dashboard cannot send files.
    - Status: green `report.csv · 12.3 kB`, the last file received.
    - A proxy in front of Wirefly may have its own, smaller limit.
    """

    type = "ui-file"
    label = "File"
    category = "dashboard"
    icon = "file-up"
    widget = "file"
    inputs = 0

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        accept: str = Field(default="", title="Accepted files", hint="such as .csv, image/*; empty for all", max_length=500)
        max_mb: int = Field(default=10, ge=1, le=100, title="Largest file (MB)")
        max_files: int = Field(default=1, ge=1, le=100, title="Files at once")
        topic: str = Field(default="", title="Topic")

        @field_validator("accept")
        @classmethod
        def _accept(cls, v: str) -> str:
            parse_accept(v)
            return v

    @property
    def max_bytes(self) -> int:
        return self.config.max_mb * 1_000_000

    def takes(self, name: str, media_type: str) -> bool:
        name, kind = name.lower(), media_type.split(";")[0].strip().lower()
        wanted = parse_accept(self.config.accept)
        return not wanted or any(
            name.endswith(w) if w.startswith(".") else kind.startswith(w[:-1]) if w.endswith("/*") else kind == w
            for w in wanted
        )

    async def on_file(self, name: str, media_type: str, content: bytes) -> None:
        """A whole file came in, its name and size already checked (server.py)."""
        size = len(content)
        shown = f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{size / 1e3:.1f} kB"
        self.status("green", f"{name[:80]} · {shown}")
        await self.send({"topic": self.config.topic, "payload": content, "filename": name, "type": media_type})


NODES = [
    UiClock,
    UiTimer,
    UiCalendar,
    UiAlerts,
    UiThermostat,
    UiForm,
    UiHeatmap,
    UiStatus,
    UiImage,
    UiFile,
]
