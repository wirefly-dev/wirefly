"""Dashboard nodes: each one owns a widget on the dashboard.

`self.ui.set(value)` pushes a value to every connected dashboard;
`on_widget(value, send)` receives user interactions.
"""

from __future__ import annotations

import asyncio
import colorsys
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Literal

import jinja2
from pydantic import field_validator

from ..charts.kinds import KINDS
from ..charts.shapes import SHAPES, ChartOpts, NotANumber
from ..node import Field, Msg, Node, SendFn, StatusColor, show_if, show_if_any
from ..project import write_file
from .common import parse_value


def page_field() -> Any:
    """Dashboard page selector (the editor lists the project's pages)."""
    return Field(default="Home", title="Dashboard page", json_schema_extra={"format": "dashboard-page"})


def _num(value: Any) -> float | None:
    """A finite number (NaN/Infinity are not valid JSON for the dashboard), or None."""
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _is_on(value: Any, on_payload: str) -> bool:
    """Interpret a switch value coming from a message or from the widget."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value != 0
    if isinstance(value, str):
        v = value.strip().lower()
        return v == on_payload.strip().lower() or v in ("true", "1")
    return False


class UiButton(Node):
    """A dashboard button that emits a message when pressed.

    Shows a button on a dashboard page. Each press sends one message into the flow. Messages received
    on its input are passed on unchanged.

    ### Inputs
    - Any message. It is passed on unchanged; the button does not display it.

    ### Outputs
    - **Output** — one message per press: `payload` is the **Payload** setting, `topic` is the **Label**.

    ### Configuration
    - **Dashboard page** — the dashboard page where the button appears. Default `Home`.
    - **Label** — text shown on the button, also used as the `topic` of its messages. Default `Press me`.
    - **Payload** — the value sent on each press. Valid JSON is parsed (`1`, `true`, `{"cmd": "on"}`), other
      text is sent as text, and `timestamp` sends the current time in milliseconds. Default `toggle`.
    - **Color** — color of the button. Default `#3b7bff`.

    ### Details
    - A press sends the message at once; no status is shown.
    - Example: **Label** `Lights` and **Payload** `{"on": true}` send `payload` `{"on": true}` and `topic` `Lights` on each press.
    """

    type = "ui-button"
    label = "Button"
    category = "dashboard"
    icon = "mouse-pointer-click"
    widget = "button"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Press me", title="Label")
        payload: str = Field(default="toggle", title="Payload", json_schema_extra={"format": "value"})
        color: str = Field(default="#3b7bff", title="Color", json_schema_extra={"format": "color"})

    async def on_widget(self, value: Any, send: SendFn) -> None:
        await send(self.new_message(parse_value(self.config.payload), self.config.label))


class UiSwitch(Node):
    """An on/off toggle on the dashboard.

    Shows a switch on a dashboard page. Flipping it sends the **On payload** or **Off payload**. An incoming
    message sets the switch to its state.

    ### Inputs
    - `payload` — sets the switch. It is on when the payload is exactly **On payload**, `true`, `1`, or a
      non-zero number; anything else turns it off. The message is passed on unchanged.

    ### Outputs
    - **Output** — one message each time the user flips the switch: `payload` is **On payload** or
      **Off payload**, `topic` is the **Label**. Incoming messages are also passed on here, unchanged.

    ### Configuration
    - **Dashboard page** — the dashboard page where the switch appears. Default `Home`.
    - **Label** — text shown next to the switch, also used as the `topic` of its messages. Default `Lights`.
    - **On payload** — payload sent when the switch is turned on, and the text that means "on" in incoming
      messages. Default `ON`.
    - **Off payload** — payload sent when the switch is turned off. Default `OFF`.

    ### Details
    - The switch starts off when the flow is deployed.
    - Incoming text is "on" when it equals **On payload** or is `true` / `1` — in any case, so `on`, `On`
      and `ON` all turn the switch on with the default **On payload** `ON`.
    - Example: **On payload** `ON` and **Off payload** `OFF`: each flip sends `payload` `"ON"` or `"OFF"`.
    """

    type = "ui-switch"
    label = "Switch"
    category = "dashboard"
    icon = "toggle-right"
    widget = "switch"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Lights", title="Label")
        on: str = Field(default="ON", title="On payload", json_schema_extra={"format": "value"})
        off: str = Field(default="OFF", title="Off payload", json_schema_extra={"format": "value"})

    async def on_start(self) -> None:
        self.ui.set(False)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        # an incoming message sets the state (and passes through)
        state = _is_on(msg.get("payload"), self.config.on)
        self.ui.set(state)
        await send(msg)

    async def on_widget(self, value: Any, send: SendFn) -> None:
        state = _is_on(value, self.config.on)
        self.ui.set(state)
        payload = self.config.on if state else self.config.off
        await send(self.new_message(parse_value(payload), self.config.label))


class UiSlider(Node):
    """A slider that emits numeric values.

    Shows a slider on a dashboard page. Moving it sends its value, and an incoming number moves it.

    ### Inputs
    - `payload` — a number, or numeric text: moves the slider to that value. Other values do not move the
      slider. The message is passed on unchanged.

    ### Outputs
    - **Output** — one message each time the slider is moved: `payload` is the number (a float, e.g. `42.0`),
      `topic` is the **Label**. Incoming messages are also passed on here, unchanged.

    ### Configuration
    - **Dashboard page** — the dashboard page where the slider appears. Default `Home`.
    - **Label** — text shown on the slider, also used as the `topic` of its messages. Default `Brightness`.
    - **Min** — lowest value of the slider. Default 0.
    - **Max** — highest value of the slider. Default 100.
    - **Step** — increment of the slider. Default 1.

    ### Details
    - The slider starts at **Min** when the flow is deployed.
    - The node does not limit incoming values to **Min** – **Max**.
    """

    type = "ui-slider"
    label = "Slider"
    category = "dashboard"
    icon = "sliders-horizontal"
    widget = "slider"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Brightness", title="Label")
        min: float = Field(default=0, title="Min")
        max: float = Field(default=100, title="Max")
        step: float = Field(default=1, title="Step")

    async def on_start(self) -> None:
        self.ui.set(self.config.min)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        v = _num(msg.get("payload"))
        if v is not None:
            self.ui.set(v)
        await send(msg)

    async def on_widget(self, value: Any, send: SendFn) -> None:
        v = _num(value)
        if v is None:
            return
        self.ui.set(v)
        await send(self.new_message(v, self.config.label))


class UiText(Node):
    """Displays a value as text.

    Shows the message as text on a dashboard page, formatted with a template. The text is refreshed
    each time a message arrives.

    ### Inputs
    - Any message. The **Format** template is rendered with the message properties, such as `{{ payload }}`
      or `{{ topic }}`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the text appears. Default `Home`.
    - **Label** — caption shown above the text. Default `Status`.
    - **Format** — the Jinja2 template of the displayed text. Default `{{ payload }}`, e.g. `Temp: {{ payload }} °C`.
    - **Render as** — `text` (default): one line, large and centered. `markdown`: Markdown (GitHub flavor,
      a line break is kept), left-aligned and scrolling when longer than the card. `html`: the same, from HTML.

    ### Details
    - This node has no output.
    - A property that does not exist shows as empty text.
    - Round a number with `{{ payload | round(1) }}`; show an object as JSON with `{{ payload | tojson }}`.
    - A syntax error in **Format** stops the node at deploy time (red status).
    - Markdown and HTML are sanitized in the browser, whatever the message holds: scripts, event handlers
      (`onclick`…), forms, frames and `<style>` are removed. Inline `style` attributes stay, kept inside the
      card. Links open in a new tab. Images load from wherever they point.
    - The template is not escaped: in `markdown` or `html`, a value with `*`, `<` or `|` changes the
      formatting. Escape a value with `{{ payload | e }}` in `html`.
    - Example (**Render as** `markdown`): `**{{ payload.name }}**  ·  {{ payload.size }} Go` shows the name in bold.
    """

    type = "ui-text"
    label = "Text"
    category = "dashboard"
    icon = "type"
    outputs = 0
    widget = "text"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Status", title="Label")
        format: str = Field(default="{{ payload }}", title="Format", json_schema_extra={"format": "template"})
        render: Literal["text", "markdown", "html"] = Field(
            default="text",
            title="Render as",
            description="Markdown and HTML are sanitized: no scripts, forms or frames.",
        )

    async def on_start(self) -> None:
        self._tpl = jinja2.Environment(autoescape=False, undefined=jinja2.ChainableUndefined).from_string(self.config.format)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        self.ui.set(self._tpl.render(msg))  # a mapping: any key is fine, even `self`


# The 17 CSS 2.1 color names a Light accepts, as #rrggbb (the RGB is needed for its status color).
CSS_COLORS: dict[str, str] = {
    "black": "#000000",
    "silver": "#c0c0c0",
    "gray": "#808080",
    "white": "#ffffff",
    "maroon": "#800000",
    "red": "#ff0000",
    "purple": "#800080",
    "fuchsia": "#ff00ff",
    "green": "#008000",
    "lime": "#00ff00",
    "olive": "#808000",
    "yellow": "#ffff00",
    "navy": "#000080",
    "blue": "#0000ff",
    "teal": "#008080",
    "aqua": "#00ffff",
    "orange": "#ffa500",
}
_HEX_COLOR = re.compile(r"#[0-9a-f]{3}|#[0-9a-f]{6}")  # on a lower-cased value
_HEX6 = r"#[0-9a-fA-F]{6}"


def _hue_status(color: str) -> StatusColor:
    """Status color of a CSS color: grey when it has (nearly) no color, else the bucket of its hue."""
    digits = CSS_COLORS.get(color, color)[1:]
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    r, g, b = (int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))
    hue, saturation, _ = colorsys.rgb_to_hsv(r, g, b)
    hue *= 360
    if saturation < 0.2:
        return "grey"
    if 20 <= hue < 70:
        return "yellow"
    if 70 <= hue < 170:
        return "green"
    if 170 <= hue < 260:
        return "blue"
    return "red"


def _light_state(value: Any, ok: str, ko: str) -> tuple[str | None, StatusColor]:
    """What a value shows on a Light: its color (None: off) and the status color under the node."""
    if value is None:
        return None, "grey"
    if isinstance(value, bool):
        return (ok, "green") if value else (ko, "red")
    if isinstance(value, int | float):
        if value == 1:
            return ok, "green"
        if value == 0:
            return ko, "red"
    if isinstance(value, str):
        text = value.lower()
        if text in ("ok", "on"):
            return ok, "green"
        if text in ("ko", "off"):
            return ko, "red"
        if text in CSS_COLORS or _HEX_COLOR.fullmatch(text):
            return text, _hue_status(text)
    raise ValueError(
        f"{value!r} is not a light value: use ok/on/true/1, ko/off/false/0, a CSS color name, "
        "#rgb or #rrggbb, or null"
    )


def _lookup(msg: Msg, path: str) -> Any:
    """The value at a dotted path (`result.ok`) of a message, None when a step is missing."""
    value: Any = msg
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


class UiLight(Node):
    """A status light: a colored dot and a label, on a dashboard page.

    Shows the result of a previous action at a glance. The **Property** of each message gives its state:
    OK is green, KO is red, and a CSS color is shown as is.

    ### Inputs
    - The property set in **Property** (`payload` by default) holds the state to show:

      | Value | Light |
      | --- | --- |
      | `ok`, `on`, `true`, `1` | the **OK color** |
      | `ko`, `off`, `false`, `0` | the **KO color** |
      | a CSS color name such as `orange`, or `#rgb` or `#rrggbb` | that color |
      | `null`, or the property is missing | off: no color |

      Text is case-insensitive. Any other value is an error: the light keeps its previous state.

    ### Configuration
    - **Dashboard page** — the dashboard page where the light appears. Default `Home`.
    - **Label** — text shown below the dot. Default `Status`. A non-empty `msg.label` replaces it for that message.
    - **Property** — the message property that holds the state, e.g. `result.ok` for `msg.result.ok`. Default `payload`.
    - **OK color** — color of the dot for an OK state. Default `#22c55e`.
    - **KO color** — color of the dot for a KO state. Default `#ef4444`.

    ### Details
    - This node has no output.
    - The status under the node is green for OK, red for KO and grey when off. For a CSS color it is the
      hue of that color: yellow, green, blue or red, or grey when the color has no hue.
    - An invalid value shows a red status `invalid value` and raises an error, which the editor reports.
    """

    type = "ui-light"
    label = "Light"
    category = "dashboard"
    icon = "circle"
    outputs = 0
    widget = "light"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Status", title="Label")
        property: str = Field(
            default="payload",
            title="Property",
            check="required",
            regex=r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*",
            hint="A message property, e.g. payload or result.ok",
        )
        ok_color: str = Field(
            default="#22c55e",
            title="OK color",
            check="required",
            regex=_HEX6,
            hint="#rrggbb",
            json_schema_extra={"format": "color"},
        )
        ko_color: str = Field(
            default="#ef4444",
            title="KO color",
            check="required",
            regex=_HEX6,
            hint="#rrggbb",
            json_schema_extra={"format": "color"},
        )

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        try:
            color, status = _light_state(_lookup(msg, self.config.property), self.config.ok_color, self.config.ko_color)
        except ValueError:
            self.status("red", "invalid value")
            raise
        label = msg.get("label")
        if not isinstance(label, str) or not label:
            label = self.config.label
        self.status(status, label)
        self.ui.set({"color": color, "label": label})


class UiGauge(Node):
    """Shows a numeric value on a gauge.

    Shows the number in `payload` on a dial that goes from **Min** to **Max**.

    ### Inputs
    - `payload` — a number, or numeric text. Anything else is not shown, and the node shows a yellow status.

    ### Configuration
    - **Dashboard page** — the dashboard page where the gauge appears. Default `Home`.
    - **Label** — caption of the gauge. Default `Temperature`.
    - **Unit** — unit shown next to the value. Default `°C`.
    - **Min** — value at the start of the dial. Default 0.
    - **Max** — value at the end of the dial. Default 100.

    ### Details
    - This node has no output.
    - The status is yellow `payload is not a number` after a non-numeric message, and is cleared when a number arrives.
    - The node does not limit the value to **Min** – **Max**.
    """

    type = "ui-gauge"
    label = "Gauge"
    category = "dashboard"
    icon = "gauge"
    outputs = 0
    widget = "gauge"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Temperature", title="Label")
        unit: str = Field(default="°C", title="Unit")
        min: float = Field(default=0, title="Min")
        max: float = Field(default=100, title="Max")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        v = _num(msg.get("payload"))
        if v is None:
            self.status("yellow", "payload is not a number")
            return
        self.clear_status()
        self.ui.set(v)


ENERGY_SOURCES = ("solar", "grid", "home", "battery")


def _watts(w: float) -> str:
    """420 W, 1.2 kW, 12 kW: the way the widget writes a power."""
    a = abs(w)
    if a >= 10_000:
        return f"{w / 1000:.0f} kW"
    if a >= 1000:
        return f"{w / 1000:.1f} kW"
    return f"{w:.0f} W"


class UiEnergyFlow(Node):
    """Shows where the power goes, animated: solar panels, grid, battery and home.

    Each line carries a moving dash, faster with more power: solar to home, solar to the grid (export),
    grid to home, and with **Battery**, solar to the battery and the battery to the home.

    ### Inputs
    - `payload` — the powers in W, all or some of them: `{"solar": 1460, "grid": -320, "home": 1130}`.
      What is missing keeps its last value: the panels and the meter can come from different flows.
    - `topic` `solar`, `grid`, `home` or `battery` with a number in `payload`: that one power.
    - `reset` true — forget every value.

    ### Configuration
    - **Dashboard page** — the dashboard page where the widget appears. Default `Home`.
    - **Label** — caption of the widget. Default `Energy`.
    - **Grid** — what a positive grid power means: `taken` from the grid (default, as most meters say it)
      or `given` to the grid.
    - **Battery** — show a battery: a positive power is the battery giving to the home, a negative one
      charging it. Off by default.

    ### Details
    - **solar** never goes below 0. Without **home**, the home is worked out: solar + grid + battery.
    - The status shows the powers: `solar 1.5 kW · home 1.1 kW · grid -320 W` (a negative grid power is
      what goes to the grid).
    - A message without any power is not shown, and the node shows a yellow status.
    - This node has no output.
    """

    type = "ui-energy-flow"
    label = "Energy flow"
    category = "dashboard"
    icon = "zap"
    outputs = 0
    widget = "energy-flow"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Energy", title="Label", max_length=200)
        grid: Literal["taken", "given"] = Field(default="taken", title="Grid", hint="what a positive grid power means")
        battery: bool = Field(default=False, title="Battery")

    _powers: dict[str, float] | None = None  # the last power of each source, in W (grid: taken positive)

    def _given(self, msg: Msg) -> dict[str, float]:
        payload = msg.get("payload")
        if isinstance(payload, dict):
            found = {k: _num(payload.get(k)) for k in ENERGY_SOURCES if k in payload}
            return {k: v for k, v in found.items() if v is not None}
        topic = msg.get("topic")
        if isinstance(topic, str) and topic.strip().lower() in ENERGY_SOURCES:
            v = _num(payload)
            return {topic.strip().lower(): v} if v is not None else {}
        return {}

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._powers = {}
            self.clear_status()
            self.ui.set({})
            return
        given = self._given(msg)
        if not given:
            self.status("yellow", "no power in the message: payload {solar, grid, home} in W")
            return
        if "grid" in given and self.config.grid == "given":
            given["grid"] = -given["grid"]
        if "solar" in given:
            given["solar"] = max(0.0, given["solar"])
        self._powers = {**(self._powers or {}), **given}
        shown = self.shown()
        self.ui.set(shown)
        parts = [f"{k} {_watts(shown[k])}" for k in ("solar", "home", "grid", "battery") if k in shown]
        self.status("green", " · ".join(parts))

    def shown(self) -> dict[str, Any]:
        """What the widget draws: the powers in W, grid taken positive, the home worked out when not given."""
        p: dict[str, Any] = dict(self._powers or {})
        if not self.config.battery:
            p.pop("battery", None)
        if "home" not in p:
            p["home"] = max(0.0, p.get("solar", 0.0) + p.get("grid", 0.0) + p.get("battery", 0.0))
            p["home_worked_out"] = True
        return p


class _Throttle:
    """Pushes a widget's value at most every `every` seconds; the last state always goes."""

    def __init__(self, node: Node, push: Any, every: float = 0.25) -> None:
        self._node = node
        self._push = push
        self._every = every
        self._sent_at = 0.0
        self._pending: asyncio.Task[None] | None = None

    def __call__(self) -> None:
        wait = self._sent_at + self._every - time.monotonic()
        if wait <= 0 and self._pending is None:
            self.now()
        elif self._pending is None:
            self._pending = self._node.create_task(self._later(max(wait, 0.0)))

    def now(self) -> None:
        self._sent_at = time.monotonic()
        self._push()

    async def _later(self, wait: float) -> None:
        await asyncio.sleep(wait)
        self._pending = None
        self.now()

    def cancel(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None


def _columns(text: str) -> list[dict[str, str]]:
    """`name, state:State, stats.cpu:CPU %` → [{field, title}]; the title is the field when not given."""
    out: list[dict[str, str]] = []
    for part in text.split(","):
        if not part.strip():
            continue
        field, _, title = part.partition(":")
        field = field.strip()
        if not field:
            raise ValueError(f"{part.strip()!r}: a column needs a field name, as in `state:State`")
        out.append({"field": field, "title": title.strip() or field})
    return out


class UiTable(Node):
    """A table on the dashboard: sorted by a click on a column, filtered by a search box.

    Lists rows of data, such as Docker containers, torrents or the rows of a database query. A click on a
    row sends that row into the flow.

    ### Inputs
    - `payload` a list of objects — replaces every row: `[{"name": "nginx", "state": "running"}, ...]`.
      An item that is not an object becomes a row `{"value": item}`.
    - `payload` an object whose values are all objects — replaces every row, one per key, the key in the
      column **Key** (or `key`): `{"nginx": {"state": "running"}, "db": {"state": "exited"}}`.
    - `payload` one object — one row: with a **Key**, the row with the same key is replaced (or added);
      without, it is added at the end, as in a log.
    - `remove` true — removes the row whose **Key** is `payload` (a value, or a row).
    - `reset` true — removes every row.

    ### Outputs
    - **Output** — one message per click on a row: `payload` is the row, `topic` the **Label**.

    ### Configuration
    - **Dashboard page** — the dashboard page where the table appears. Default `Home`.
    - **Label** — caption of the widget, also the `topic` of its messages. Default `Table`.
    - **Columns** — the columns, in order, separated by commas, each `field` or `field:Title`:
      `name, state:State, stats.cpu:CPU %` (a dot reads inside an object). Empty (default): every field of
      the rows.
    - **Key** — the field that names a row (`name`, `id`…): a single row replaces the one with the same key.
      Empty by default.
    - **Sort by** — the column sorted at first, `-` before it for descending: `-cpu`. Empty (default):
      the order of the rows. A click on a column header sorts by it.
    - **Search box** — shows a box that keeps the rows containing its text. On by default.
    - **Rows kept** — at most this many rows, from 1 to 5000: a list keeps its first rows, a log drops its
      oldest. Default 500.

    ### Details
    - The status shows the number of rows: `12 rows`. A payload that is not a row (a number, text…) is not
      shown, and the node shows a yellow status.
    - Numbers are aligned right, `true` / `false` shown as ✓ / ✗, objects as JSON.
    - The rows are kept in memory: they are lost when the runtime restarts or the node is redeployed.
    - Read-only dashboard accounts see the table but a click sends nothing.
    """

    type = "ui-table"
    label = "Table"
    category = "dashboard"
    icon = "table"
    widget = "table"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Table", title="Label", max_length=200)
        columns: str = Field(default="", title="Columns", hint="name, state:State, stats.cpu:CPU % — empty for every field")
        key: str = Field(default="", title="Key", hint="the field that names a row, such as name or id")
        sort: str = Field(default="", title="Sort by", hint="a column, -column for descending")
        search: bool = Field(default=True, title="Search box")
        rows: int = Field(default=500, ge=1, le=5000, title="Rows kept")

        @field_validator("columns")
        @classmethod
        def _check_columns(cls, v: str) -> str:
            _columns(v)
            return v

    _rows: list[dict[str, Any]]

    async def on_start(self) -> None:
        self._rows = []
        self._push = _Throttle(self, self._show)
        self._show()

    async def on_stop(self) -> None:
        self._push.cancel()

    def _key_of(self, row: dict[str, Any]) -> Any:
        return _lookup({"payload": row}, f"payload.{self.config.key}") if self.config.key else None

    def _index(self, key: Any) -> int | None:
        for i, row in enumerate(self._rows):
            if self._key_of(row) == key:
                return i
        return None

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        payload = msg.get("payload")
        limit = self.config.rows
        if msg.get("reset") is True:
            self._rows = []
        elif msg.get("remove") is True:
            if not self.config.key:
                self.status("yellow", "remove needs a Key")
                return
            key = self._key_of(payload) if isinstance(payload, dict) else payload
            i = self._index(key)
            if i is not None:
                del self._rows[i]
        elif isinstance(payload, list):
            self._rows = [r if isinstance(r, dict) else {"value": r} for r in payload[:limit]]
        elif isinstance(payload, dict) and payload and all(isinstance(v, dict) for v in payload.values()):
            name = self.config.key.split(".")[0] if self.config.key else "key"
            self._rows = [{name: k, **v} for k, v in list(payload.items())[:limit]]
        elif isinstance(payload, dict):
            i = self._index(self._key_of(payload)) if self.config.key else None
            if i is None:
                self._rows.append(payload)
                del self._rows[:-limit]
            else:
                self._rows[i] = payload
        else:
            self.status("yellow", "payload is not a row: a list of objects, or one object")
            return
        n = len(self._rows)
        self.status("green", f"{n} row{'' if n == 1 else 's'}")
        self._push()

    def _show(self) -> None:
        self.ui.set({"rows": list(self._rows)})

    async def on_widget(self, value: Any, send: SendFn) -> None:
        """A click: `{"index": i, "key": k}` — the row with key k (with a Key), else the row at i."""
        if not isinstance(value, dict):
            return
        row: dict[str, Any] | None = None
        if self.config.key and "key" in value:
            i = self._index(value["key"])
            row = self._rows[i] if i is not None else None
        else:
            i = value.get("index")
            if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < len(self._rows):
                row = self._rows[i]
        if row is not None:
            await send(self.new_message(json.loads(json.dumps(row, default=str)), self.config.label))


OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = "© OpenStreetMap contributors"


def _position(value: Any) -> tuple[float, float] | None:
    """`{lat, lon}` (or lng, latitude, longitude) or `[lat, lon]` → (lat, lon) on the Earth, else None."""
    if isinstance(value, dict):
        lat = next((value[k] for k in ("lat", "latitude") if k in value), None)
        lon = next((value[k] for k in ("lon", "lng", "long", "longitude") if k in value), None)
    elif isinstance(value, list | tuple) and len(value) == 2:
        lat, lon = value
    else:
        return None
    la, lo = _num(lat), _num(lon)
    if la is None or lo is None or not (-90 <= la <= 90 and -180 <= lo <= 180):
        return None
    return la, lo


class UiMap(Node):
    """A map on the dashboard: where things are, and where they went.

    Shows one marker per `topic` (a car, a phone, a bike) on an OpenStreetMap map, with the trace of its
    last positions.

    ### Inputs
    - `payload` `{"lat": 48.8584, "lon": 2.2945}` (also `lng`, `latitude`, `longitude`, numbers or numeric
      text) or `[48.8584, 2.2945]` — moves the marker named by `msg.topic` there and adds the point to its
      trace. A `label` in the payload is shown on the marker.
    - `payload` a list of positions, each `{lat, lon}` or `[lat, lon]` — replaces that marker's trace (a
      recorded ride, say); the last one is where the marker stands.
    - `remove` true — removes the marker named by `msg.topic`.
    - `reset` true — removes every marker.

    ### Configuration
    - **Dashboard page** — the dashboard page where the map appears. Default `Home`.
    - **Label** — caption of the widget. Default `Map`.
    - **Trace** — the positions kept per marker and drawn as a line, from 0 (no line) to 5000. Default 100.
    - **Follow** — the map moves to keep the markers in view as they move. On by default; off, it only
      fits them when the first position arrives, and stays where it is moved.
    - **Zoom** — the zoom with one marker, from 1 (the world) to 19 (a street). Default 15.
    - **Tiles** — the address of the map's tiles, `{z}`, `{x}`, `{y}` in it. Default OpenStreetMap's.
    - **Attribution** — the credit shown in the corner, as the tiles' owner asks. Default OpenStreetMap's.
    - **Keep after restart** — keeps the markers and their traces in the project (`maps/` folder, out of
      git): they are back after a restart or a redeploy. Off by default.

    ### Details
    - A marker without a `topic` is named `position`. 50 markers at most: a new one beyond is an error.
    - The same position twice in a row is not added to the trace again (a parked car).
    - A payload that is not a position (or outside -90…90, -180…180) is not shown, and the node shows a
      yellow status. The status shows the last position: `car 48.85840, 2.29450`.
    - The tiles are loaded by the browser showing the dashboard, from the **Tiles** address.
    - This node has no output.
    """

    type = "ui-map"
    label = "Map"
    category = "dashboard"
    icon = "map"
    outputs = 0
    widget = "map"

    MAX_MARKERS = 50
    SAVE_EVERY = 5.0

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="Map", title="Label", max_length=200)
        trace: int = Field(default=100, ge=0, le=5000, title="Trace", hint="positions kept per marker")
        follow: bool = Field(default=True, title="Follow")
        zoom: int = Field(default=15, ge=1, le=19, title="Zoom")
        tiles: str = Field(default=OSM_TILES, title="Tiles", min_length=1)
        attribution: str = Field(default=OSM_ATTRIBUTION, title="Attribution")
        persist: bool = Field(default=False, title="Keep after restart")

        @field_validator("tiles")
        @classmethod
        def _check_tiles(cls, v: str) -> str:
            v = v.strip()
            if not re.match(r"^(https?:)?//", v) or not all(p in v for p in ("{z}", "{x}", "{y}")):
                raise ValueError("an http(s) address with {z}, {x} and {y} in it")
            return v

    async def on_start(self) -> None:
        # name -> {"pos": [lat, lon], "trace": [[lat, lon], ...], "label"?: str, "t": ms}
        self._markers: dict[str, dict[str, Any]] = {}
        self._push = _Throttle(self, self._show)
        self._saving: asyncio.Task[None] | None = None
        if self.config.persist:
            self._restore()
        self._show()

    async def on_stop(self) -> None:
        self._push.cancel()
        if self._saving is not None:
            self._saving.cancel()
            self._saving = None
            self._save_now()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        topic = msg.get("topic")
        name = str(topic).strip() if topic not in (None, "") else "position"
        payload = msg.get("payload")
        if msg.get("reset") is True:
            self._markers = {}
            self.clear_status()
        elif msg.get("remove") is True:
            self._markers.pop(name, None)
            self.clear_status()
        else:
            if name not in self._markers and len(self._markers) >= self.MAX_MARKERS:
                raise ValueError(f"{self.MAX_MARKERS} markers at most: {name!r} is one too many")
            # a list of positions (lists or objects) is a trace; [lat, lon] is one position
            if isinstance(payload, list) and payload and any(isinstance(x, list | tuple | dict) for x in payload):
                points = [p for p in (_position(x) for x in payload) if p is not None]
                if not points:
                    self.status("yellow", "no position in the list: [{lat, lon}, ...]")
                    return
                marker = self._markers.setdefault(name, {})
                marker["trace"] = [list(p) for p in points[-self.config.trace :]] if self.config.trace else []
                pos = points[-1]
            else:
                pos = _position(payload)
                if pos is None:
                    self.status("yellow", "payload is not a position: {lat, lon}")
                    return
                marker = self._markers.setdefault(name, {"trace": []})
                trace = marker.setdefault("trace", [])
                if self.config.trace and (not trace or trace[-1] != list(pos)):
                    trace.append(list(pos))
                    del trace[: -self.config.trace]
            marker["pos"] = list(pos)
            marker["t"] = int(time.time() * 1000)
            label = payload.get("label") if isinstance(payload, dict) else None
            if isinstance(label, str | int | float) and not isinstance(label, bool):
                marker["label"] = str(label)[:200]
            self.status("green", f"{name} {pos[0]:.5f}, {pos[1]:.5f}")
        self._push()
        if self.config.persist and self._saving is None:
            self._saving = self.create_task(self._save_later())

    def _show(self) -> None:
        self.ui.set({"markers": {k: dict(v) for k, v in self._markers.items()}})

    # ---- keep after restart: data_dir("maps")/<node id>.json = {"markers": {...}}

    def _file(self) -> Path:
        return self.data_dir("maps") / f"{self.id}.json"

    def _restore(self) -> None:
        path = self._file()
        if not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))["markers"]
            for name, m in list(saved.items())[: self.MAX_MARKERS]:
                pos = _position(m["pos"])
                if pos is None:
                    continue
                trace = [list(p) for p in (_position(x) for x in m.get("trace", [])) if p is not None]
                marker: dict[str, Any] = {"pos": list(pos), "trace": trace[-self.config.trace :] if self.config.trace else []}
                if isinstance(m.get("label"), str):
                    marker["label"] = m["label"]
                if isinstance(m.get("t"), int):
                    marker["t"] = m["t"]
                self._markers[str(name)] = marker
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.log.warning("map data in %s not read, the map starts empty: %s", path, exc)
            self._markers = {}

    async def _save_later(self) -> None:
        await asyncio.sleep(self.SAVE_EVERY)
        self._saving = None
        self._save_now()

    def _save_now(self) -> None:
        try:
            write_file(self._file(), json.dumps({"markers": self._markers}))
        except (OSError, ValueError) as exc:
            self.log.warning("map data not saved: %s", exc)


TIME_KINDS = [k for k, v in KINDS.items() if v.shape == "time"]
KEEP_KINDS = [k for k, v in KINDS.items() if v.shape in ("time", "xy")]
AXIS_KINDS = [k for k, v in KINDS.items() if v.family in ("time", "categories", "xy", "stats")]
SMOOTH_KINDS = ["line", "area", "stacked-area"]
AGGREGATE_KINDS = [k for k in TIME_KINDS if k != "candlestick"]  # a candlestick always aggregates
ChartKind = Literal[tuple(KINDS)]  # type: ignore[valid-type]


def _axis_bound(v: str) -> str:
    if v.strip() and _num(v) is None:
        raise ValueError(f"{v!r}: a number, or empty for automatic")
    return v.strip()


class UiChart(Node):
    """Draws a chart: values over time, by category, and more.

    One node for every kind of chart. Pick the **Type**: it says what the node reads from its messages, and
    the editor shows only the settings of that type. A message with `reset` true clears the chart.

    ### Inputs
    - **Over time** (Area, Line, Steps, Stacked areas, Bars over time, Points over time) — each message adds
      a point, timed when it arrives: `payload` a number (or numeric text), in the series named by `msg.topic`;
      or `payload` `{"temp": 21, "hum": 40}`, a point in each series.
    - **By category** (Bars, Horizontal bars, Grouped bars, Stacked bars, Pie, Donut, Radar) — each message
      replaces the chart: `payload` `{"Living room": 21, "Kitchen": 19}`, or several series
      `{"2025": {"Jan": 3, "Feb": 4}, "2026": {"Jan": 5}}`. A number with `msg.topic` sets that one label, as
      in Node-RED.
    - **Histogram** — numbers, as over time: it counts how many fall in each of **Bins** equal ranges.
    - **Box plot** — numbers, as over time: min, quartiles, median and max of each series.
    - **Candlesticks** — numbers, as over time: per **Period**, the first, highest, lowest and last value.
    - **Funnel**, **Treemap** — as by category, one series.
    - **Sankey** — flows between names: `payload` `[{"from": "Solar", "to": "House", "value": 3}, ...]` replaces
      them all; one `{from, to, value}` sets that link.
    - **Points** (Scatter, Bubbles, X/Y line) — `payload` `{x, y}` (and `size` for bubbles) adds a point to the
      series `msg.topic`; a list `[[x, y], ...]` replaces that series.
    - **Heatmap** — `payload` `{x, y, value}` sets a cell, such as `{"x": "08:00", "y": "Mon", "value": 3}`;
      a list of cells replaces them all.
    - **Calendar** — `payload` `{"2026-11-26": 12.4, ...}` sets those days; `msg.topic` a date and `payload` a
      number sets one.
    - Over time and by category, the node also takes Node-RED's chart data,
      `[{series: [...], data: [[...]], labels: [...]}]`, which replaces everything.

    ### Configuration
    - **Dashboard page** — the dashboard page where the chart appears. Default `Home`.
    - **Label** — title of the chart. Default `History`.
    - **Type** — the kind of chart. Default `Area`.
    - **Points kept** — over time and for points: how many points each series keeps, from 2 to 1000. Default 40.
    - **Window** — over time: keep a number of points (default), or the points of the last **Window (s)**.
    - **Window (s)** — over time: the length of the window, in seconds. Default 3600.
    - **Aggregate** — over time: `none` (default) draws each value; `avg`, `min`, `max` or `sum` draws one
      point per **Period**, updated as values arrive.
    - **Period (s)** — the length of a period when aggregating, and of a candlestick, in seconds. Default 60.
    - **Unit** — shown on the values' axis, such as `°C`.
    - **Y min** / **Y max** — the bounds of the values' axis; empty (default) for automatic.
    - **Legend** — `auto` (default) shows it when there are several series; `show` or `hide` it always.
    - **Smooth** — Line, Area and Stacked areas: a smooth curve (default) or straight segments.
    - **Bins** — Histogram: the number of ranges, from 2 to 100. Default 10.
    - **Keep after restart** — keeps the chart's data in the project (`charts/` folder, out of git): it is
      back after a restart or a redeploy. Off by default.

    ### Details
    - Over time: a payload that is not a number is not drawn and the node shows a yellow status, until the
      next number. A chart has 20 series at most: a new one beyond that is an error.
    - The other types: a payload of another form is an error: a Catch node gets it, and the chart keeps what
      it showed. Limits: 500 labels, 10 000 heatmap cells, 3660 calendar days (the oldest go first), 500 links.
    - Without **Keep after restart**, the data is kept in memory: it is lost when the runtime restarts or the
      node is redeployed. With it, the data is written at most every 5 seconds and when the node stops; a
      change of Type to another form of data starts the chart empty.
    """

    type = "ui-chart"
    label = "Chart"
    category = "dashboard"
    icon = "chart-line"
    outputs = 0
    widget = "chart"

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="History", title="Label")
        kind: ChartKind = Field(  # type: ignore[valid-type]
            default="area", title="Type", json_schema_extra={"enumLabels": [k.label for k in KINDS.values()]}
        )
        points: int = Field(default=40, title="Points kept", ge=2, le=1000, json_schema_extra=show_if(kind=KEEP_KINDS))
        window: Literal["points", "duration"] = Field(
            default="points",
            title="Window",
            json_schema_extra={**show_if(kind=TIME_KINDS), "enumLabels": ["Number of points", "Duration"]},
        )
        window_s: float = Field(default=3600.0, gt=0, title="Window (s)", json_schema_extra=show_if(kind=TIME_KINDS, window="duration"))
        aggregate: Literal["none", "avg", "min", "max", "sum"] = Field(
            default="none",
            title="Aggregate",
            json_schema_extra={**show_if(kind=AGGREGATE_KINDS), "enumLabels": ["None", "Average", "Minimum", "Maximum", "Sum"]},
        )
        period: float = Field(
            default=60.0,
            gt=0,
            title="Period (s)",
            json_schema_extra=show_if_any({"kind": AGGREGATE_KINDS, "aggregate": ["avg", "min", "max", "sum"]}, {"kind": ["candlestick"]}),
        )
        unit: str = Field(default="", title="Unit", json_schema_extra=show_if(kind=AXIS_KINDS))
        y_min: str = Field(default="", title="Y min", json_schema_extra=show_if(kind=AXIS_KINDS))
        y_max: str = Field(default="", title="Y max", json_schema_extra=show_if(kind=AXIS_KINDS))
        legend: Literal["auto", "show", "hide"] = Field(default="auto", title="Legend", json_schema_extra={"enumLabels": ["Auto", "Show", "Hide"]})
        smooth: bool = Field(default=True, title="Smooth", json_schema_extra=show_if(kind=SMOOTH_KINDS))
        bins: int = Field(default=10, ge=2, le=100, title="Bins", json_schema_extra=show_if(kind=["histogram"]))
        persist: bool = Field(default=False, title="Keep after restart")

        _bounds = field_validator("y_min", "y_max")(classmethod(lambda cls, v: _axis_bound(v)))

    UPDATE_EVERY = 0.25  # seconds between two values sent to the dashboard (non-streaming kinds)
    SAVE_EVERY = 5.0  # seconds between two writes of the chart's file (Keep after restart)

    async def on_start(self) -> None:
        c = self.config
        opts = ChartOpts(
            keep=c.points,
            append=self.ui.append,
            set_series=self.ui.set_series,
            window=c.window_s if c.window == "duration" else None,
            aggregate=c.aggregate if c.kind != "candlestick" else "none",
            candle=c.kind == "candlestick",
        )
        if c.aggregate != "none" or opts.candle:
            opts.period = c.period
        self._shape = SHAPES[KINDS[c.kind].shape](opts)
        self._sent_at = 0.0
        self._pending: asyncio.Task[None] | None = None
        self._saving: asyncio.Task[None] | None = None
        if self._shape.streams:
            self.ui.set_series({})  # dashboards still hold the points of before the redeploy
        if c.persist:
            self._restore()
        if self._shape.streams:
            self.ui.set({"shape": self._shape.name})
        else:
            self._send()
            self._sent_at = 0.0  # the empty chart of the start does not hold back the first message

    async def on_stop(self) -> None:
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None
        if self._saving is not None:
            self._saving.cancel()
            self._saving = None
            self._save_now()

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if msg.get("reset") is True:
            self._shape.reset()
        else:
            try:
                self._shape.read(msg)
            except NotANumber as exc:
                self.status("yellow", str(exc))
                return
            except ValueError as exc:
                self.status("yellow", str(exc))
                raise
        self.clear_status()
        if not self._shape.streams:
            self._update()
        if self.config.persist and self._saving is None:
            self._saving = self.create_task(self._save_later())

    def _update(self) -> None:
        """Send the data now, or once the last send is UPDATE_EVERY old: the last state always goes."""
        wait = self._sent_at + self.UPDATE_EVERY - time.monotonic()
        if wait <= 0 and self._pending is None:
            self._send()
        elif self._pending is None:
            self._pending = self.create_task(self._later(max(wait, 0.0)))

    async def _later(self, wait: float) -> None:
        await asyncio.sleep(wait)
        self._pending = None
        self._send()

    # ---- keep after restart: data_dir("charts")/<node id>.json = {"shape": ..., "data": ...}

    def _file(self) -> Path:
        return self.data_dir("charts") / f"{self.id}.json"

    def _restore(self) -> None:
        path = self._file()
        if not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved.get("shape") != self._shape.name:
                path.unlink()  # the Type changed to another form of data: that data cannot be drawn
                return
            self._shape.from_disk(saved["data"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.log.warning("chart data in %s not read, the chart starts empty: %s", path, exc)
            self._shape.reset()

    async def _save_later(self) -> None:
        await asyncio.sleep(self.SAVE_EVERY)
        self._saving = None
        self._save_now()

    def _save_now(self) -> None:
        try:
            write_file(self._file(), json.dumps({"shape": self._shape.name, "data": self._shape.to_disk()}))
        except (OSError, ValueError) as exc:
            self.log.warning("chart data not saved: %s", exc)

    def _send(self) -> None:
        self._sent_at = time.monotonic()
        self.ui.set({"shape": self._shape.name, "data": self._shape.snapshot()})


class UiNotification(Node):
    """Shows a toast on every connected dashboard.

    Pops up a short notification on the dashboards, for example to report an event or an alert.

    ### Inputs
    - `payload` — the text of the notification. Any value is converted to text, so `None` shows as `None`.

    ### Configuration
    - **Level** — kind of notification: `info` (default), `success`, `warning` or `error`.
    - **Duration (s)** — how long the notification stays on screen, in seconds. Greater than 0. Default 4.

    ### Details
    - This node has no output: the message ends here.
    - Notifications are not stored: a dashboard opened later does not show past notifications.
    - Example: a message with `payload` `Door opened` and **Level** `warning` shows a warning toast for 4 seconds.
    """

    type = "ui-notification"
    label = "Notification"
    category = "dashboard"
    icon = "bell"
    outputs = 0
    widget = "notification"

    class Config(Node.Config):
        level: Literal["info", "success", "warning", "error"] = Field(default="info", title="Level")
        duration: float = Field(default=4, title="Duration (s)", gt=0)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        self.ui.toast(str(msg.get("payload")), self.config.level, self.config.duration)


class UiFlow(Node):
    """Shows a flow, live, in a dashboard cell, and lets you use it.

    The cell draws the nodes and wires of a flow tab as in the editor: their status under each node,
    each message as a pulse on its wire. It cannot be edited there.

    ### Configuration
    - **Dashboard page** — the dashboard page where the flow appears. Default `Home`.
    - **Title** — shown at the top of the cell. Empty (default): the name of the flow tab.
    - **Flow** — the flow tab to show. Empty (default): the tab this node is in.
    - **Interactive** — tapping an Inject node injects, a Button node presses it, a Switch node
      toggles it. On by default. Off: the flow is only shown.

    ### Details
    - Tapping any other node shows its status and the last message it sent.
    - The drawing is zoomed to fit the cell, whatever its size: a wide, low cell suits a flow laid
      out from left to right.
    - The cell shows the flows as edited in the editor, deployed or not.
    """

    type = "ui-flow"
    label = "Flow view"
    category = "dashboard"
    icon = "workflow"
    widget = "flow"
    inputs = 0
    outputs = 0

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Title", max_length=200)
        flow: str = Field(default="", title="Flow", max_length=200, json_schema_extra={"format": "flow-tab"})
        interactive: bool = Field(default=True, title="Interactive")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        """No input: nothing to pass on (and no output to pass it on)."""


class UiHtml(Node):
    """A dashboard widget with its own look: an HTML file of the project.

    Shows the widget file chosen in **Widget** (`widgets/<name>.html`, made in the Node Studio or by an AI) on a
    dashboard page. The node keeps what it receives, one value per topic, and hands it all to the widget; what
    the user does on the widget comes out as messages.

    ### Inputs
    - `topic` + `payload` — sets the value of that topic, e.g. `topic` `salon` and `payload` `{"on": true}`.
    - `payload` without `topic` — replaces everything the widget shows.
    - `reset` true — clears everything.

    ### Outputs
    - **Output** — one message per interaction: the widget's `wirefly.send({topic, payload})` gives a message
      with that `topic` and `payload`; any other value is sent as `payload`.

    ### Configuration
    - **Dashboard page** — the dashboard page where the widget appears. Default `Home`.
    - **Label** — title of the widget's card; empty for none.
    - **Widget** — the widget file: one of the project's widgets, or `<pack>/<name>` for a pack's.

    ### Details
    - The widget receives an object with one key per topic: a house plan gets `{"salon": {"on": true},
      "cuisine": {"on": false}}` and colours each room; a click on a room sends `{topic: "salon", payload: "click"}`.
    - Received messages are not passed on. The values are kept in memory and are lost when the runtime restarts.
    - The status shows how many topics are held, or that the widget file does not exist.
    - In the widget, `wirefly.onValue(fn)` receives the value, `wirefly.send(value)` sends an interaction,
      `wirefly.set(topic, value)` changes the value it shows (kept by the node, on every screen, no message),
      `wirefly.config` holds these settings, and the CSS variables `--bn-bg`, `--bn-text`, `--bn-accent`…
      follow the light or dark theme. The widget runs in an isolated frame, with no network.
    """

    type = "ui-html"
    label = "Custom widget"
    category = "dashboard"
    icon = "layout-template"
    widget = "html"  # the file comes from the `widget` setting

    class Config(Node.Config):
        group: str = page_field()
        label: str = Field(default="", title="Label")
        widget: str = Field(default="", title="Widget", json_schema_extra={"format": "html-widget"})

    async def on_start(self) -> None:
        self._state: Any = {}
        name = self.config.widget
        exists = getattr(self._rt, "widget_exists", None)
        if not name:
            self.status("grey", "choose a widget")
        elif exists is not None and not exists(name):
            self.status("red", f"widget {name} not found")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        topic = msg.get("topic")
        if msg.get("reset") is True:
            self._state = {}
            self._show()
        else:
            self._put(topic if isinstance(topic, str) and topic else None, msg.get("payload"))

    async def on_widget_set(self, topic: str | None, value: Any) -> None:
        self._put(topic or None, value)  # the widget's own state: kept like a message's, nothing goes out

    def _put(self, topic: str | None, value: Any) -> None:
        if topic is None:
            self._state = value
        else:
            if not isinstance(self._state, dict):
                self._state = {}
            self._state[topic] = value
        self._show()

    def _show(self) -> None:
        self.ui.set(self._state)
        if isinstance(self._state, dict):
            n = len(self._state)
            self.status("green", f"{n} topic" if n == 1 else f"{n} topics")
        else:
            self.clear_status()

    async def on_widget(self, value: Any, send: SendFn) -> None:
        if isinstance(value, dict) and "topic" in value:
            await send({"topic": value["topic"], "payload": value.get("payload")})
        else:
            await send({"payload": value})


NODES = [
    UiButton,
    UiSwitch,
    UiSlider,
    UiText,
    UiLight,
    UiGauge,
    UiEnergyFlow,
    UiTable,
    UiMap,
    UiChart,
    UiNotification,
    UiFlow,
    UiHtml,
]
