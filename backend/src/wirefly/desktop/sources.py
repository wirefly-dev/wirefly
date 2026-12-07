"""OS event sources and actions of the second batch of desktop nodes.

Sources (session, active app, power, media) are `Feed`s: one background task per kind of event,
started by the first node that listens and stopped with the last one, remembering the last value.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from .system import Bus, DesktopError, die_with_parent, linux_session, run

log = logging.getLogger("wirefly.desktop")

Emit = Callable[[Any], None]
Source = Callable[["Feed"], Awaitable[None]]


# ============================================================================== Feed


@dataclass(eq=False)
class FeedListener:
    on_event: Callable[[Any], None]
    on_error: Callable[[str | None], None]  # a message, or None when the source works again
    on_current: Callable[[Any], None] | None = None  # the state at start (not a change)


class Feed:
    """One OS event source shared by listeners: runs while someone listens, retries on failure."""

    RETRY = 5.0

    def __init__(self, name: str, source: Source, dedupe: bool = True) -> None:
        self.name = name
        self.source = source
        self.dedupe = dedupe
        self.listeners: list[FeedListener] = []
        self.current: Any = None
        self.previous: Any = None
        self.has_current = False
        self.error: str | None = None
        self._task: asyncio.Task[None] | None = None

    def listen(
        self,
        on_event: Callable[[Any], None],
        on_error: Callable[[str | None], None] | None = None,
        on_current: Callable[[Any], None] | None = None,
    ) -> FeedListener:
        listener = FeedListener(on_event, on_error or (lambda _e: None), on_current)
        self.listeners.append(listener)
        if self.error:
            listener.on_error(self.error)
        elif self.has_current and on_current is not None:
            on_current(self.current)
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run())
        return listener

    async def unlisten(self, listener: FeedListener) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)
        if not self.listeners:
            await self.stop()

    async def stop(self) -> None:
        self.listeners.clear()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.has_current = False
        self.current = None
        self.error = None

    def set_current(self, value: Any) -> None:
        """The state at start: remembered, not sent as a change."""
        self.current, self.has_current = value, True
        self._recovered()
        for listener in list(self.listeners):
            if listener.on_current is not None:
                try:
                    listener.on_current(value)
                except Exception:
                    log.exception("%s listener", self.name)

    def emit(self, value: Any) -> None:
        self._recovered()  # a value, even an unchanged one, means the source works again
        if self.dedupe and self.has_current and value == self.current:
            return
        self.previous = self.current if self.has_current else None  # what listeners compare with
        self.current, self.has_current = value, True
        self._recovered()
        for listener in list(self.listeners):
            try:
                listener.on_event(value)
            except Exception:
                log.exception("%s listener", self.name)

    def _recovered(self) -> None:
        if self.error is not None:
            self.error = None
            for listener in list(self.listeners):
                listener.on_error(None)

    def _failed(self, message: str) -> None:
        if message != self.error:
            self.error = message
            for listener in list(self.listeners):
                listener.on_error(message)

    async def _run(self) -> None:
        while True:
            try:
                await self.source(self)
                message = f"{self.name}: the source stopped"
            except asyncio.CancelledError:
                raise
            except DesktopError as e:
                message = str(e)
            except Exception as e:
                log.exception("%s", self.name)
                message = f"{self.name} failed: {e}"
            self._failed(message)
            await asyncio.sleep(self.RETRY)


async def get_prop(bus: Bus, dest: str, path: str, iface: str, name: str) -> Any:
    (value,) = await bus.call(dest, path, "org.freedesktop.DBus.Properties", "Get", "ss", [iface, name])
    return getattr(value, "value", value)


async def until_disconnected(bus: Bus) -> None:
    conn = await bus.get()
    await conn.wait_for_disconnect()


# =========================================================================== session

SessionEvent = Literal["lock", "unlock", "sleep", "wake"]
LOGIND = "org.freedesktop.login1"


async def logind_session_path(bus: Bus) -> str:
    sid = os.environ.get("XDG_SESSION_ID")
    if sid:
        with contextlib.suppress(DesktopError):
            (path,) = await bus.call(LOGIND, "/org/freedesktop/login1", f"{LOGIND}.Manager", "GetSession", "s", [sid])
            return str(path)
    try:
        (path,) = await bus.call(LOGIND, "/org/freedesktop/login1", f"{LOGIND}.Manager", "GetSessionByPID", "u", [os.getpid()])
    except DesktopError as e:
        raise DesktopError("no login session found (systemd-logind)") from e
    return str(path)


async def hyprland_locked() -> bool | None:
    """Whether Hyprland's session is locked (ext-session-lock), or None when it cannot be asked."""
    try:
        code, out, _ = await run("hyprctl", "-j", "locked")
        value = json.loads(out).get("locked") if code == 0 else None
    except (DesktopError, ValueError, AttributeError):
        return None
    return value if isinstance(value, bool) else None


def logind_source(bus: Bus, compositor_locked: Callable[[], Awaitable[bool | None]] | None = None, poll: float = 1.0) -> Source:
    """Lock / unlock (the session's LockedHint, Lock / Unlock signals) and sleep / wake (PrepareForSleep).

    Wayland lockers (Hyprland's: Omarchy's shell, hyprlock…) lock through the compositor and never tell
    logind: `compositor_locked` is then asked every `poll` seconds. The session is locked when either says so.
    """

    async def source(feed: Feed) -> None:
        path = await logind_session_path(bus)
        by_logind = bool(await get_prop(bus, LOGIND, path, f"{LOGIND}.Session", "LockedHint"))
        by_compositor = bool(compositor_locked and await compositor_locked())
        locked = by_logind or by_compositor

        def update() -> None:
            nonlocal locked
            value = by_logind or by_compositor
            if value != locked:
                locked = value
                feed.emit("lock" if value else "unlock")

        def set_locked(value: bool) -> None:
            nonlocal by_logind
            by_logind = value
            update()

        async def watch_compositor() -> None:
            nonlocal by_compositor
            assert compositor_locked is not None
            while True:
                await asyncio.sleep(poll)
                value = await compositor_locked()
                if value is not None:  # cannot ask now: keep what was known
                    by_compositor = value
                    update()

        def on_message(msg: Any) -> None:
            if msg.interface == f"{LOGIND}.Manager" and msg.member == "PrepareForSleep" and msg.body:
                feed.emit("sleep" if msg.body[0] else "wake")
            elif msg.path == path and msg.interface == f"{LOGIND}.Session" and msg.member in ("Lock", "Unlock"):
                set_locked(msg.member == "Lock")
            elif msg.path == path and msg.member == "PropertiesChanged" and len(msg.body) > 1:
                changed = msg.body[1]
                if isinstance(changed, dict) and "LockedHint" in changed:
                    set_locked(bool(getattr(changed["LockedHint"], "value", changed["LockedHint"])))

        feed.dedupe = False  # sleep, wake, sleep… are all events
        bus.add_listener(on_message)
        try:
            await bus.match(f"type='signal',sender='{LOGIND}',interface='{LOGIND}.Manager',member='PrepareForSleep'")
            await bus.match(f"type='signal',sender='{LOGIND}',path='{path}'")
            feed.set_current("lock" if locked else "unlock")
            watcher = asyncio.create_task(watch_compositor()) if compositor_locked else None
            try:
                await until_disconnected(bus)
            finally:
                if watcher is not None:
                    watcher.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await watcher
        finally:
            with contextlib.suppress(ValueError):
                bus.listeners.remove(on_message)

    return source


def mac_session_source(poll: float = 1.0) -> Source:
    """macOS: lock state from the window server; wake detected as a jump of the wall clock."""

    async def source(feed: Feed) -> None:
        try:
            import Quartz
        except ImportError as e:
            raise DesktopError("session events need pyobjc (desktop extra)") from e
        feed.dedupe = False

        def is_locked() -> bool:
            info = Quartz.CGSessionCopyCurrentDictionary() or {}
            return bool(info.get("CGSSessionScreenIsLocked", False))

        locked = is_locked()
        feed.set_current("lock" if locked else "unlock")
        last = time.time()
        while True:
            await asyncio.sleep(poll)
            now = time.time()
            if now - last > poll + 30:
                feed.emit("wake")
            last = now
            value = is_locked()
            if value != locked:
                locked = value
                feed.emit("lock" if value else "unlock")

    return source


# ============================================================================== idle


class IdleMonitor:
    """`watch(seconds, on_idle, on_active)`: Wayland idle notifications, else polling an idle-time command.

    The Wayland connection is re-established (and every watch re-armed) if the compositor drops it.
    """

    RETRY = 5.0

    def __init__(self) -> None:
        self._client: Any = None
        self._lock = asyncio.Lock()
        self._polls: dict[int, tuple[float, Callable[[], None], Callable[[], None], list[bool]]] = {}
        self._poll_task: asyncio.Task[None] | None = None
        self._next = 1
        # handle -> (seconds, on_idle, on_active, object id on the current connection)
        self._wayland: dict[int, tuple[float, Callable[[], None], Callable[[], None], int]] = {}
        self._keeper: asyncio.Task[None] | None = None

    @property
    def _wayland_ids(self) -> dict[int, int]:  # handle -> object id (kept for tests and diagnostics)
        return {h: w[3] for h, w in self._wayland.items()}

    async def watch(self, seconds: float, on_idle: Callable[[], None], on_active: Callable[[], None]) -> int:
        handle = self._next
        self._next += 1
        if sys.platform.startswith("linux") and linux_session() == "wayland":
            client = await self._connect()
            self._wayland[handle] = (seconds, on_idle, on_active, client.watch(seconds, on_idle, on_active))
            return handle
        self._polls[handle] = (seconds, on_idle, on_active, [False])
        if self._poll_task is None or self._poll_task.done():
            await idle_seconds()  # fails now, with a clear message, if idle time is not available
            self._poll_task = asyncio.get_running_loop().create_task(self._poll())
        return handle

    async def _connect(self) -> Any:
        from .wayland import IdleClient, WaylandError

        async with self._lock:
            if self._client is None or (self._client.closed is not None and self._client.closed.done()):
                client = IdleClient()
                try:
                    await client.connect()
                except WaylandError as e:
                    raise DesktopError(str(e)) from e
                self._client = client
                # watches of a lost connection: armed again on this one
                for handle, (seconds, on_idle, on_active, _old) in list(self._wayland.items()):
                    self._wayland[handle] = (seconds, on_idle, on_active, client.watch(seconds, on_idle, on_active))
                if self._keeper is None or self._keeper.done():
                    self._keeper = asyncio.get_running_loop().create_task(self._keep(client))
            return self._client

    async def _keep(self, client: Any) -> None:
        """When the compositor closes the connection (restart…), reconnect while someone is watching."""
        assert client.closed is not None
        reason = await client.closed
        if self._client is not client or not self._wayland:
            return
        log.info("idle notifications: %s — reconnecting", reason)
        self._keeper = None
        while self._wayland:
            try:
                await self._connect()
                return
            except DesktopError as e:
                log.debug("idle notifications: %s", e)
                await asyncio.sleep(self.RETRY)

    async def unwatch(self, handle: int) -> None:
        w = self._wayland.pop(handle, None)
        if w is not None and self._client is not None:
            self._client.unwatch(w[3])
            if not self._wayland:
                if self._keeper is not None:
                    self._keeper.cancel()
                    self._keeper = None
                await self._client.close()
                self._client = None
        self._polls.pop(handle, None)
        if not self._polls and self._poll_task is not None:
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
            self._poll_task = None

    async def _poll(self, every: float = 2.0) -> None:
        while True:
            with contextlib.suppress(DesktopError):
                idle = await idle_seconds()
                for seconds, on_idle, on_active, state in list(self._polls.values()):
                    if idle >= seconds and not state[0]:
                        state[0] = True
                        on_idle()
                    elif idle < seconds and state[0]:
                        state[0] = False
                        on_active()
            await asyncio.sleep(every)

    async def close(self) -> None:
        for handle in list(self._wayland) + list(self._polls):
            await self.unwatch(handle)


async def idle_seconds() -> float:
    """Seconds since the last input (macOS, X11): for when Wayland notifications are not available."""
    if sys.platform == "darwin":
        code, out, _ = await run("ioreg", "-c", "IOHIDSystem", "-d", "4")
        m = re.search(rb'"HIDIdleTime"\s*=\s*(\d+)', out)
        if code != 0 or not m:
            raise DesktopError("idle time is not available (ioreg)")
        return int(m.group(1)) / 1e9
    if shutil.which("xprintidle"):
        code, out, _ = await run("xprintidle")
        if code == 0 and out.strip().isdigit():
            return int(out) / 1000
    raise DesktopError("idle time is not available: needs a Wayland compositor with idle notifications, or xprintidle on X11")


# ======================================================================== active app


def parse_hyprland_event(line: str) -> dict[str, str] | None:
    """`activewindow>>class,title` → {"app", "title"}; other events → None."""
    name, _, data = line.partition(">>")
    if name != "activewindow":
        return None
    app, _, title = data.partition(",")
    return {"app": app, "title": title}


def hyprland_source() -> Source:
    async def source(feed: Feed) -> None:
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        runtime = os.environ.get("XDG_RUNTIME_DIR", "")
        path = os.path.join(runtime, "hypr", sig, ".socket2.sock")
        try:
            reader, writer = await asyncio.open_unix_connection(path)
        except OSError as e:
            raise DesktopError(f"cannot reach Hyprland's event socket: {e}") from e
        try:
            with contextlib.suppress(DesktopError, ValueError):
                code, out, _ = await run("hyprctl", "activewindow", "-j")
                info = json.loads(out) if code == 0 else {}
                info = info if isinstance(info, dict) else {}
                feed.set_current({"app": str(info.get("class", "")), "title": str(info.get("title", ""))})
            while line := await reader.readline():
                event = parse_hyprland_event(line.decode(errors="replace").rstrip("\n"))
                if event is not None:
                    feed.emit(event)
        finally:
            writer.close()

    return source


def parse_xprop_window(out: str) -> dict[str, str]:
    """WM_CLASS(STRING) = "inst", "Class" / _NET_WM_NAME(UTF8_STRING) = "title" → {"app", "title"}."""
    app = title = ""
    for line in out.splitlines():
        if line.startswith("WM_CLASS"):
            parts = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
            app = parts[-1] if parts else ""
        elif line.startswith("_NET_WM_NAME"):
            m = re.search(r'=\s*"((?:[^"\\]|\\.)*)"', line)
            title = m.group(1).replace('\\"', '"') if m else ""
    return {"app": app, "title": title}


def x11_source() -> Source:
    async def window(wid: str) -> dict[str, str]:
        code, out, _ = await run("xprop", "-id", wid, "WM_CLASS", "_NET_WM_NAME")
        return parse_xprop_window(out.decode(errors="replace")) if code == 0 else {"app": "", "title": ""}

    async def source(feed: Feed) -> None:
        if not shutil.which("xprop"):
            raise DesktopError("the active app on X11 needs xprop")
        proc = await asyncio.create_subprocess_exec(
            "xprop", "-root", "-spy", "_NET_ACTIVE_WINDOW",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, preexec_fn=die_with_parent,
        )  # fmt: skip
        try:
            assert proc.stdout
            first = True
            while line := await proc.stdout.readline():
                m = re.search(r"window id # (0x[0-9a-fA-F]+)", line.decode(errors="replace"))
                info = await window(m.group(1)) if m and m.group(1) != "0x0" else {"app": "", "title": ""}
                if first:
                    feed.set_current(info)
                    first = False
                else:
                    feed.emit(info)
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()

    return source


def mac_active_app_source(poll: float = 1.0) -> Source:
    async def source(feed: Feed) -> None:
        try:
            from AppKit import NSWorkspace
        except ImportError as e:
            raise DesktopError("the active app needs pyobjc (desktop extra)") from e

        def current() -> dict[str, str]:
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return {"app": str(app.localizedName() or "") if app else "", "title": ""}

        feed.set_current(current())
        while True:
            await asyncio.sleep(poll)
            feed.emit(current())

    return source


def active_app_source() -> Source:
    if sys.platform == "darwin":
        return mac_active_app_source()
    if sys.platform.startswith("linux"):
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return hyprland_source()
        if linux_session() == "x11":
            return x11_source()

    async def unsupported(feed: Feed) -> None:
        raise DesktopError("the active app is available on Hyprland, X11 and macOS")

    return unsupported


# ============================================================================= power

UPOWER = "org.freedesktop.UPower"
UPOWER_STATES = {0: "unknown", 1: "charging", 2: "discharging", 3: "empty", 4: "full", 5: "pending charge", 6: "pending discharge"}


def power_state(on_battery: bool, present: bool, level: float | None, state: str | None) -> dict[str, Any]:
    return {
        "source": "battery" if on_battery else "ac",
        "level": round(level) if present and level is not None else None,
        "charging": (state == "charging") if present and state else None,
        "state": state if present else None,
    }


def upower_source(bus: Bus, poll: float = 10.0) -> Source:
    async def read() -> dict[str, Any]:
        on_battery = bool(await get_prop(bus, UPOWER, "/org/freedesktop/UPower", UPOWER, "OnBattery"))
        dev = "/org/freedesktop/UPower/devices/DisplayDevice"
        present = bool(await get_prop(bus, UPOWER, dev, f"{UPOWER}.Device", "IsPresent"))
        level = float(await get_prop(bus, UPOWER, dev, f"{UPOWER}.Device", "Percentage")) if present else None
        state = UPOWER_STATES.get(int(await get_prop(bus, UPOWER, dev, f"{UPOWER}.Device", "State")), "unknown") if present else None
        return power_state(on_battery, present, level, state)

    async def source(feed: Feed) -> None:
        try:
            feed.set_current(await read())
        except DesktopError as e:
            raise DesktopError(f"power status needs UPower: {e}") from e
        while True:
            await asyncio.sleep(poll)
            feed.emit(await read())

    return source


def parse_pmset(out: str) -> dict[str, Any]:
    on_battery = "'Battery Power'" in out
    m = re.search(r"(\d+)%;\s*([^;]+);", out)
    if not m:
        return power_state(on_battery, False, None, None)
    status = m.group(2).strip().lower()
    state = {"charging": "charging", "discharging": "discharging", "charged": "full", "finishing charge": "charging"}.get(status, status)
    return power_state(on_battery, True, float(m.group(1)), state)


def mac_power_source(poll: float = 10.0) -> Source:
    async def read() -> dict[str, Any]:
        code, out, _ = await run("pmset", "-g", "batt")
        if code != 0:
            raise DesktopError("power status is not available (pmset)")
        return parse_pmset(out.decode(errors="replace"))

    async def source(feed: Feed) -> None:
        feed.set_current(await read())
        while True:
            await asyncio.sleep(poll)
            feed.emit(await read())

    return source


# ============================================================================= media

MPRIS = "org.mpris.MediaPlayer2"
MPRIS_PATH = "/org/mpris/MediaPlayer2"
MEDIA_COMMANDS = {"play-pause": "PlayPause", "play": "Play", "pause": "Pause", "next": "Next", "previous": "Previous", "stop": "Stop"}


def player_label(bus_name: str) -> str:
    """org.mpris.MediaPlayer2.spotify / .brave.instance123 → spotify / brave."""
    short = bus_name.removeprefix(f"{MPRIS}.")
    return re.sub(r"\.instance_?\d+$", "", short)


def metadata_fields(meta: Any) -> dict[str, str]:
    meta = meta if isinstance(meta, dict) else {}

    def text(key: str) -> str:
        v = meta.get(key)
        v = getattr(v, "value", v)
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return "" if v is None else str(v)

    return {"title": text("xesam:title"), "artist": text("xesam:artist"), "album": text("xesam:album")}


class Mpris:
    """Media players on Linux (Spotify, browsers, mpv, VLC…) through MPRIS."""

    def __init__(self, bus: Bus) -> None:
        self.bus = bus

    async def players(self, wanted: str = "") -> list[str]:
        (names,) = await self.bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")
        found = sorted(n for n in names if n.startswith(f"{MPRIS}."))
        if wanted:
            found = [n for n in found if wanted.lower() in player_label(n).lower()]
        return found

    async def status(self, name: str) -> str:
        return str(await get_prop(self.bus, name, MPRIS_PATH, f"{MPRIS}.Player", "PlaybackStatus"))

    async def pick(self, wanted: str = "") -> str | None:
        """The playing player (among those matching `wanted`), else the first one."""
        found = await self.players(wanted)
        for name in found:
            with contextlib.suppress(DesktopError):
                if await self.status(name) == "Playing":
                    return name
        return found[0] if found else None

    async def control(self, command: str, wanted: str = "") -> str:
        method = MEDIA_COMMANDS.get(command)
        if method is None:
            raise DesktopError(f"unknown media command {command!r}: use {', '.join(MEDIA_COMMANDS)}")
        name = await self.pick(wanted)
        if name is None:
            raise DesktopError(f"no media player{f' matching {wanted!r}' if wanted else ''} is running")
        await self.bus.call(name, MPRIS_PATH, f"{MPRIS}.Player", method)
        return player_label(name)

    async def now_playing(self, wanted: str = "") -> dict[str, Any]:
        name = await self.pick(wanted)
        if name is None:
            return {"player": None, "status": "Stopped", "title": "", "artist": "", "album": ""}
        status = await self.status(name)
        meta = await get_prop(self.bus, name, MPRIS_PATH, f"{MPRIS}.Player", "Metadata")
        return {"player": player_label(name), "status": status, **metadata_fields(meta)}


def now_playing_source(mpris: Mpris, wanted: str, poll: float = 1.0) -> Source:
    async def source(feed: Feed) -> None:
        feed.set_current(await mpris.now_playing(wanted))
        while True:
            await asyncio.sleep(poll)
            with contextlib.suppress(DesktopError):  # a player quitting between two calls
                feed.emit(await mpris.now_playing(wanted))

    return source


# ======================================================================== keep awake


class Inhibitor:
    """Keeps the computer (and optionally the screen) awake while running."""

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None

    @staticmethod
    def command(what: Literal["sleep", "screen"], reason: str) -> list[str]:
        if sys.platform == "darwin":
            # -w: stops by itself when Wirefly exits, even if it crashes
            return ["caffeinate", "-di" if what == "screen" else "-i", "-w", str(os.getpid())]
        if sys.platform.startswith("linux"):
            whats = "sleep:idle" if what == "screen" else "sleep"
            return ["systemd-inhibit", f"--what={whats}", "--who=Wirefly", f"--why={reason or 'Wirefly flow'}", "--mode=block", "sleep", "infinity"]
        raise DesktopError(f"keep awake is not supported on {sys.platform} yet")

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self, what: Literal["sleep", "screen"], reason: str = "") -> None:
        if self.active:
            return
        cmd = self.command(what, reason)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                preexec_fn=die_with_parent if sys.platform.startswith("linux") else None,
            )  # fmt: skip
        except FileNotFoundError as e:
            raise DesktopError(f"{cmd[0]} is not installed") from e
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.proc.wait(), 0.3)  # refused at once?
        if self.proc.returncode is not None:
            err = (await self.proc.stderr.read()).decode(errors="replace").strip() if self.proc.stderr else ""
            self.proc = None
            raise DesktopError(f"keep awake refused: {err or cmd[0]}")

    async def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()


# ============================================================================== open


def open_command(target: str) -> list[str]:
    if sys.platform == "darwin":
        return ["open", target]
    if sys.platform.startswith("linux"):
        return ["xdg-open", target]
    raise DesktopError(f"open is not supported on {sys.platform} yet")


async def open_target(target: str, wait: float = 3.0) -> None:
    """Open a URL, file or folder with its default application (failures within `wait` s are errors)."""
    cmd = open_command(target)
    try:
        # stderr goes to a file, not a pipe: the application it starts may inherit it and write a lot
        # long after we stopped reading (a full pipe would block it)
        with tempfile.TemporaryFile() as errfile:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=errfile,
                start_new_session=True,
            )  # fmt: skip
            try:
                await asyncio.wait_for(proc.wait(), wait)
            except TimeoutError:
                return  # still starting the application: fine
            if proc.returncode:
                errfile.seek(0)
                err = errfile.read(4000).decode(errors="replace").strip()
                raise DesktopError(f"cannot open {target!r}: {err or f'{cmd[0]} exited with {proc.returncode}'}")
    except FileNotFoundError as e:
        raise DesktopError(f"{cmd[0]} is not installed") from e
