"""Template node: renders a Jinja2 template with the message as context."""

import json
from typing import Literal

import jinja2
import yaml
from pydantic import Field

from wirefly.node import Msg, Node, SendFn


class Template(Node):
    """Renders a Jinja2 template into msg.payload.

    The template is filled in with the message: `{{ payload }}`, `{{ topic }}` and any other property of
    the message can be used. Handy to build a text, a JSON or a YAML document from a value.

    ### Inputs
    - Any message. Its properties are available in the template.

    ### Outputs
    - **Output** — the same message, with `payload` replaced by the rendered result: text, or the parsed
      JSON or YAML value. The other properties are unchanged.

    ### Configuration
    - **Template** — the Jinja2 template. Default: `Temperature is {{ payload }}°C`.
    - **Output as** — `text` (default) keeps the rendered text; `json` parses it as JSON; `yaml` parses it as YAML.

    ### Details
    - A property that does not exist renders as empty text, without error.
    - Objects and lists render as Python text (`{'a': 1}`). Use the `tojson` filter to get JSON:
      `{{ payload | tojson }}`.
    - With **Output as** `json` or `yaml`, a result that is not valid is an error: the message is dropped
      and a Catch node gets the error.
    - A Jinja2 syntax error in **Template** stops the node at deploy time (red status).
    - Example: with **Output as** `json` and the template `{"temp": {{ payload }}, "topic": "{{ topic }}"}`,
      a payload of `21.5` on topic `home/kitchen` gives `payload` = `{"temp": 21.5, "topic": "home/kitchen"}`.
    """

    type = "template"
    label = "Template"
    category = "function"
    icon = "file-text"
    description = "Renders a Jinja2 template into msg.payload."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        template: str = Field(default="Temperature is {{ payload }}°C", title="Template", json_schema_extra={"format": "template"})
        format: Literal["text", "json", "yaml"] = Field(default="text", title="Output as")

    async def on_start(self) -> None:
        self._template = jinja2.Environment(autoescape=False, undefined=jinja2.ChainableUndefined).from_string(self.config.template)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        rendered = self._template.render(msg)
        if self.config.format == "json":
            msg["payload"] = json.loads(rendered)
        elif self.config.format == "yaml":
            msg["payload"] = yaml.safe_load(rendered)
        else:
            msg["payload"] = rendered
        await send(msg)


NODES = [Template]
