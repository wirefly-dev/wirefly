"""Nodes of the desktop app: they talk to the computer Wirefly runs on.

They are registered only by `wirefly-desktop` (a server has no screen); a flow using them
still loads on a server, where they show "desktop app only".
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator

from ..jsonutil import dumps
from ..node import NODE_FAILURES, Msg, Node, SendFn
from .system import MAX_PENDING_NOTIFICATIONS, DesktopSystem, Shortcut, system_of

MAX_BUTTONS = 3
MAX_BUTTON_LABEL = 40


def as_text(value: Any) -> str:
    """A payload as text: strings as is, bytes decoded, None empty, anything else as JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    return dumps(value)


class _DesktopNode(Node):
    @property
    def system(self) -> DesktopSystem:
        return system_of(self._rt)


# =========================================================================== Hotkey


class Hotkey(_DesktopNode):
    """Starts a flow when a global keyboard shortcut is pressed.

    The shortcut works in any application, even when the Wirefly window is closed (the app keeps
    running in the system tray).

    ### Outputs
    - **Output** — one message per key press: `payload` is the shortcut (e.g. `Ctrl+Alt+B`) and
      `topic` is the node's name.

    ### Configuration
    - **Shortcut** — modifiers and one key joined by `+`, e.g. `Ctrl+Alt+B`, `Super+Shift+F5`,
      `Ctrl+Space`. Modifiers: `Ctrl`, `Alt`, `Shift`, `Super` (also `Cmd` / `Win`). Keys: a letter,
      a digit, `F1`–`F24`, `Space`, `Enter`, `Tab`, `Esc`, `Backspace`, `Delete`, `Insert`, `Home`,
      `End`, `PageUp`, `PageDown`, arrows (`Up`…), `Print`, `Pause`. At least one modifier is
      required, except for function keys. Default `Ctrl+Alt+B`.
    - **Description** — what the shortcut does, shown by the system's shortcut settings.
      Default: `Wirefly: ` followed by the shortcut.

    ### Details
    - **Linux** uses the desktop's *GlobalShortcuts* portal (KDE, GNOME 48 and later, Hyprland…).
      KDE and GNOME ask once to confirm the shortcut. **Hyprland** does not assign keys itself:
      the status under the node gives the name to bind, e.g. for `Ctrl+Alt+B`, in `hyprland.conf`:
      `bind = CTRL ALT, B, global, dev.wirefly.Wirefly:ctrl-alt-b`, or with a Lua config:
      `hl.bind("CTRL + ALT + B", hl.dsp.global("dev.wirefly.Wirefly:ctrl-alt-b"))`.
      The status turns green at the first key press.
    - **macOS** asks to allow Wirefly in *System Settings › Privacy & Security › Accessibility*
      the first time; the status says so until it is allowed.
    - Several Hotkey nodes may use the same shortcut: each one fires.
    - Status: yellow `registering…`, green with the key when active, yellow with an
      instruction when something is left to do, red when shortcuts are not available.
    """

    type = "desktop-hotkey"
    label = "Hotkey"
    category = "desktop"
    icon = "keyboard"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        shortcut: str = Field(default="Ctrl+Alt+B", title="Shortcut")
        description: str = Field(default="", title="Description", max_length=200)

        @field_validator("shortcut")
        @classmethod
        def _check(cls, value: str) -> str:
            return Shortcut.parse(value).label

    _reg: Any = None

    async def on_start(self) -> None:
        shortcut = Shortcut.parse(self.config.shortcut)
        self._reg = self.system.hotkeys.register(shortcut, self.config.description, self._pressed, self.status)

    def _pressed(self) -> None:
        if self._reg is None:  # stopped meanwhile
            return
        self.create_task(self.send(self.new_message(self.config.shortcut, self.config.name, shortcut=self.config.shortcut)))

    async def on_stop(self) -> None:
        if self._reg is not None:
            self.system.hotkeys.unregister(self._reg)
            self._reg = None


# ====================================================================== Notification


class Notify(_DesktopNode):
    """Shows a desktop notification.

    ### Inputs
    - **Input** — `payload` is the text of the notification. Text is shown as is; numbers, lists
      and objects as JSON. `msg.title` (or the **Title** setting) is its title.

    ### Outputs
    - **Output** — when the notification is clicked or one of its buttons is pressed: the
      incoming message, with `payload` and `action` set to the button's label (`click` for a
      click on the notification itself) and `button` to the button's index (`0`, `1`… or `null`).

    ### Configuration
    - **Title** — title of the notification. Empty (default): `msg.title`, else `msg.topic`,
      else `Wirefly`.
    - **Buttons** — up to 3 button labels separated by commas, e.g. `Snooze, Done`. Empty by default.
    - **Urgency** — `low`, `normal` (default) or `critical`. Critical notifications usually stay
      until dismissed.
    - **Timeout** — seconds before the notification disappears; `0` (default) lets the system decide.

    ### Details
    - **Linux** uses the notification service of the desktop (mako, dunst, swaync, GNOME, KDE…);
      buttons and clicks need a service that supports actions.
    - **macOS** shows the notification without buttons, and clicks are not reported.
    - A failure (no notification service…) is an error that a Catch node can handle.
    - Clicks are reported while the node runs: after a redeploy, older notifications no longer answer.
    """

    type = "desktop-notify"
    label = "Notification"
    category = "desktop"
    icon = "bell"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        title: str = Field(default="", title="Title", max_length=200)
        buttons: str = Field(default="", title="Buttons")
        urgency: Literal["low", "normal", "critical"] = Field(default="normal", title="Urgency")
        timeout: float = Field(default=0, ge=0, le=3600, title="Timeout")

        @field_validator("buttons")
        @classmethod
        def _check_buttons(cls, value: str) -> str:
            labels = button_labels(value)
            if len(labels) > MAX_BUTTONS:
                raise ValueError(f"at most {MAX_BUTTONS} buttons")
            if any(len(label) > MAX_BUTTON_LABEL for label in labels):
                raise ValueError(f"a button label has at most {MAX_BUTTON_LABEL} characters")
            return value

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._callbacks: list[Any] = []  # click handlers of the notifications shown
        self._running = True

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        title = self.config.title or msg.get("title") or msg.get("topic") or "Wirefly"
        buttons = button_labels(self.config.buttons)

        def clicked(key: str) -> None:
            if not self._running:  # an old notification clicked after a redeploy
                return
            index = int(key) if key.isascii() and key.isdigit() and int(key) < len(buttons) else None
            action = buttons[index] if index is not None else "click"
            self.create_task(send({**msg, "payload": action, "action": action, "button": index}))

        await self.system.notify(
            as_text(title), as_text(msg.get("payload")), buttons, self.config.urgency, self.config.timeout, clicked
        )
        self._callbacks.append(clicked)
        del self._callbacks[:-MAX_PENDING_NOTIFICATIONS]

    async def on_start(self) -> None:
        self._running = True

    async def on_stop(self) -> None:
        self._running = False
        for cb in self._callbacks:
            self.system.forget(cb)
        self._callbacks.clear()


def button_labels(text: str) -> list[str]:
    return [b.strip() for b in text.split(",") if b.strip()]


# ========================================================================= Clipboard


class Clipboard(_DesktopNode):
    """Writes the incoming payload to the clipboard, or reads the clipboard into the message.

    ### Inputs
    - **Input** — in `write` mode, `payload` is the text to copy: text as is, numbers, lists and
      objects as JSON, `null` empties the clipboard. In `read` mode, any message.

    ### Outputs
    - **Output** — the message, passed on after the clipboard is written; in `read` mode with
      `payload` set to the text of the clipboard (empty when it holds no text).

    ### Configuration
    - **Mode** — `write` (default) copies the payload; `read` reads the clipboard.

    ### Details
    - Text only: images and files on the clipboard read as empty text.
    - **Linux** needs `wl-clipboard` on Wayland, `xclip` on X11. **macOS** uses `pbcopy` / `pbpaste`.
    - A failure (tool missing…) is an error that a Catch node can handle.
    """

    type = "desktop-clipboard"
    label = "Clipboard"
    category = "desktop"
    icon = "clipboard"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        mode: Literal["write", "read"] = Field(default="write", title="Mode")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        clipboard = self.system.clipboard()
        if self.config.mode == "write":
            await clipboard.write(as_text(msg.get("payload")))
            await send(msg)
        else:
            await send({**msg, "payload": await clipboard.read()})


class ClipboardWatch(_DesktopNode):
    """Sends a message each time text is copied to the clipboard.

    ### Outputs
    - **Output** — `payload` is the new text of the clipboard; `topic` is the node's name.

    ### Configuration
    - **Ignore empty** — do not send when the clipboard is emptied or holds no text (images…).
      On by default.

    ### Details
    - What the clipboard holds when the flow starts is not sent: only changes.
    - Copying the same text again is not a change.
    - A Clipboard node writing what this node sends would loop: changing the text breaks the loop.
    - **Linux** needs `wl-clipboard` on Wayland (changes are reported at once) or `xclip` on X11
      (checked twice a second). **macOS** checks twice a second.
    - Status: green `watching`, red when the clipboard is not available.
    """

    type = "desktop-clipboard-watch"
    label = "Clipboard watch"
    category = "desktop"
    icon = "clipboard-list"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        ignore_empty: bool = Field(default=True, title="Ignore empty")

    _clipboard: Any = None

    async def on_start(self) -> None:
        try:
            self._clipboard = self.system.clipboard()
        except RuntimeError as e:
            self.status("red", str(e))
            return
        self._clipboard.watch(self._changed)
        self.status("green", "watching")

    def _changed(self, text: str) -> None:
        if self._clipboard is None:  # stopped meanwhile
            return
        if text or not self.config.ignore_empty:
            self.create_task(self.send(self.new_message(text, self.config.name)))

    async def on_stop(self) -> None:
        if self._clipboard is not None:
            await self._clipboard.unwatch(self._changed)
            self._clipboard = None




class _FeedNode(_DesktopNode):
    """A node fed by a shared OS event source (see sources.Feed)."""

    ok_text = "watching"
    _feed: Any = None
    _listener: Any = None

    def feed(self) -> Any:
        raise NotImplementedError

    async def on_start(self) -> None:
        try:
            self._feed = self.feed()
        except RuntimeError as e:
            self.status("red", str(e))
            return
        if not self._feed.error:
            self.status("green", self.ok_text)
        self._listener = self._feed.listen(self._on_event, self._on_error, self._on_current)

    def _on_error(self, message: str | None) -> None:
        self.status("red", message) if message else self.status("green", self.ok_text)

    def _on_event(self, value: Any) -> None:
        if self._listener is not None:
            self.on_event(value)

    def on_event(self, value: Any) -> None:
        raise NotImplementedError

    def _on_current(self, value: Any) -> None:
        if self._listener is not None or self._feed is not None:
            self.on_current(value)

    def on_current(self, value: Any) -> None:
        """The state when the source starts (not sent): e.g. shown in the status."""

    async def on_stop(self) -> None:
        if self._listener is not None:
            listener, self._listener = self._listener, None
            await self._feed.unlisten(listener)


def _report(node: Node, msg: Msg) -> Any:
    """Decorator-like helper: run a message's background work, reporting errors with that message."""

    async def wrap(coro: Any) -> None:
        try:
            await coro
        except NODE_FAILURES as exc:
            node._rt.report_error(node, exc, msg)

    return wrap


# =============================================================================== Ask


class Ask(_DesktopNode):
    """Asks the user a question in a small window and sends the answer into the flow.

    ### Inputs
    - **Input** — opens the dialog. `payload` is the question, unless **Message** is set; `msg.title`
      (or **Title**) is its title. Several questions can be open at once.

    ### Outputs
    1. **Answer** — the incoming message, with `payload` set to the label of the button pressed,
       `button` to its index (`0` for the first one) and, with **Text field** on, `answer` to the text typed.
    2. **No answer** — the incoming message when the window is closed or the time is up, with `reason`
       set to `closed` or `timeout`.

    ### Configuration
    - **Title** — title of the dialog. Empty (default): `msg.title`, else `msg.topic`, else `Wirefly`.
    - **Message** — the question. Empty (default): the payload (text as is, anything else as JSON).
    - **Buttons** — 1 to 4 labels separated by commas; the first one is the main button, chosen by
      Enter. Default `OK, Cancel`.
    - **Text field** — also ask for a text (off by default).
    - **Default text** — what the text field holds at first.
    - **Timeout** — seconds before the question gives up (output 2, `reason` `timeout`); `0` (default)
      waits forever.

    ### Details
    - Escape or closing the window answers on output 2 with `reason` `closed`.
    - Stopping the flow (redeploy) closes the open questions without answering.
    """

    type = "desktop-ask"
    label = "Ask"
    category = "desktop"
    icon = "message-circle-question-mark"
    inputs = 1
    outputs = 2
    output_labels = ["answer", "no answer"]

    class Config(Node.Config):
        title: str = Field(default="", title="Title", max_length=200)
        message: str = Field(default="", title="Message", max_length=5000)
        buttons: str = Field(default="OK, Cancel", title="Buttons")
        text_input: bool = Field(default=False, title="Text field")
        default_text: str = Field(default="", title="Default text", max_length=2000)
        timeout: float = Field(default=0, ge=0, le=86400, title="Timeout")

        @field_validator("buttons")
        @classmethod
        def _check_buttons(cls, value: str) -> str:
            labels = button_labels(value)
            if not 1 <= len(labels) <= 4:
                raise ValueError("between 1 and 4 buttons")
            if any(len(label) > MAX_BUTTON_LABEL for label in labels):
                raise ValueError(f"a button label has at most {MAX_BUTTON_LABEL} characters")
            return value

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        dialogs = self.system.dialogs  # fails now, as a message error, without the desktop window
        title = as_text(self.config.title or msg.get("title") or msg.get("topic") or "Wirefly")
        message = self.config.message or as_text(msg.get("payload"))
        buttons = button_labels(self.config.buttons)
        self.create_task(_report(self, msg)(self._ask(dialogs, msg, send, title, message, buttons)))

    async def _ask(self, dialogs: Any, msg: Msg, send: SendFn, title: str, message: str, buttons: list[str]) -> None:
        answer = await dialogs.ask(title, message, buttons, self.config.text_input, self.config.default_text, self.config.timeout)
        if answer.button is not None and not 0 <= answer.button < len(buttons):
            answer.button, answer.reason = None, "closed"
        if answer.button is None:
            await send({**msg, "reason": answer.reason or "closed"}, 1)
            return
        out = {**msg, "payload": buttons[answer.button], "button": answer.button}
        if self.config.text_input:
            out["answer"] = answer.text or ""
        await send(out, 0)


# =========================================================================== Session


class Session(_FeedNode):
    """Sends a message when the screen locks or unlocks, and when the computer sleeps or wakes.

    ### Outputs
    - **Output** — `payload` is the event: `lock`, `unlock`, `sleep` or `wake`; `topic` is the node's name.

    ### Configuration
    - **Lock** — send when the screen is locked. On by default.
    - **Unlock** — send when the screen is unlocked. On by default.
    - **Sleep** — send just before the computer goes to sleep. On by default.
    - **Wake** — send when it wakes up. On by default.

    ### Details
    - **Linux** uses systemd-logind: locking is seen when the screen locker reports it (GNOME, KDE,
      hyprlock, `loginctl lock-session`…).
    - **macOS** reports lock, unlock and wake; `sleep` is not available.
    - A `sleep` message has little time to act: the computer is about to suspend.
    - Status: green `watching`, red when the events are not available.
    """

    type = "desktop-session"
    label = "Session"
    category = "desktop"
    icon = "lock"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        lock: bool = Field(default=True, title="Lock")
        unlock: bool = Field(default=True, title="Unlock")
        sleep: bool = Field(default=True, title="Sleep")
        wake: bool = Field(default=True, title="Wake")

    def feed(self) -> Any:
        return self.system.session()

    def on_event(self, value: Any) -> None:
        if value in ("lock", "unlock", "sleep", "wake") and getattr(self.config, value):
            self.create_task(self.send(self.new_message(value, self.config.name)))


# ============================================================================== Open


class Open(_DesktopNode):
    """Opens a web address, a file or a folder with its default application.

    ### Inputs
    - **Input** — `payload` is what to open, unless **Target** is set.

    ### Outputs
    - **Output** — the message, passed on once the application is launched.

    ### Configuration
    - **Target** — a URL (`https://…`, `mailto:…`), or the path of a file or folder. A relative path is
      relative to the project folder; `~` is the home folder. Empty (default): the payload.

    ### Details
    - **Linux** uses `xdg-open`, **macOS** `open`.
    - An empty target, or a file that does not exist, is an error that a Catch node can handle.
    """

    type = "desktop-open"
    label = "Open"
    category = "desktop"
    icon = "external-link"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        target: str = Field(default="", title="Target", max_length=4096)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        target = (self.config.target or as_text(msg.get("payload"))).strip()
        if not target:
            raise ValueError("nothing to open: set Target, or send the URL or path as payload")
        if "://" not in target and not target.startswith(("mailto:", "tel:")):
            path = Path(os.path.expanduser(target))
            if not path.exists():
                raise FileNotFoundError(f"{target!r} does not exist")
            target = str(path.resolve())
        await self.system.open(target)
        await send(msg)


# ======================================================================== Keep awake


class KeepAwake(_DesktopNode):
    """Keeps the computer awake while asked to.

    ### Inputs
    - **Input** — a truthy `payload` (`true`, `1`, `"on"`…) keeps the computer awake; a falsy one
      (`false`, `0`, `""`, `"off"`, `null`) lets it sleep again.

    ### Configuration
    - **Prevent** — `sleep` (default): the computer does not suspend, the screen may still turn off;
      `screen`: the screen stays on too.
    - **Reason** — shown by the system to explain what blocks sleep. Default: `Wirefly flow`.

    ### Details
    - **Linux** uses `systemd-inhibit` (respected by GNOME, KDE, hypridle…); **macOS** `caffeinate`.
    - Stopping the flow (redeploy) or quitting Wirefly lets the computer sleep again.
    - Status: green `keeping awake` or grey `off`.
    """

    type = "desktop-keep-awake"
    label = "Keep awake"
    category = "desktop"
    icon = "coffee"
    inputs = 1
    outputs = 0

    class Config(Node.Config):
        what: Literal["sleep", "screen"] = Field(default="sleep", title="Prevent")
        reason: str = Field(default="", title="Reason", max_length=200)

    _inhibitor: Any = None

    async def on_start(self) -> None:
        self.status("grey", "off")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if truthy(msg.get("payload")):
            if self._inhibitor is None:
                self._inhibitor = self.system.inhibitor()
            await self._inhibitor.start(self.config.what, self.config.reason or "Wirefly flow")
            self.status("green", "keeping awake")
        else:
            await self._release()
            self.status("grey", "off")

    async def _release(self) -> None:
        if self._inhibitor is not None:
            await self._inhibitor.stop()

    async def on_stop(self) -> None:
        await self._release()
        self._inhibitor = None


def truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "off", "no")
    return bool(value)


# ======================================================================== Active app


class ActiveApp(_FeedNode):
    """Sends a message when another application comes to the front.

    ### Inputs
    - **Input** — any message: sends the current application right away.

    ### Outputs
    - **Output** — `payload` is `{"app": …, "title": …}`: the application (its window class on Linux,
      its name on macOS) and the window title; `topic` is the node's name. Both are empty when no
      window has the focus.

    ### Configuration
    - **Title changes** — also send when the title of the window changes (another tab, another
      document…). Off by default: only a change of application is sent.

    ### Details
    - Available on **Hyprland**, **X11** (with `xprop`) and **macOS** (no window titles there).
    - The application at start is not sent: only changes.
    - Status: green `watching`, red when not available on this desktop.
    """

    type = "desktop-active-app"
    label = "Active app"
    category = "desktop"
    icon = "app-window"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        titles: bool = Field(default=False, title="Title changes")

    def feed(self) -> Any:
        return self.system.active_app()

    def on_event(self, value: Any) -> None:
        if not isinstance(value, dict):
            return
        before = self._feed.previous if isinstance(self._feed.previous, dict) else {}
        if self.config.titles or value.get("app") != before.get("app"):
            self.create_task(self.send(self.new_message(dict(value), self.config.name)))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self._feed is None:
            raise RuntimeError("the active app is not available")
        current = self._feed.current if self._feed.has_current else {"app": "", "title": ""}
        await send({**msg, "payload": dict(current)})


# ============================================================================== Idle


class Idle(_DesktopNode):
    """Sends a message when nobody has used the computer for a while, and when someone is back.

    ### Outputs
    - **Output** — `payload` is `idle` after **Minutes** without keyboard or mouse activity, then
      `active` at the next activity; `topic` is the node's name.

    ### Configuration
    - **Minutes** — how long without activity counts as idle (0.1 to 1440). Default `5`.

    ### Details
    - **Linux (Wayland)** asks the compositor (KDE, GNOME 47+, Hyprland, sway…). Watching a video
      may count as activity, as for the screen saver. **X11** needs `xprintidle`; **macOS** works as is.
    - Status: green with the delay, red when idle time is not available.
    """

    type = "desktop-idle"
    label = "Idle"
    category = "desktop"
    icon = "moon"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        minutes: float = Field(default=5, ge=0.1, le=1440, title="Minutes")

    _handle: Any = None

    async def on_start(self) -> None:
        monitor = self.system.idle()
        token = self._token = object()  # callbacks of an older watch must not fire for this one
        try:
            self._handle = await monitor.watch(
                self.config.minutes * 60, lambda: self._fire("idle", token), lambda: self._fire("active", token)
            )
        except RuntimeError as e:
            self.status("red", str(e))
            return
        self.status("green", f"idle after {self.config.minutes:g} min")

    _token: Any = None

    def _fire(self, state: str, token: Any) -> None:
        if self._handle is not None and token is self._token:
            self.status("yellow" if state == "idle" else "green", "idle" if state == "idle" else f"idle after {self.config.minutes:g} min")
            self.create_task(self.send(self.new_message(state, self.config.name)))

    async def on_stop(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            await self.system.idle().unwatch(handle)


# ============================================================================= Power


class Power(_FeedNode):
    """Sends a message when the power source or the battery level changes.

    ### Inputs
    - **Input** — any message: sends the current power status right away.

    ### Outputs
    - **Output** — `payload` is `{"source": "ac" | "battery", "level": 0–100, "charging": true | false,
      "state": …}`; `level`, `charging` and `state` are `null` without a battery. `topic` is the node's name.

    ### Configuration
    - **Step** — also send each time the battery level crosses a multiple of this many percent
      (1 to 100). Default `10`. A change of power source is always sent.

    ### Details
    - **Linux** uses UPower, **macOS** `pmset`. The status is checked every 10 seconds.
    - The status at start is not sent: only changes.
    - Status: green with the source and level, red when power status is not available.
    """

    type = "desktop-power"
    label = "Power"
    category = "desktop"
    icon = "battery-medium"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        step: int = Field(default=10, ge=1, le=100, title="Step")

    def feed(self) -> Any:
        return self.system.power()

    def on_current(self, value: Any) -> None:
        if isinstance(value, dict):
            self._show(value)

    def _show(self, value: dict[str, Any]) -> None:
        level = value.get("level")
        self.status("green", value["source"] if level is None else f"{value['source']} {level}%")

    def _bucket(self, value: Any) -> Any:
        level = value.get("level")
        return None if level is None else int(level) // self.config.step

    _last_sent: Any = None

    async def on_stop(self) -> None:
        self._last_sent = None
        await super().on_stop()

    def on_event(self, value: Any) -> None:
        if not isinstance(value, dict):
            return
        self._show(value)
        last = self._last_sent if self._last_sent is not None else self._feed.previous
        if not isinstance(last, dict) or value.get("source") != last.get("source") or self._bucket(value) != self._bucket(last):
            self._last_sent = value
            self.create_task(self.send(self.new_message(dict(value), self.config.name)))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self._feed is None or not self._feed.has_current:
            raise RuntimeError(self._feed.error if self._feed and self._feed.error else "the power status is not known yet")
        await send({**msg, "payload": dict(self._feed.current)})


# ============================================================================= Media


class MediaControl(_DesktopNode):
    """Controls the media player: play, pause, next track.

    ### Inputs
    - **Input** — runs the **Command**; with **Command** set to `from payload`, `payload` is the command
      (`play-pause`, `play`, `pause`, `next`, `previous` or `stop`).

    ### Outputs
    - **Output** — the message, passed on with `player` set to the player that got the command.

    ### Configuration
    - **Command** — `play-pause` (default), `play`, `pause`, `next`, `previous`, `stop`, or `from payload`.
    - **Player** — only control players whose name contains this text (e.g. `spotify`, `firefox`).
      Empty (default): the player that is playing, else the first one.

    ### Details
    - **Linux** only for now (MPRIS: Spotify, browsers, mpv, VLC…).
    - No player running, or an unknown command, is an error that a Catch node can handle.
    """

    type = "desktop-media"
    label = "Media control"
    category = "desktop"
    icon = "circle-play"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        command: Literal["play-pause", "play", "pause", "next", "previous", "stop", "from payload"] = Field(
            default="play-pause", title="Command"
        )
        player: str = Field(default="", title="Player", max_length=100)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        command = as_text(msg.get("payload")).strip().lower() if self.config.command == "from payload" else self.config.command
        player = await self.system.mpris().control(command, self.config.player)
        await send({**msg, "player": player})


class NowPlaying(_FeedNode):
    """Sends a message when the media player starts, pauses or changes track.

    ### Inputs
    - **Input** — any message: sends what is playing right away.

    ### Outputs
    - **Output** — `payload` is `{"player", "status", "title", "artist", "album"}`; `status` is `Playing`,
      `Paused` or `Stopped` (`player` is `null` when no player runs). `topic` is the node's name.

    ### Configuration
    - **Player** — only follow players whose name contains this text (e.g. `spotify`). Empty (default):
      the player that is playing, else the first one.

    ### Details
    - **Linux** only for now (MPRIS). Players are checked every second.
    - What plays at start is not sent: only changes.
    - Status: green with the status and title, red when not available.
    """

    type = "desktop-now-playing"
    label = "Now playing"
    category = "desktop"
    icon = "music"
    inputs = 1
    outputs = 1

    class Config(Node.Config):
        player: str = Field(default="", title="Player", max_length=100)

    def feed(self) -> Any:
        return self.system.now_playing(self.config.player)

    def on_current(self, value: Any) -> None:
        if isinstance(value, dict):
            self.status("green", f"{value.get('status', '')}: {value.get('title', '')}".strip(": ")[:60] or "watching")

    def on_event(self, value: Any) -> None:
        if isinstance(value, dict):
            self.on_current(value)
            self.create_task(self.send(self.new_message(dict(value), self.config.name)))

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        if self._feed is not None and self._feed.has_current:
            current = self._feed.current
        else:
            current = await self.system.mpris().now_playing(self.config.player)
        await send({**msg, "payload": dict(current)})


NODES: list[type[Node]] = [
    Hotkey, Notify, Clipboard, ClipboardWatch,
    Ask, Session, Open, KeepAwake, ActiveApp, Idle, Power, MediaControl, NowPlaying,
]  # fmt: skip
