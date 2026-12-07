"""HTML parser node: picks the elements of an HTML page with CSS selectors."""

from __future__ import annotations

import copy
from typing import Any, Literal

from bs4 import BeautifulSoup, Tag
from pydantic import Field
from soupsieve import SelectorSyntaxError

from ..node import Msg, Node, SendFn, new_msgid
from ._props import get_prop, set_prop
from ._seq import new_parts
from .parser import as_text

Output = Literal["html", "text", "attributes"]
Send = Literal["a single array", "one message per element"]


class Html(Node):
    """Picks the elements of an HTML page with CSS selectors and sends their content.

    Takes an HTML page (from an HTTP request, a file or a web page) and sends, for each element matching a
    CSS selector, its inner HTML, its text or its attributes.

    ### Inputs
    - `payload` (or **Property**) — the HTML text (or bytes) to read.

    ### Outputs
    - **Output** — the same message, with the result in `msg.payload`: one array, or one message per element
      (see **Send**).

    ### Configuration
    - **Property** — the property holding the HTML: `msg.payload` (default) or a nested path such as `msg.data.page`.
    - **Selector** — the CSS selector of the elements to pick, for example `li`, `.price`, `#main a` or
      `div > p:nth-child(2)`. Required.
    - **Output** — what to send for each element: `html` (default) its inner HTML, `text` its text without
      the tags, `attributes` an object of its attributes.
    - **Send** — `a single array` (default): one message whose payload is the array of the results, `[]` when
      nothing matches. `one message per element`: one message per element, with `msg.parts`; nothing is sent
      when nothing matches.

    ### Details
    - Broken HTML is read as far as possible. An empty or invalid selector, or a payload that is not text,
      is an error: the message is dropped and a Catch node gets the error.
    - Attributes that hold several values, such as `class`, are joined with a space: `class="a b"` gives `"a b"`.
    - With **Send** set to `one message per element`, each message carries `msg.parts` in Node-RED's format
      (`index` from 0, `count`, `type` `array`), so a Join node can rebuild the array.
    - Example: the page `<ul><li class="a b">One <b>1</b></li><li>Two</li></ul>` with the selector `li`
      gives `["One <b>1</b>", "Two"]` for **Output** `html`, and `["One 1", "Two"]` for `text`.
    """

    type = "html"
    label = "HTML"
    icon = "code-xml"
    category = "parser"
    description = "Picks the elements of an HTML page with CSS selectors."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        property: str = Field(default="msg.payload", title="Property")
        selector: str = Field(default="", title="Selector")
        output: Output = Field(default="html", title="Output")
        send: Send = Field(default="a single array", title="Send")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        cfg = self.config
        if not cfg.selector.strip():
            raise ValueError("the HTML parser needs a CSS selector")
        text = as_text(get_prop(msg, cfg.property))
        if text is None:
            raise ValueError(f"{cfg.property} is not text: the HTML parser needs HTML text (or bytes)")
        values = [self._value(el) for el in self._select(text, cfg.selector)]

        if cfg.send == "a single array":
            set_prop(msg, "msg.payload", values)
            await send(msg)
            return
        seq_id, count = new_msgid(), len(values)
        for index, value in enumerate(values):
            out = copy.deepcopy(msg)
            set_prop(out, "msg.payload", value)
            out["parts"] = new_parts(seq_id, index, count, "array")
            await send(out)

    def _select(self, text: str, selector: str) -> list[Tag]:
        soup = BeautifulSoup(text, "html.parser")
        try:
            return list(soup.select(selector))
        except (SelectorSyntaxError, NotImplementedError, ValueError) as exc:  # bad or unsupported selector
            raise ValueError(f"invalid CSS selector {selector!r}: {exc}") from exc

    def _value(self, el: Tag) -> Any:
        if self.config.output == "text":
            return el.get_text()
        if self.config.output == "attributes":
            return {k: " ".join(v) if isinstance(v, list) else v for k, v in el.attrs.items()}
        return "".join(str(child) for child in el.contents)


NODES = [Html]
