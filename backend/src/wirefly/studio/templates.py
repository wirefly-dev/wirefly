"""Starting points offered by "New node" in the Node Studio.

`{type}`, `{label}` and `{cls}` are filled in from the name the user picks.
"""

from __future__ import annotations

TEMPLATES: list[dict[str, str]] = [
    {
        "id": "transform",
        "label": "Transform",
        "description": "Changes each message and passes it on — the most common kind of node.",
        "code": '''\
from wirefly.node import Field, Node


class {cls}(Node):
    """Multiplies the payload by a factor.

    This docstring is the node's help, in Markdown: it is shown in the editor's Help panel.

    ### Inputs
    - `payload` — a number.

    ### Outputs
    - `payload` — the number multiplied by **Factor**.
    - `topic` — set to **Topic** on every message.

    ### Configuration
    - **Factor** — the multiplier (default `2`).
    - **Topic** — the `topic` of every output message (default `result`).

    ### Details
    A payload that is not a number raises an error, which a Catch node can handle.
    """

    type = "{type}"
    label = "{label}"
    category = "function"
    icon = "sparkles"  # any lucide.dev icon name

    # Every field becomes a form field in the editor. Give each one a default.
    class Config(Node.Config):
        factor: float = Field(default=2.0, title="Factor")
        topic: str = Field(default="result", title="Topic", check="slug", hint="Set as msg.topic on every message")

    async def on_message(self, msg, send):
        value = msg.get("payload")
        if not isinstance(value, int | float):
            raise ValueError(f"payload must be a number, got {{value!r}}")
        msg["payload"] = value * self.config.factor
        msg["topic"] = self.config.topic
        await send(msg)
''',
    },
    {
        "id": "router",
        "label": "Router (2 outputs)",
        "description": "Sends each message to one output or the other.",
        "code": '''\
from pydantic import Field

from wirefly.node import Node


class {cls}(Node):
    """Routes messages above a threshold to output 1, the others to output 2.

    ### Inputs
    - `payload` — a number (text such as `"42"` is converted).

    ### Outputs
    1. **Above** — messages whose payload is greater than **Threshold**.
    2. **Below** — all the others.

    ### Configuration
    - **Threshold** — the limit (default `50`).
    """

    type = "{type}"
    label = "{label}"
    category = "logic"
    icon = "git-fork"
    outputs = 2
    output_labels = ["above", "below"]

    class Config(Node.Config):
        threshold: float = Field(default=50, title="Threshold")

    async def on_message(self, msg, send):
        above = float(msg.get("payload", 0)) > self.config.threshold
        await send(msg, 0 if above else 1)
''',
    },
    {
        "id": "source",
        "label": "Source with a timer",
        "description": "Produces messages by itself, every N seconds (no input).",
        "code": '''\
import asyncio
import random

from pydantic import Field

from wirefly.node import Node


class {cls}(Node):
    """Emits a random value every few seconds.

    A source node: it has no input and produces messages by itself while deployed.

    ### Outputs
    - `payload` — a random number between **Min** and **Max**, `topic` = `"random"`.

    ### Configuration
    - **Every (s)** — seconds between two messages.
    - **Min** / **Max** — the range of the values.

    ### Details
    The status under the node shows the last value sent.
    """

    type = "{type}"
    label = "{label}"
    category = "common"
    icon = "dice-5"
    inputs = 0

    class Config(Node.Config):
        every: float = Field(default=5, title="Every (s)", gt=0)
        low: float = Field(default=0, title="Min")
        high: float = Field(default=100, title="Max")

    async def on_start(self):
        # create_task: the loop is cancelled automatically when the node stops
        self.create_task(self.loop())

    async def loop(self):
        while True:
            value = round(random.uniform(self.config.low, self.config.high), 2)
            self.status("green", f"last: {{value}}")
            await self.send(self.new_message(value, topic="random"))
            await asyncio.sleep(self.config.every)
''',
    },
    {
        "id": "service",
        "label": "Call a web service",
        "description": "Calls an HTTP API for each message, with a status while it works.",
        "code": '''\
from typing import Literal

import httpx
from pydantic import Field

from wirefly.node import Node, show_if


class {cls}(Node):
    """Fetches a URL and puts the response in the payload.

    ### Inputs
    - `url` — optional, replaces the configured **URL** for this message.

    ### Outputs
    - `payload` — the JSON response.

    ### Configuration
    - **URL** — the address to call.
    - **Authentication** — `none` or `token`.
    - **Token** — sent as `Authorization: Bearer …` (only shown when Authentication is `token`).

    ### Details
    HTTP errors (4xx/5xx) raise an error that a Catch node can handle.
    """

    type = "{type}"
    label = "{label}"
    category = "network"
    icon = "cloud-download"

    class Config(Node.Config):
        url: str = Field(default="https://httpbin.org/json", title="URL")
        auth: Literal["none", "token"] = Field(default="none", title="Authentication")
        # only shown in the editor when auth == "token"
        token: str = Field(default="", title="Token", json_schema_extra=show_if(auth="token"))

    async def on_start(self):
        headers = {{"Authorization": f"Bearer {{self.config.token}}"}} if self.config.auth == "token" else {{}}
        self.client = httpx.AsyncClient(timeout=10, headers=headers)

    async def on_stop(self):
        await self.client.aclose()

    async def on_message(self, msg, send):
        self.status("blue", "requesting…")
        response = await self.client.get(msg.get("url") or self.config.url)
        response.raise_for_status()
        self.status("green", f"{{response.status_code}}")
        msg["payload"] = response.json()
        await send(msg)
''',
    },
    {
        "id": "blank",
        "label": "Blank",
        "description": "The minimum: a node that passes messages through.",
        "code": '''\
from wirefly.node import Node


class {cls}(Node):
    """Describe what the node does in one sentence.

    The rest of this docstring is the node's help, in Markdown.

    ### Inputs
    - `payload` — what the node expects.

    ### Outputs
    - What the node sends.
    """

    type = "{type}"
    label = "{label}"
    category = "function"

    class Config(Node.Config):
        pass

    async def on_message(self, msg, send):
        await send(msg)
''',
    },
]


def render(template_id: str, name: str) -> str:
    """Fill a template for a node file called `name` (e.g. "my_sensor")."""
    tpl = next((t for t in TEMPLATES if t["id"] == template_id), TEMPLATES[0])
    words = name.split("_")
    return tpl["code"].format(
        type="-".join(words),
        label=" ".join(words).capitalize(),
        cls="".join(w.capitalize() for w in words),
    )


# ---------------------------------------------------------------- widgets (widgets/<name>.html)

_PLAN = """<!-- A house plan: each room lights up when its topic says {"on": true}, and a click sends its name.
     Wire a Custom widget node: messages with topic "salon", "cuisine"… and payload {"on": true, "temp": 21.5};
     a click comes out of the node as {topic: "salon", payload: "click"}. Replace the rooms with your own plan. -->
<style>
  svg { width: 100%; height: 100%; display: block; }
  .room { fill: var(--bn-surface); stroke: var(--bn-border); stroke-width: 2; cursor: pointer; transition: fill .2s; }
  .room:hover { stroke: var(--bn-accent); }
  .room.on { fill: var(--bn-accent); }
  text { fill: var(--bn-text); font: 600 13px var(--bn-font); pointer-events: none; }
  text.temp { font-weight: 400; fill: var(--bn-muted); }
  .room.on + text, .room.on + text + text { fill: #fff; }  /* readable on the accent colour */
</style>
<svg viewBox="0 0 400 260" preserveAspectRatio="xMidYMid meet">
  <rect class="room" data-room="salon" x="4" y="4" width="230" height="150" rx="6" />
  <text x="18" y="28">Living room</text><text class="temp" data-temp="salon" x="18" y="48"></text>
  <rect class="room" data-room="cuisine" x="238" y="4" width="158" height="150" rx="6" />
  <text x="252" y="28">Kitchen</text><text class="temp" data-temp="cuisine" x="252" y="48"></text>
  <rect class="room" data-room="chambre" x="4" y="158" width="260" height="98" rx="6" />
  <text x="18" y="182">Bedroom</text><text class="temp" data-temp="chambre" x="18" y="202"></text>
  <rect class="room" data-room="sdb" x="268" y="158" width="128" height="98" rx="6" />
  <text x="282" y="182">Bathroom</text><text class="temp" data-temp="sdb" x="282" y="202"></text>
</svg>
<script>
  for (const room of document.querySelectorAll('.room')) {
    room.addEventListener('click', () => wirefly.send({ topic: room.dataset.room, payload: 'click' }));
  }
  wirefly.onValue((rooms) => {
    for (const room of document.querySelectorAll('.room')) {
      const state = (rooms || {})[room.dataset.room] || {};
      room.classList.toggle('on', !!state.on);
      const temp = document.querySelector(`[data-temp="${room.dataset.room}"]`);
      if (temp) temp.textContent = state.temp != null ? `${state.temp} °C` : '';
    }
  });
</script>
"""

_BLANK = """<!-- A dashboard widget. wirefly.onValue(fn) receives what the node sends, wirefly.send(value) sends an
     event out of the node (to the flow), wirefly.set(topic, value) changes the value the widget shows on every
     screen (its own state: a mode, a choice…), wirefly.config holds the node's settings. The colours follow the theme:
     --bn-bg, --bn-surface, --bn-text, --bn-muted, --bn-border, --bn-accent, --bn-ok, --bn-warn, --bn-danger, --bn-font.
     No network: put images inline (drop one on the editor). -->
<style>
  body { display: grid; place-items: center; }
  .value { font: 600 28px var(--bn-font); color: var(--bn-text); }
</style>
<div class="value">–</div>
<script>
  wirefly.onValue((value) => {
    document.querySelector('.value').textContent = typeof value === 'object' ? JSON.stringify(value) : String(value);
  });
</script>
"""

WIDGET_TEMPLATES: list[dict[str, str]] = [
    {
        "id": "clickable-plan",
        "label": "Clickable plan",
        "description": "Rooms that light up from their topic and send a message when clicked — a house plan to start from.",
        "html": _PLAN,
    },
    {
        "id": "blank",
        "label": "Blank",
        "description": "Shows the value it receives; the API in a comment.",
        "html": _BLANK,
    },
]


def render_widget(template_id: str) -> str:
    for t in WIDGET_TEMPLATES:
        if t["id"] == template_id:
            return t["html"]
    raise ValueError(f"unknown widget template {template_id!r}")
