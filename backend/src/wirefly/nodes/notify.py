"""Notify node: a push notification on the phones and browsers subscribed in Settings → Notifications."""

from typing import Any, Literal

import jinja2
from pydantic import Field

from wirefly.node import Msg, Node, SendFn, show_if
from wirefly.push import service

_ENV = jinja2.Environment(autoescape=False, undefined=jinja2.ChainableUndefined)


class Notify(Node):
    """Sends a push notification to the phones and browsers subscribed to this Wirefly.

    A device subscribes in **Settings → Notifications** (on an iPhone, from Wirefly added to the Home
    Screen). No outside service or account is needed: Wirefly encrypts the notification for each device
    and hands it to the device's own push service (Apple, Google, Mozilla).

    ### Inputs
    - Any message. Its properties can be used in **Title** and **Text** (`{{ payload }}`, `{{ topic }}`…).
    - `msg.title`, `msg.url`, `msg.to` — when set, they replace **Title**, **Open** and **To**.

    ### Outputs
    - **Output** — the same message, with `msg.push` = `{sent, failed, removed}`: how many devices got it,
      how many could not be reached, how many were forgotten because they had unsubscribed.

    ### Configuration
    - **Title** — the notification's title (a Jinja2 template). Default: `Wirefly`.
    - **Text** — its text (a Jinja2 template). Default: `{{ payload }}`.
    - **To** — `all` subscribed devices, or only those of some **accounts or device names** (comma-separated).
    - **Accounts or devices** — with **To** set to `some`: e.g. `alice, kitchen tablet`.
    - **Open** — the page a tap on the notification opens: `/` (the dashboard, default), a dashboard page
      `/#/dashboard/<page>`, or any URL.
    - **Replace earlier** — a tag: a new notification with the same tag replaces the one still shown
      (e.g. `door`). Empty: each one is kept.
    - **Urgent** — asks the phone to deliver it at once, even when saving battery.

    ### Details
    - The text is cut at 1000 characters; a notification is at most about 3 KB.
    - A device that has unsubscribed, or whose app was removed, is forgotten at the first notification
      that cannot reach it.
    - With no device subscribed, the node shows a yellow status and the message goes on with
      `msg.push.sent` = 0.
    - Browsers only allow notifications on a site reached over HTTPS (or `localhost`).
    """

    type = "notify"
    label = "Notify"
    category = "common"
    icon = "bell-ring"
    description = "Sends a push notification to subscribed phones and browsers."
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        title: str = Field(default="Wirefly", title="Title", max_length=500, json_schema_extra={"format": "template"})
        body: str = Field(default="{{ payload }}", title="Text", max_length=2000, json_schema_extra={"format": "template"})
        to: Literal["all", "some"] = Field(default="all", title="To")
        recipients: str = Field(
            default="", title="Accounts or devices", max_length=1000, json_schema_extra=show_if(to="some")
        )
        url: str = Field(default="/", title="Open", max_length=1000)
        tag: str = Field(default="", title="Replace earlier", max_length=100)
        urgent: bool = Field(default=False, title="Urgent")

    async def on_start(self) -> None:
        self._title = _ENV.from_string(self.config.title)
        self._body = _ENV.from_string(self.config.body)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        push = service(self._rt)
        to: Any = msg.get("to")
        if isinstance(to, str):
            names: list[str] | None = to.split(",")
        elif isinstance(to, list):
            names = [str(t) for t in to]
        else:
            names = self.config.recipients.split(",") if self.config.to == "some" else None
        if names is not None and not any(n.strip() for n in names):
            raise ValueError("To: no account or device named")
        devices = push.chosen(names)
        title = str(msg["title"]) if isinstance(msg.get("title"), str) else self._title.render(msg)
        url = str(msg["url"]) if isinstance(msg.get("url"), str) else self.config.url
        note = {"title": title.strip()[:200] or "Wirefly", "body": self._body.render(msg).strip()[:1000], "url": url or "/"}
        if self.config.tag:
            note["tag"] = self.config.tag
        if not devices:
            self.status("yellow", "no device subscribed" if not push.devices else "no device matches To")
            msg["push"] = {"sent": 0, "failed": 0, "removed": 0}
            await send(msg)
            return
        result = await push.send(note, devices, urgency="high" if self.config.urgent else "normal")
        msg["push"] = {"sent": result.sent, "failed": result.failed, "removed": result.removed}
        if result.failed and not result.sent:
            self.status("red", f"{result.failed} device(s) not reached")
        else:
            self.status("green" if not result.failed else "yellow", f"sent to {result.sent}" + (f", {result.failed} failed" if result.failed else ""))
        await send(msg)


NODES = [Notify]
