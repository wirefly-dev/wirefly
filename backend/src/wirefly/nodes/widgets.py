"""Ready-made dashboard widgets: Clock, Timer, Calendar and Alerts.

Each node shows one of Wirefly's own HTML widgets (`assets/widgets/<name>.html`, named
`wirefly/<name>`) and keeps what it shows in its widget value, as the other dashboard nodes do; the
widget's buttons come back through `on_widget`.
"""

from __future__ import annotations

import asyncio
import datetime
import re
import time
from typing import Any, Literal

from pydantic import field_validator

from ..node import Field, Msg, Node, SendFn
from .dashboard import page_field

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LEVELS = ("info", "success", "warning", "error")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt(seconds: float) -> str:
    s = max(0, int(seconds + 0.999))  # round up, as the widget does: 0:00 only at the very end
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
            default="analog", title="Display", json_schema_extra={"enumLabels": ["Hands", "Digits"]}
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
                raise ValueError(f"preset {part!r}: minutes, such as 5 or 0.5") from None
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
        if not topic and isinstance(payload, int | float) and not isinstance(payload, bool):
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
            raise ValueError(f"{what}: payload {value!r} is not a number of seconds") from None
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
        self._state = {"status": "running", "end": _now_ms() + int(seconds * 1000), "duration": duration}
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
        payload: dict[str, Any] = {"status": st["status"], "left": round(self._left(), 3), "duration": st.get("duration", 0)}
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
            default="none", title="Public holidays", json_schema_extra={"enumLabels": ["None", "France"]}
        )
        week_start: Literal["monday", "sunday"] = Field(
            default="monday", title="Week starts on", json_schema_extra={"enumLabels": ["Monday", "Sunday"]}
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
        if not all(isinstance(i, str | int | float) and not isinstance(i, bool) for i in items):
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
            raise ValueError("payload: an object of dates such as {\"2026-12-24\": \"Christmas Eve\"}, or topic a date")
        if sum(len(v) for v in self._events.values()) > self.MAX_EVENTS:
            raise ValueError(f"at most {self.MAX_EVENTS} events")
        self._show()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        day = value.get("payload") if isinstance(value, dict) else value
        if isinstance(day, str) and DATE_RE.match(day):
            await send({"topic": "day", "payload": day, "events": list(self._events.get(day, []))})

    def _show(self) -> None:
        self.ui.set({"events": self._events, "holidays": self.config.holidays, "weekStart": self.config.week_start})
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
                raise ValueError("payload: an object with a 'text', such as {\"level\": \"warning\", \"text\": \"Door open\"}")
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
        self.status("red" if n else "green", f"{n} to acknowledge" if n else "nothing to acknowledge")


NODES = [UiClock, UiTimer, UiCalendar, UiAlerts]
