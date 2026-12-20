"""Metric: a number of the flow, published for Prometheus on /api/metrics."""

from __future__ import annotations

import math
import time
import re
from typing import Any, Literal

from pydantic import field_validator

from ..node import Field, Msg, Node, SendFn

NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
MAX_SERIES = 500


class Metric(Node):
    """Publishes a number of the flow for Prometheus or Grafana, on Wirefly's `/api/metrics`.

    Each number received becomes the metric's current value; `msg.topic`, when set, tells several series of one
    metric apart (one per room, per inverter…), as the label of **Label name**.

    ### Inputs
    - `payload` a number — the new value (`true`/`false` count as 1/0). `topic` names its series.

    ### Outputs
    - **Output** — the message, passed on unchanged.

    ### Configuration
    - **Metric name** — the name Prometheus sees, such as `home_power_watts`: letters, digits, `_` and `:`.
      Wirefly adds the `wirefly_flow_` prefix: `wirefly_flow_home_power_watts`.
    - **Help** — one line saying what it measures, shown by Prometheus and Grafana.
    - **Label name** — the label that carries `msg.topic` (`room` by default).
    - **Kind** — `gauge` (default: a value that goes up and down) or `counter` (a total that only grows).

    ### Details
    - Prometheus reads `/api/metrics` with an access token of a **view** account:
      `authorization: {credentials: wfy_…}` in its scrape config. The page also has Wirefly's own numbers:
      messages sent and errors per node, uptime, deploys.
    - A value stays until the next one, or until the flow is redeployed. At most 500 series per node.
    """

    type = "metric"
    label = "Metric"
    category = "storage"
    icon = "activity"
    color = "#e6522c"

    class Config(Node.Config):
        metric: str = Field(default="value", title="Metric name", check="required", max_length=100)
        help: str = Field(default="", title="Help", max_length=200)
        label_name: str = Field(default="room", title="Label name", max_length=60)
        kind: Literal["gauge", "counter"] = Field(default="gauge", title="Kind")

        @field_validator("metric", "label_name")
        @classmethod
        def _name(cls, v: str) -> str:
            if not NAME_RE.match(v) or v.startswith("__"):
                raise ValueError("letters, digits, _ and :, not starting with a digit or __")
            return v

    async def on_start(self) -> None:
        self.samples: dict[str, float] = {}  # topic ("" for none) -> value: read by /api/metrics

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        p = msg.get("payload")
        if isinstance(p, bool):
            p = int(p)
        if not isinstance(p, int | float) or not math.isfinite(p):
            raise ValueError(f"payload: a number, got {p!r}")
        topic = str(msg.get("topic") or "")[:200]
        if topic not in self.samples and len(self.samples) >= MAX_SERIES:
            raise ValueError(f"at most {MAX_SERIES} topics per metric")
        self.samples[topic] = float(p)
        self.status("green", f"{p:g}" + (f" · {len(self.samples)} series" if len(self.samples) > 1 else ""))
        await send(msg)


def _label(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def exposition(runtime: Any, version: str) -> str:
    """The Prometheus text format of Wirefly's numbers and of the Metric nodes' values."""
    out = [
        "# HELP wirefly_info Wirefly's version.",
        "# TYPE wirefly_info gauge",
        f'wirefly_info{{version="{_label(version)}"}} 1',
        "# HELP wirefly_uptime_seconds Seconds since Wirefly started.",
        "# TYPE wirefly_uptime_seconds gauge",
        f"wirefly_uptime_seconds {time.time() - runtime.started:.0f}",
        "# HELP wirefly_deploys_total Deploys since Wirefly started.",
        "# TYPE wirefly_deploys_total counter",
        f"wirefly_deploys_total {runtime.rev}",
        "# HELP wirefly_nodes Nodes running.",
        "# TYPE wirefly_nodes gauge",
        f"wirefly_nodes {len(runtime.nodes)}",
    ]
    for name, what, counts in (
        ("wirefly_messages_sent_total", "Messages sent by a node.", runtime.sent_count),
        ("wirefly_node_errors_total", "Errors raised by a node.", runtime.error_count),
    ):
        out += [f"# HELP {name} {what}", f"# TYPE {name} counter"]
        for node_id, node in runtime.nodes.items():
            labels = f'node="{_label(node_id)}",type="{_label(node.type)}",name="{_label(node.name or "")}"'
            out.append(f"{name}{{{labels}}} {counts.get(node_id, 0)}")
    families: dict[str, list[Metric]] = {}
    for node in runtime.nodes.values():
        if isinstance(node, Metric):
            families.setdefault(node.config.metric, []).append(node)
    for metric, nodes in sorted(families.items()):
        name = f"wirefly_flow_{metric}"
        first = nodes[0].config
        out += [f"# HELP {name} {first.help or 'A value of a Wirefly flow.'}", f"# TYPE {name} {first.kind}"]
        for node in nodes:
            for topic, v in node.samples.items():
                label = f'{{{node.config.label_name}="{_label(topic)}"}}' if topic else ""
                out.append(f"{name}{label} {int(v) if v.is_integer() and abs(v) < 2**53 else repr(v)}")
    return "\n".join(out) + "\n"


NODES = [Metric]
