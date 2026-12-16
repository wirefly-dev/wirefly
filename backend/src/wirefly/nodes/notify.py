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
    1. **Sent** — the same message, with `msg.push` = `{sent, failed, removed, id}`: how many devices got
       it, how many could not be reached, how many were forgotten because they had unsubscribed, and the
       notification's id.
    2. **Button** — a tap on one of the notification's **Buttons**: `msg.payload` is the button's text,
       `msg.topic` the notification's tag (or its title), `msg.by` the account that tapped it (when
       signed in), `msg.device` the device's name, `msg.notification` = `{id, title, body, url, tag}`.

    ### Configuration
    - **Title** — the notification's title (a Jinja2 template). Default: `Wirefly`.
    - **Text** — its text (a Jinja2 template). Default: `{{ payload }}`.
    - **To** — `all` subscribed devices, or only those of some **accounts or device names** (comma-separated).
    - **Accounts or devices** — with **To** set to `some`: e.g. `alice, kitchen tablet`.
    - **Open** — the page a tap on the notification opens: `/` (the dashboard, default), a dashboard page
      `/#/dashboard/<page>`, or any URL.
    - **Replace earlier** — a tag: a new notification with the same tag replaces the one still shown
      (e.g. `door`). Empty: each one is kept.
    - **Buttons** — up to two buttons on the notification, comma-separated (e.g. `Open the gate, Ignore`).
      A tap sends a message on the **Button** output, without opening Wirefly. `msg.buttons` (a list)
      replaces them.
    - **Urgent** — asks the phone to deliver it at once, even when saving battery.

    ### Details
    - The text is cut at 1000 characters; a notification is at most about 3 KB.
    - A device that has unsubscribed, or whose app was removed, is forgotten at the first notification
      that cannot reach it.
    - With no device subscribed, the node shows a yellow status and the message goes on with
      `msg.push.sent` = 0.
    - Browsers only allow notifications on a site reached over HTTPS (or `localhost`).
    - Buttons show on Android and on desktop Chrome and Edge. An iPhone, and Firefox, show the notification
      without them: a tap opens **Open** as usual.
    - The last 100 notifications are listed on the dashboard (the bell), each account seeing those sent to
      its devices; with them, who tapped which button.
    """

    type = "notify"
    label = "Notify"
    category = "common"
    icon = "bell-ring"
    description = "Sends a push notification to subscribed phones and browsers."
    inputs = 1
    outputs = 2
    output_labels = ["sent", "button"]

    class Config(Node.Config):
        title: str = Field(default="Wirefly", title="Title", max_length=500, json_schema_extra={"format": "template"})
        body: str = Field(default="{{ payload }}", title="Text", max_length=2000, json_schema_extra={"format": "template"})
        to: Literal["all", "some"] = Field(default="all", title="To")
        recipients: str = Field(
            default="", title="Accounts or devices", max_length=1000, json_schema_extra=show_if(to="some")
        )
        url: str = Field(default="/", title="Open", max_length=1000)
        tag: str = Field(default="", title="Replace earlier", max_length=100)
        buttons: str = Field(default="", title="Buttons", max_length=200)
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
            msg["push"] = {"sent": 0, "failed": 0, "removed": 0, "id": ""}
            await send(msg)
            return
        given = msg.get("buttons")
        buttons = [str(b) for b in given] if isinstance(given, list) else self.config.buttons.split(",")
        result, record = await push.notify(
            note, devices, actions=buttons, node=self.id, urgency="high" if self.config.urgent else "normal"
        )
        msg["push"] = {"sent": result.sent, "failed": result.failed, "removed": result.removed, "id": record["id"]}
        bus = getattr(self._rt, "bus", None)  # the dashboards' bell (not in the test harness)
        if result.sent and bus is not None:
            bus.emit({"t": "notified", "id": record["id"]})
        if result.failed and not result.sent:
            self.status("red", f"{result.failed} device(s) not reached")
        else:
            self.status("green" if not result.failed else "yellow", f"sent to {result.sent}" + (f", {result.failed} failed" if result.failed else ""))
        await send(msg)

    async def on_answer(self, record: dict[str, Any], answer: dict[str, Any]) -> None:
        """A tap on one of this node's notification buttons (POST /api/account/push/answer)."""
        msg = self.new_message(answer["action"], record.get("tag") or record.get("title", ""))
        msg["by"] = answer["by"]
        msg["device"] = answer["device"]
        msg["notification"] = {k: record.get(k, "") for k in ("id", "title", "body", "url", "tag")}
        await self.send(msg, output=1)


NODES = [Notify]
