"""What the desktop nodes need from the operating system.

- global keyboard shortcuts: the XDG GlobalShortcuts portal on Linux (works on Wayland), pynput elsewhere;
- notifications: the freedesktop D-Bus service on Linux, `osascript` on macOS;
- the clipboard (text): wl-clipboard / xclip on Linux, pbcopy/pbpaste on macOS.

Everything runs on the runtime's asyncio loop. `DesktopSystem` bundles the three and is shared by
the nodes of a runtime (`runtime.services["desktop"]`); each part is created on first use, so
an OS feature that is missing only affects the nodes that need it.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import os
import re
import secrets
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

log = logging.getLogger("wirefly.desktop")

APP_ID = "dev.wirefly.Wirefly"
APP_NAME = "Wirefly"


class DesktopError(RuntimeError):
    """An OS feature is missing or refused: the message is shown to the user as is."""


def linux_session() -> Literal["wayland", "x11", "none"]:
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "none"


async def run(
    *cmd: str, stdin: bytes | None = None, timeout: float = 5, env: dict[str, str] | None = None, output: bool = True
) -> tuple[int, bytes, bytes]:
    """Run a command; (returncode, stdout, stderr). Missing command → DesktopError.

    `output=False` for tools that leave a background process holding their output open
    (wl-copy, xclip keep serving the clipboard): we then only wait for the command itself.
    """
    pipe = asyncio.subprocess.PIPE if output else asyncio.subprocess.DEVNULL
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=pipe,
            stderr=pipe,
            env={**os.environ, **(env or {})},
        )
    except FileNotFoundError as e:
        raise DesktopError(f"{cmd[0]} is not installed") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError as e:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise DesktopError(f"{cmd[0]} did not answer in {timeout:g} s") from e
    return proc.returncode or 0, out, err


# =========================================================================== shortcuts

MODIFIERS = {
    "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "option": "alt", "opt": "alt",
    "shift": "shift",
    "super": "super", "meta": "super", "win": "super", "cmd": "super", "command": "super", "logo": "super",
}  # fmt: skip
MOD_ORDER = ("ctrl", "alt", "shift", "super")
MOD_LABEL = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Super"}
MOD_XDG = {"ctrl": "CTRL", "alt": "ALT", "shift": "SHIFT", "super": "LOGO"}
MOD_PYNPUT = {"ctrl": "<ctrl>", "alt": "<alt>", "shift": "<shift>", "super": "<cmd>"}
HYPR_MASK = {"shift": 1, "ctrl": 4, "alt": 8, "super": 64}

# canonical name -> (label, XDG keysym, pynput name)
NAMED_KEYS: dict[str, tuple[str, str, str]] = {
    "space": ("Space", "space", "<space>"),
    "enter": ("Enter", "Return", "<enter>"),
    "tab": ("Tab", "Tab", "<tab>"),
    "escape": ("Esc", "Escape", "<esc>"),
    "backspace": ("Backspace", "BackSpace", "<backspace>"),
    "delete": ("Delete", "Delete", "<delete>"),
    "insert": ("Insert", "Insert", "<insert>"),
    "home": ("Home", "Home", "<home>"),
    "end": ("End", "End", "<end>"),
    "pageup": ("PageUp", "Prior", "<page_up>"),
    "pagedown": ("PageDown", "Next", "<page_down>"),
    "up": ("Up", "Up", "<up>"),
    "down": ("Down", "Down", "<down>"),
    "left": ("Left", "Left", "<left>"),
    "right": ("Right", "Right", "<right>"),
    "print": ("Print", "Print", "<print_screen>"),
    "pause": ("Pause", "Pause", "<pause>"),
}
KEY_ALIASES = {"esc": "escape", "return": "enter", "del": "delete", "ins": "insert", "pgup": "pageup",
               "pgdn": "pagedown", "pagedn": "pagedown", "printscreen": "print", "prtsc": "print"}  # fmt: skip
for _n in range(1, 25):
    NAMED_KEYS[f"f{_n}"] = (f"F{_n}", f"F{_n}", f"<f{_n}>")


@dataclass(frozen=True)
class Shortcut:
    """A key combination such as Ctrl+Alt+B (letters, digits, F1–F24 and a few named keys)."""

    modifiers: tuple[str, ...]
    key: str  # canonical: "b", "5", "f5", "space"…

    @classmethod
    def parse(cls, text: str) -> Shortcut:
        parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", text.strip())] if text.strip() else []
        if not parts or any(not p for p in parts):
            raise ValueError("a shortcut looks like Ctrl+Alt+B: modifiers and one key joined by +")
        *mods, key = parts
        canon: set[str] = set()
        for m in mods:
            if m not in MODIFIERS:
                raise ValueError(f"unknown modifier {m!r}: use Ctrl, Alt, Shift or Super")
            if MODIFIERS[m] in canon:
                raise ValueError(f"modifier {m!r} given twice")
            canon.add(MODIFIERS[m])
        if key in MODIFIERS:
            raise ValueError("the shortcut needs a key after the modifiers, e.g. Ctrl+Alt+B")
        key = KEY_ALIASES.get(key, key)
        if not (key in NAMED_KEYS or (len(key) == 1 and key.isascii() and key.isalnum())):
            raise ValueError(f"unsupported key {key!r}: use a letter, a digit, F1–F24 or a named key such as Space")
        function_key = key.startswith("f") and key[1:].isdigit() or key in ("print", "pause")
        if not canon and not function_key:
            raise ValueError("add at least one modifier (Ctrl, Alt, Shift or Super): a bare key would block typing")
        return cls(tuple(m for m in MOD_ORDER if m in canon), key)

    @property
    def label(self) -> str:
        key = NAMED_KEYS[self.key][0] if self.key in NAMED_KEYS else self.key.upper()
        return "+".join([*(MOD_LABEL[m] for m in self.modifiers), key])

    @property
    def id(self) -> str:
        """Stable identifier, also the name users bind in their compositor (e.g. Hyprland)."""
        return "-".join([*self.modifiers, self.key])

    @property
    def xdg(self) -> str:
        key = NAMED_KEYS[self.key][1] if self.key in NAMED_KEYS else self.key
        return "+".join([*(MOD_XDG[m] for m in self.modifiers), key])

    @property
    def pynput(self) -> str:
        key = NAMED_KEYS[self.key][2] if self.key in NAMED_KEYS else self.key
        return "+".join([*(MOD_PYNPUT[m] for m in self.modifiers), key])


StatusFn = Callable[[str, str], None]  # (color, text)


@dataclass(eq=False)
class HotkeyRegistration:
    shortcut: Shortcut
    description: str
    callback: Callable[[], None]
    on_status: StatusFn
    active: bool = False  # reported green


class HotkeyBackend(Protocol):
    on_activate: Callable[[str], None]

    async def apply(self, wanted: dict[str, tuple[Shortcut, str]]) -> dict[str, tuple[str, str]]:
        """Make exactly these shortcuts (id -> (shortcut, description)) active; status per id."""

    async def close(self) -> None: ...


class Hotkeys:
    """Shared registry of global shortcuts: nodes come and go, the backend gets the whole set."""

    DEBOUNCE = 0.05  # a deploy starts many nodes at once: bind them in one go

    def __init__(self, backend: HotkeyBackend) -> None:
        self.backend = backend
        backend.on_activate = self._activated
        if hasattr(backend, "on_reset"):
            backend.on_reset = self._schedule  # the backend lost its bindings: apply them again
        self.regs: list[HotkeyRegistration] = []
        self._task: asyncio.Task[None] | None = None
        self._dirty = False

    def register(self, shortcut: Shortcut, description: str, callback: Callable[[], None], on_status: StatusFn) -> HotkeyRegistration:
        reg = HotkeyRegistration(shortcut, description, callback, on_status)
        self.regs.append(reg)
        on_status("yellow", "registering…")
        self._schedule()
        return reg

    def unregister(self, reg: HotkeyRegistration) -> None:
        if reg in self.regs:
            self.regs.remove(reg)
            self._schedule()

    def _schedule(self) -> None:
        self._dirty = True
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._apply_loop())

    async def _apply_loop(self) -> None:
        while self._dirty:
            await asyncio.sleep(self.DEBOUNCE)
            self._dirty = False
            regs = list(self.regs)
            wanted: dict[str, tuple[Shortcut, str]] = {}
            for r in regs:
                wanted.setdefault(r.shortcut.id, (r.shortcut, r.description or f"{APP_NAME}: {r.shortcut.label}"))
            try:
                statuses = await self.backend.apply(wanted)
            except DesktopError as e:
                statuses = {i: ("red", str(e)) for i in wanted}
            except Exception as e:
                log.exception("global shortcuts")
                statuses = {i: ("red", f"shortcuts failed: {e}") for i in wanted}
            for r in regs:
                if r in self.regs:
                    color, text = statuses.get(r.shortcut.id, ("red", "not registered"))
                    if r.active and color == "yellow":
                        color, text = "green", r.shortcut.label  # already seen working
                    r.active = color == "green"
                    r.on_status(color, text)

    def _activated(self, shortcut_id: str) -> None:
        for r in list(self.regs):
            if r.shortcut.id == shortcut_id:
                if not r.active:  # a key press proves the binding (Hyprland's Lua binds can't be inspected)
                    r.active = True
                    r.on_status("green", r.shortcut.label)
                r.callback()

    async def close(self) -> None:
        self.regs.clear()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self.backend.close()


# --------------------------------------------------------------------------- D-Bus

PORTAL = "org.freedesktop.portal.Desktop"
NOTIFICATIONS = "org.freedesktop.Notifications"
PORTAL_PATH = "/org/freedesktop/portal/desktop"


class Bus:
    """One bus connection with signal dispatch, shared by the Linux backends.

    It reconnects by itself when the connection is lost, re-adding the match rules (signals would
    otherwise stop arriving, silently) and telling the backends that hold per-connection state.
    """

    RETRY = 5.0

    def __init__(self, system: bool = False) -> None:
        self.system = system  # the system bus (logind, UPower) instead of the session bus
        self.bus: Any = None
        self._lock = asyncio.Lock()
        self.listeners: list[Callable[[Any], None]] = []
        self.on_reconnect: list[Callable[[], None]] = []  # called after a lost connection is replaced
        self._wanted: list[str] = []  # every rule asked for: re-added on each new connection
        self._rules: set[str] = set()  # rules added on the current connection
        self._owners: dict[str, str] = {}  # well-known name -> unique name of its owner
        self._watcher: asyncio.Task[None] | None = None
        self._connected_once = False
        self._closed = False

    def add_listener(self, listener: Callable[[Any], None]) -> None:
        if listener not in self.listeners:
            self.listeners.append(listener)

    async def get(self) -> Any:
        async with self._lock:
            if self.bus is None or not self.bus.connected:
                try:
                    from dbus_fast import BusType
                    from dbus_fast.aio import MessageBus
                except ImportError as e:
                    raise DesktopError("the desktop extra is not installed (dbus-fast)") from e
                try:
                    self.bus = await MessageBus(bus_type=BusType.SYSTEM if self.system else BusType.SESSION).connect()
                except Exception as e:
                    raise DesktopError(f"no D-Bus {'system' if self.system else 'session'} bus: {e}") from e
                self.bus.add_message_handler(self._dispatch)
                self._rules = set()
                self._owners = {}
                for rule in self._wanted:
                    await self._add_match(self.bus, rule)
                again, self._connected_once = self._connected_once, True
                if self._watcher is None or self._watcher.done():
                    self._watcher = asyncio.get_running_loop().create_task(self._watch(self.bus))
                if again:
                    for callback in list(self.on_reconnect):
                        try:
                            callback()
                        except Exception:
                            log.exception("D-Bus reconnect callback")
            return self.bus

    async def _watch(self, bus: Any) -> None:
        """Replace the connection when it drops: nobody else would notice while waiting for signals."""
        wait = getattr(bus, "wait_for_disconnect", None)
        if wait is None:
            return
        with contextlib.suppress(Exception):
            await wait()
        if self._watcher is asyncio.current_task():
            self._watcher = None  # so that get() starts a watcher for the new connection
        while not self._closed and self.listeners:
            try:
                await self.get()
                return  # get() started a new watcher for the new connection
            except DesktopError:
                await asyncio.sleep(self.RETRY)

    async def _add_match(self, bus: Any, rule: str) -> None:
        from dbus_fast import Message

        if rule in self._rules:
            return
        await bus.call(
            Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus", interface="org.freedesktop.DBus", member="AddMatch", signature="s", body=[rule])
        )
        self._rules.add(rule)

    def _dispatch(self, msg: Any) -> None:
        for listener in list(self.listeners):
            try:
                listener(msg)
            except Exception:
                log.exception("D-Bus listener")

    async def match(self, rule: str) -> None:
        if rule not in self._wanted:
            self._wanted.append(rule)
        bus = await self.get()  # (re)connects; a new connection gets every wanted rule
        await self._add_match(bus, rule)

    async def call(self, dest: str, path: str, iface: str, member: str, signature: str = "", body: list[Any] | None = None) -> Any:
        from dbus_fast import Message, MessageType

        bus = await self.get()
        reply = await bus.call(Message(destination=dest, path=path, interface=iface, member=member, signature=signature, body=body or []))
        if reply.message_type == MessageType.ERROR:
            raise DesktopError(f"{reply.error_name}: {reply.body[0] if reply.body else ''}")
        return reply.body

    async def owner(self, name: str) -> str | None:
        """The connection that owns a well-known name now (signals carry that unique name as sender)."""
        if name not in self._owners:
            try:
                (unique,) = await self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner", "s", [name])
            except DesktopError:
                return None
            self._owners[name] = str(unique)
        return self._owners[name]

    def from_service(self, msg: Any, name: str) -> bool:
        """True if a signal really comes from the service `name`, not from another local program.

        Match rules filter broadcasts, but a signal can also be sent straight to our connection.
        """
        owner = self._owners.get(name)
        sender = getattr(msg, "sender", None)
        if owner is None or sender is None or sender == owner:
            return True
        # the service may have restarted under a new connection: check again for the next signal
        self._owners.pop(name, None)
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.owner(name))
        return False

    def close(self) -> None:
        self._closed = True
        if self._watcher is not None:
            self._watcher.cancel()
            self._watcher = None
        if self.bus is not None:
            with contextlib.suppress(Exception):
                self.bus.disconnect()
            self.bus = None


class PortalHotkeys:
    """Global shortcuts through the XDG desktop portal (KDE, GNOME ≥ 48, Hyprland…)."""

    def __init__(self, bus: Bus) -> None:
        self.bus = bus
        self.on_activate: Callable[[str], None] = lambda _id: None
        self.on_reset: Callable[[], None] = lambda: None  # set by Hotkeys: bind everything again
        self.session: str | None = None
        self._responses: dict[str, asyncio.Future[Any]] = {}
        self._ready = False
        self._hooked = False

    def _reconnected(self) -> None:
        """The bus connection was replaced: the portal session died with the old one."""
        self._ready = False
        self.session = None
        self.on_reset()

    def _on_message(self, msg: Any) -> None:
        if msg.member not in ("Response", "Activated") or not self.bus.from_service(msg, PORTAL):
            return
        if msg.member == "Response" and msg.path in self._responses:
            fut = self._responses.pop(msg.path)
            if not fut.done():
                fut.set_result(msg.body)
        elif (
            msg.member == "Activated"
            and msg.interface == "org.freedesktop.portal.GlobalShortcuts"
            and msg.body
            and msg.body[0] == self.session
        ):
            self.on_activate(msg.body[1])

    async def _setup(self) -> None:
        if self._ready:
            return
        await self.bus.get()
        self.bus.add_listener(self._on_message)
        if not self._hooked:
            self._hooked = True
            self.bus.on_reconnect.append(self._reconnected)
        await self.bus.match(f"type='signal',sender='{PORTAL}',interface='org.freedesktop.portal.Request',member='Response'")
        await self.bus.match(f"type='signal',sender='{PORTAL}',interface='org.freedesktop.portal.GlobalShortcuts'")
        await self.bus.owner(PORTAL)
        try:  # a stable app id (needs the .desktop entry, see install.py); harmless if refused
            await self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.host.portal.Registry", "Register", "sa{sv}", [APP_ID, {}])
        except DesktopError as e:
            log.debug("portal registry: %s", e)
        try:
            await self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get", "ss", ["org.freedesktop.portal.GlobalShortcuts", "version"])
        except DesktopError as e:
            raise DesktopError("global shortcuts need the XDG GlobalShortcuts portal (KDE, GNOME 48+, Hyprland…)") from e
        self._ready = True

    async def _request(self, member: str, signature: str, body: list[Any], token: str) -> dict[str, Any]:
        sender = self.bus.bus.unique_name[1:].replace(".", "_")
        path = f"{PORTAL_PATH}/request/{sender}/{token}"
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._responses[path] = fut
        try:
            await self.bus.call(PORTAL, PORTAL_PATH, "org.freedesktop.portal.GlobalShortcuts", member, signature, body)
            code, results = await asyncio.wait_for(fut, 60)  # the portal may show a dialog
        except TimeoutError as e:
            raise DesktopError("the shortcuts portal did not answer") from e
        finally:
            self._responses.pop(path, None)
        if code != 0:
            raise DesktopError("the shortcuts were refused" if code == 1 else "the shortcuts portal failed")
        return results

    async def _close_session(self) -> None:
        if self.session:
            with contextlib.suppress(DesktopError):
                await self.bus.call(PORTAL, self.session, "org.freedesktop.portal.Session", "Close")
            self.session = None

    async def apply(self, wanted: dict[str, tuple[Shortcut, str]]) -> dict[str, tuple[str, str]]:
        from dbus_fast import Variant

        await self._setup()
        await self._close_session()  # a session binds once: redo it with the whole set
        if not wanted:
            return {}
        token = "wirefly_" + secrets.token_hex(6)
        res = await self._request(
            "CreateSession",
            "a{sv}",
            [{"handle_token": Variant("s", token), "session_handle_token": Variant("s", "wirefly_s" + secrets.token_hex(6))}],
            token,
        )
        self.session = res["session_handle"].value
        token = "wirefly_" + secrets.token_hex(6)
        shortcuts = [
            [sid, {"description": Variant("s", desc), "preferred_trigger": Variant("s", sc.xdg)}]
            for sid, (sc, desc) in wanted.items()
        ]
        res = await self._request("BindShortcuts", "oa(sa{sv})sa{sv}", [self.session, shortcuts, "", {"handle_token": Variant("s", token)}], token)
        bound = {sid: (info.get("trigger_description").value if info.get("trigger_description") else "") for sid, info in res["shortcuts"].value}
        hypr = await hyprland_binds() if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") else None
        statuses: dict[str, tuple[str, str]] = {}
        for sid in wanted:
            trigger = bound.get(sid)
            if trigger is None:
                statuses[sid] = ("red", "refused by the portal")
            elif hypr is not None:
                key = hypr.get(sid)
                statuses[sid] = ("green", key) if key else ("yellow", f"bind it in Hyprland: global, {APP_ID}:{sid}")
            else:
                statuses[sid] = ("green", trigger or wanted[sid][0].label)
        return statuses

    async def close(self) -> None:
        await self._close_session()


async def hyprland_binds() -> dict[str, str]:
    """Shortcut id -> key combo, for the Hyprland binds that call one of our global shortcuts."""
    try:
        code, out, _ = await run("hyprctl", "binds", "-j")
        binds = json.loads(out) if code == 0 else []
    except (DesktopError, ValueError):
        return {}
    found: dict[str, str] = {}
    for b in binds if isinstance(binds, list) else []:
        arg = str(b.get("arg", ""))
        if b.get("dispatcher") == "global" and arg.startswith(f"{APP_ID}:"):
            mask = int(b.get("modmask", 0) or 0)
            mods = [MOD_LABEL[m] for m in MOD_ORDER if mask & HYPR_MASK[m]]
            found[arg.split(":", 1)[1]] = "+".join([*mods, str(b.get("key", "")).upper()])
    return found


class PynputHotkeys:
    """Global shortcuts with pynput (macOS, Windows). macOS asks for the Accessibility permission."""

    def __init__(self) -> None:
        self.on_activate: Callable[[str], None] = lambda _id: None
        self.listener: Any = None

    async def apply(self, wanted: dict[str, tuple[Shortcut, str]]) -> dict[str, tuple[str, str]]:
        try:
            from pynput import keyboard
        except ImportError as e:
            raise DesktopError("global shortcuts need pynput (desktop extra)") from e
        await self.close()
        if not wanted:
            return {}
        loop = asyncio.get_running_loop()

        def fire(sid: str) -> Callable[[], None]:
            return lambda: loop.call_soon_threadsafe(self.on_activate, sid)

        self.listener = keyboard.GlobalHotKeys({sc.pynput: fire(sid) for sid, (sc, _) in wanted.items()})
        self.listener.start()
        await asyncio.to_thread(self.listener.wait)
        if sys.platform == "darwin" and not getattr(self.listener, "IS_TRUSTED", True):
            msg = "allow Wirefly in System Settings › Privacy & Security › Accessibility"
            return {sid: ("yellow", msg) for sid in wanted}
        return {sid: ("green", sc.label) for sid, (sc, _) in wanted.items()}

    async def close(self) -> None:
        if self.listener is not None:
            listener, self.listener = self.listener, None
            # pynput's stop() is synchronous (it ends a native run loop): never on the event loop, never for long
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.to_thread(listener.stop), timeout=2)


class NoHotkeys:
    def __init__(self, reason: str) -> None:
        self.reason = reason
        self.on_activate: Callable[[str], None] = lambda _id: None

    async def apply(self, wanted: dict[str, tuple[Shortcut, str]]) -> dict[str, tuple[str, str]]:
        if wanted:
            raise DesktopError(self.reason)
        return {}

    async def close(self) -> None:
        pass


# ======================================================================= notifications

Urgency = Literal["low", "normal", "critical"]


class Notifier(Protocol):
    on_action: Callable[[int, str], None]  # (notification id, action key)
    on_closed: Callable[[int], None]

    async def notify(self, title: str, body: str, buttons: list[str], urgency: Urgency, timeout: float) -> int: ...

    async def close(self) -> None: ...


class DBusNotifier:
    """org.freedesktop.Notifications: mako, dunst, swaync, GNOME, KDE…"""

    def __init__(self, bus: Bus, icon: str = "") -> None:
        self.bus = bus
        self.icon = icon
        self.on_action: Callable[[int, str], None] = lambda _i, _a: None
        self.on_closed: Callable[[int], None] = lambda _i: None
        self.caps: set[str] | None = None
        self._setup_lock = asyncio.Lock()

    def _on_message(self, msg: Any) -> None:
        if msg.interface != NOTIFICATIONS or not self.bus.from_service(msg, NOTIFICATIONS):
            return
        if msg.member == "ActionInvoked":
            self.on_action(int(msg.body[0]), str(msg.body[1]))
        elif msg.member == "NotificationClosed":
            self.on_closed(int(msg.body[0]))

    async def _setup(self) -> None:
        async with self._setup_lock:  # two first notifications at once must not listen twice
            if self.caps is not None:
                return
            await self.bus.get()
            try:
                (caps,) = await self.bus.call(NOTIFICATIONS, "/org/freedesktop/Notifications", NOTIFICATIONS, "GetCapabilities")
            except DesktopError as e:
                raise DesktopError("no notification service is running (mako, dunst, swaync…)") from e
            self.bus.add_listener(self._on_message)
            await self.bus.match(f"type='signal',sender='{NOTIFICATIONS}',interface='{NOTIFICATIONS}'")
            await self.bus.owner(NOTIFICATIONS)
            self.caps = set(caps)

    async def notify(self, title: str, body: str, buttons: list[str], urgency: Urgency, timeout: float) -> int:
        from dbus_fast import Variant

        await self._setup()
        assert self.caps is not None
        if "body-markup" in self.caps:
            body = html.escape(body, quote=False)
        actions: list[str] = []
        if "actions" in self.caps:
            actions = ["default", ""]
            for i, label in enumerate(buttons):
                actions += [str(i), label]
        hints = {"urgency": Variant("y", {"low": 0, "normal": 1, "critical": 2}[urgency])}
        expire = int(timeout * 1000) if timeout > 0 else -1
        (nid,) = await self.bus.call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify",
            "susssasa{sv}i", [APP_NAME, 0, self.icon, title, body, actions, hints, expire],
        )  # fmt: skip
        return int(nid)

    async def close(self) -> None:
        if self._on_message in self.bus.listeners:
            self.bus.listeners.remove(self._on_message)


class OsaNotifier:
    """macOS notifications through AppleScript (no buttons)."""

    def __init__(self) -> None:
        self.on_action: Callable[[int, str], None] = lambda _i, _a: None
        self.on_closed: Callable[[int], None] = lambda _i: None
        self._next = 0

    async def notify(self, title: str, body: str, buttons: list[str], urgency: Urgency, timeout: float) -> int:
        script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
        args = [a for line in script for a in ("-e", line)]
        code, _, err = await run("osascript", *args, title, body)
        if code != 0:
            raise DesktopError(f"notification failed: {err.decode(errors='replace').strip()}")
        self._next += 1
        return self._next

    async def close(self) -> None:
        pass


class NoNotifier:
    def __init__(self, reason: str) -> None:
        self.reason = reason
        self.on_action: Callable[[int, str], None] = lambda _i, _a: None
        self.on_closed: Callable[[int], None] = lambda _i: None

    async def notify(self, title: str, body: str, buttons: list[str], urgency: Urgency, timeout: float) -> int:
        raise DesktopError(self.reason)

    async def close(self) -> None:
        pass


# =========================================================================== clipboard

ClipboardListener = Callable[[str], None]


@dataclass
class Clipboard:
    """Text clipboard through command-line tools; `watch` shares one watcher between listeners."""

    read_cmd: list[str]
    write_cmd: list[str]
    watch_cmd: list[str] | None = None  # event-driven watcher printing one line per change, else polling
    env: dict[str, str] = field(default_factory=dict)
    poll: float = 0.5
    empty_codes: tuple[int, ...] = ()  # exit codes meaning "nothing copied"
    listeners: list[ClipboardListener] = field(default_factory=list)
    _task: asyncio.Task[None] | None = None
    _last: str | None = None

    async def read(self) -> str:
        code, out, err = await run(*self.read_cmd, env=self.env)
        if code in self.empty_codes:
            return ""
        if code != 0:
            raise DesktopError(f"clipboard read failed: {err.decode(errors='replace').strip() or code}")
        return out.decode("utf-8", errors="replace")

    async def write(self, text: str) -> None:
        code, _, _ = await run(*self.write_cmd, stdin=text.encode(), env=self.env, output=False)
        if code != 0:
            raise DesktopError(f"clipboard write failed ({self.write_cmd[0]} exited with {code})")

    def watch(self, listener: ClipboardListener) -> None:
        self.listeners.append(listener)
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._watch())

    async def unwatch(self, listener: ClipboardListener) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)
        if not self.listeners and self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def _changed(self, text: str) -> None:
        if text == self._last:
            return
        first = self._last is None
        self._last = text
        if first:
            return  # the content at start is not a change
        for listener in list(self.listeners):
            listener(text)

    async def _watch(self) -> None:
        self._last = None
        try:
            self._changed(await self.read())
        except DesktopError as e:
            log.info("clipboard: %s", e)
            self._last = ""
        if self.watch_cmd:
            await self._watch_events()
        else:
            while True:
                await asyncio.sleep(self.poll)
                with contextlib.suppress(DesktopError):
                    self._changed(await self.read())

    async def _watch_events(self) -> None:
        assert self.watch_cmd
        while True:
            proc = await asyncio.create_subprocess_exec(
                *self.watch_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={**os.environ, **self.env},
                preexec_fn=die_with_parent if sys.platform.startswith("linux") else None,
            )
            try:
                assert proc.stdout
                # one line per change; the content itself is read apart (a long copy would not fit a line)
                while await proc.stdout.readline():
                    try:
                        self._changed(await self.read())
                    except DesktopError as e:
                        log.debug("clipboard: %s", e)
            except (ValueError, OSError) as e:  # an over-long line, a broken pipe: start the watcher again
                log.info("clipboard watcher: %s", e)
            finally:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
            await asyncio.sleep(1)  # the watcher died (compositor restart…): start again

    async def close(self) -> None:
        self.listeners.clear()
        await self.unwatch(lambda _t: None)


def die_with_parent() -> None:
    """In a child process (Linux): get SIGTERM when Wirefly dies, even if it crashes."""
    import ctypes
    import signal

    with contextlib.suppress(Exception):
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def make_clipboard() -> Clipboard | DesktopError:
    if sys.platform == "darwin":
        utf8 = {"LANG": "en_US.UTF-8", "LC_CTYPE": "UTF-8"}
        return Clipboard(["pbpaste"], ["pbcopy"], env=utf8)
    if sys.platform.startswith("linux"):
        session = linux_session()
        if session == "wayland":
            if not shutil.which("wl-paste"):
                return DesktopError("the clipboard needs wl-clipboard (wl-copy, wl-paste)")
            # on each change: drain the copy from stdin and print one line (we then read the clipboard)
            watch = ["wl-paste", "--type", "text", "--watch", "sh", "-c", "cat > /dev/null; echo"]
            return Clipboard(["wl-paste", "--no-newline", "--type", "text"], ["wl-copy", "--type", "text/plain;charset=utf-8"], watch, empty_codes=(1,))
        if session == "x11":
            if not shutil.which("xclip"):
                return DesktopError("the clipboard needs xclip")
            return Clipboard(["xclip", "-selection", "clipboard", "-o"], ["xclip", "-selection", "clipboard", "-i"], empty_codes=(1,))
        return DesktopError("no graphical session")
    return DesktopError(f"the clipboard is not supported on {sys.platform} yet")


# ============================================================================ bundle


MAX_PENDING_NOTIFICATIONS = 200
DIALOGS: Any = None  # set by the desktop launcher: shows the Ask node's dialogs in windows


def _unsupported(what: str) -> Any:
    async def source(feed: Any) -> None:
        raise DesktopError(f"{what} is not supported on {sys.platform} yet")

    return source


class DesktopSystem:
    """The OS features of the desktop nodes, created on first use."""

    def __init__(
        self,
        hotkeys: Hotkeys | None = None,
        notifier: Notifier | None = None,
        clipboard: Clipboard | None = None,
        icon: Path | None = None,
    ) -> None:
        self._hotkeys = hotkeys
        self._notifier = notifier
        self._clipboard = clipboard
        self._bus: Bus | None = None
        self._system_bus: Bus | None = None
        self._feeds: dict[str, Any] = {}
        self._idle: Any = None
        self._mpris: Any = None
        self.icon = icon
        self._routes: dict[int, Callable[[str], None]] = {}
        self._routing = False

    @property
    def bus(self) -> Bus:
        if self._bus is None:
            self._bus = Bus()
        return self._bus

    @property
    def system_bus(self) -> Bus:
        if self._system_bus is None:
            self._system_bus = Bus(system=True)
        return self._system_bus

    # ---- second batch: sources shared by the nodes, created on first use

    def _feed(self, key: str, make: Callable[[], Any]) -> Any:
        if key not in self._feeds:
            self._feeds[key] = make()
        return self._feeds[key]

    def session(self) -> Any:
        from . import sources
        from .sources import Feed, mac_session_source

        def make() -> Any:
            if sys.platform == "darwin":
                return Feed("session events", mac_session_source())
            if sys.platform.startswith("linux"):
                # Hyprland's lockers (Omarchy's shell, hyprlock…) never tell logind: ask Hyprland too
                hyprland = sources.hyprland_locked if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") else None
                return Feed("session events", sources.logind_source(self.system_bus, compositor_locked=hyprland))
            return Feed("session events", _unsupported("session events"))

        return self._feed("session", make)

    def active_app(self) -> Any:
        from .sources import Feed, active_app_source

        return self._feed("active-app", lambda: Feed("active app", active_app_source()))

    def power(self) -> Any:
        from .sources import Feed, mac_power_source, upower_source

        def make() -> Any:
            if sys.platform == "darwin":
                return Feed("power status", mac_power_source())
            if sys.platform.startswith("linux"):
                return Feed("power status", upower_source(self.system_bus))
            return Feed("power status", _unsupported("power status"))

        return self._feed("power", make)

    def mpris(self) -> Any:
        from .sources import Mpris

        if not sys.platform.startswith("linux"):
            raise DesktopError("media control is available on Linux (MPRIS) only for now")
        if self._mpris is None:
            self._mpris = Mpris(self.bus)
        return self._mpris

    def now_playing(self, player: str = "") -> Any:
        from .sources import Feed, now_playing_source

        def make() -> Any:
            if not sys.platform.startswith("linux"):
                return Feed("now playing", _unsupported("now playing (Linux only for now)"))
            return Feed("now playing", now_playing_source(self.mpris(), player))

        return self._feed(f"now-playing:{player.lower()}", make)

    def idle(self) -> Any:
        from .sources import IdleMonitor

        if self._idle is None:
            self._idle = IdleMonitor()
        return self._idle

    def inhibitor(self) -> Any:
        from .sources import Inhibitor

        return Inhibitor()

    async def open(self, target: str) -> None:
        from .sources import open_target

        await open_target(target)

    @property
    def dialogs(self) -> Any:
        if DIALOGS is None:
            raise DesktopError("dialogs need the Wirefly desktop window")
        return DIALOGS

    @property
    def hotkeys(self) -> Hotkeys:
        if self._hotkeys is None:
            if sys.platform.startswith("linux"):
                backend: HotkeyBackend = PortalHotkeys(self.bus)
            elif sys.platform in ("darwin", "win32"):
                backend = PynputHotkeys()
            else:
                backend = NoHotkeys(f"global shortcuts are not supported on {sys.platform}")
            self._hotkeys = Hotkeys(backend)
        return self._hotkeys

    @property
    def notifier(self) -> Notifier:
        if self._notifier is None:
            if sys.platform.startswith("linux"):
                self._notifier = DBusNotifier(self.bus, str(self.icon) if self.icon else "")
            elif sys.platform == "darwin":
                self._notifier = OsaNotifier()
            else:
                self._notifier = NoNotifier(f"notifications are not supported on {sys.platform} yet")
        return self._notifier

    async def notify(
        self,
        title: str,
        body: str,
        buttons: list[str],
        urgency: Urgency = "normal",
        timeout: float = 0,
        on_action: Callable[[str], None] | None = None,
    ) -> int:
        """Show a notification; `on_action(key)` gets "default" (body clicked) or the button index."""
        notifier = self.notifier
        if not self._routing:
            notifier.on_action = self._route_action
            notifier.on_closed = lambda nid: self._routes.pop(nid, None)
            self._routing = True
        nid = await notifier.notify(title, body, buttons, urgency, timeout)
        if on_action is not None:
            self._routes[nid] = on_action
            while len(self._routes) > MAX_PENDING_NOTIFICATIONS:
                self._routes.pop(next(iter(self._routes)))
        return nid

    def _route_action(self, nid: int, key: str) -> None:
        callback = self._routes.get(nid)
        if callback is not None:
            callback(key)

    def forget(self, on_action: Callable[[str], None]) -> None:
        """Stop routing actions to this callback (its node stopped)."""
        for nid in [n for n, cb in self._routes.items() if cb == on_action]:
            del self._routes[nid]

    def clipboard(self) -> Clipboard:
        if self._clipboard is None:
            made = make_clipboard()
            if isinstance(made, DesktopError):
                raise made
            self._clipboard = made
        return self._clipboard

    async def close(self) -> None:
        for feed in self._feeds.values():
            with contextlib.suppress(Exception):
                await feed.stop()
        if self._idle is not None:
            with contextlib.suppress(Exception):
                await self._idle.close()
        if self._system_bus is not None:
            self._system_bus.close()
        for part in (self._hotkeys, self._notifier, self._clipboard):
            if part is not None:
                with contextlib.suppress(Exception):
                    await part.close()
        if self._bus is not None:
            self._bus.close()


def system_of(runtime: Any) -> DesktopSystem:
    """The runtime's shared DesktopSystem (tests put a fake one in `runtime.services` first)."""
    return runtime.services.setdefault("desktop", DesktopSystem(icon=default_icon()))


def default_icon() -> Path | None:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[1]))
    icon = base / "assets" / "icon.png"
    return icon if icon.exists() else None

