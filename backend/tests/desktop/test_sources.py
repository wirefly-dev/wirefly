"""OS sources of the desktop nodes: Feed, the Wayland idle client, logind, Hyprland, UPower, MPRIS…

Everything runs against fakes: a fake compositor and a fake Hyprland on real Unix sockets, a fake
D-Bus, sandboxed commands. Nothing touches the real desktop.
"""

import asyncio
import json
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wirefly.desktop import dialogs, sources, system, wayland
from wirefly.desktop.sources import (
    Feed,
    IdleMonitor,
    Inhibitor,
    Mpris,
    metadata_fields,
    parse_hyprland_event,
    parse_pmset,
    parse_xprop_window,
    player_label,
    power_state,
)
from wirefly.desktop.system import DesktopError, DesktopSystem


async def until(cond: Any, timeout: float = 3) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        assert loop.time() < end, "condition not met in time"
        await asyncio.sleep(0.01)


def forever() -> Any:
    async def source(feed: Feed) -> None:
        await asyncio.Event().wait()

    return source


# ============================================================================== Feed


async def test_feed_starts_with_first_listener_and_stops_with_last() -> None:
    started = asyncio.Event()

    async def source(feed: Feed) -> None:
        started.set()
        await asyncio.Event().wait()

    feed = Feed("x", source)
    a = feed.listen(lambda v: None)
    b = feed.listen(lambda v: None)
    await until(started.is_set)
    task = feed._task
    await feed.unlisten(a)
    assert feed._task is task and not task.done()
    await feed.unlisten(b)
    assert feed._task is None and task.done()


async def test_feed_initial_state_is_not_an_event() -> None:
    feed = Feed("x", forever())
    got: list[Any] = []
    feed.listen(got.append)
    feed.set_current(1)
    assert got == [] and feed.current == 1 and feed.has_current
    feed.emit(2)
    feed.emit(2)  # same value: deduplicated
    feed.emit(3)
    assert got == [2, 3]
    assert feed.previous == 2
    await feed.stop()
    assert not feed.has_current and feed.current is None


async def test_feed_without_dedupe_repeats() -> None:
    feed = Feed("x", forever(), dedupe=False)
    got: list[Any] = []
    feed.listen(got.append)
    feed.emit("sleep")
    feed.emit("sleep")
    assert got == ["sleep", "sleep"]
    await feed.stop()


async def test_feed_errors_reach_listeners_and_recovery_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Feed, "RETRY", 0.01)
    attempts = 0

    async def source(feed: Feed) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise DesktopError("not yet")
        feed.emit("ok")
        await asyncio.Event().wait()

    feed = Feed("x", source)
    errors: list[str | None] = []
    got: list[Any] = []
    feed.listen(got.append, errors.append)
    await until(lambda: got == ["ok"])
    assert errors == ["not yet", None]  # reported once, then recovered
    late: list[str | None] = []
    feed.listen(lambda v: None, late.append)
    assert late == []  # no error now
    await feed.stop()


async def test_feed_late_listener_gets_the_current_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Feed, "RETRY", 10)

    async def source(feed: Feed) -> None:
        raise DesktopError("unavailable")

    feed = Feed("x", source)
    feed.listen(lambda v: None)
    await until(lambda: feed.error == "unavailable")
    late: list[str | None] = []
    feed.listen(lambda v: None, late.append)
    assert late == ["unavailable"]
    await feed.stop()


async def test_feed_unexpected_failure_and_ended_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Feed, "RETRY", 10)

    async def broken(feed: Feed) -> None:
        raise KeyError("x")

    feed = Feed("thing", broken)
    errors: list[str | None] = []
    feed.listen(lambda v: None, errors.append)
    await until(lambda: errors)
    assert errors[0].startswith("thing failed")
    await feed.stop()

    async def ends(feed: Feed) -> None:
        return

    feed = Feed("thing", ends)
    errors = []
    feed.listen(lambda v: None, errors.append)
    await until(lambda: errors)
    assert errors == ["thing: the source stopped"]
    await feed.stop()


async def test_feed_listener_exception_is_isolated() -> None:
    feed = Feed("x", forever())
    got: list[Any] = []
    feed.listen(lambda v: 1 / 0)
    feed.listen(got.append)
    feed.emit(1)
    assert got == [1]
    await feed.stop()


# =========================================================================== Wayland


class FakeCompositor:
    """Speaks just enough Wayland: registry globals, sync, idle notifications."""

    def __init__(self, path: Path, globals_: list[tuple[str, int]], error: tuple[int, str] | None = None) -> None:
        self.path = path
        self.globals = globals_
        self.error = error
        self.notifications: dict[int, int] = {}  # object id -> timeout ms
        self.destroyed: list[int] = []
        self.binds: dict[str, int] = {}
        self.writer: asyncio.StreamWriter | None = None
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._client, str(self.path))

    def send(self, obj: int, opcode: int, *args: int | str) -> None:
        assert self.writer
        self.writer.write(wayland.message(obj, opcode, *args))

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        registry = notifier = 0
        try:
            while True:
                obj, word = struct.unpack("<II", await reader.readexactly(8))
                body = await reader.readexactly((word >> 16) - 8)
                opcode = word & 0xFFFF
                if obj == 1 and opcode == wayland.GET_REGISTRY:
                    (registry,) = struct.unpack_from("<I", body)
                    for i, (name, version) in enumerate(self.globals, start=1):
                        self.send(registry, wayland.EV_GLOBAL, i, name, version)
                elif obj == 1 and opcode == wayland.SYNC:
                    (cb,) = struct.unpack_from("<I", body)
                    if self.error:
                        self.send(1, wayland.EV_ERROR, cb, self.error[0], self.error[1])
                    else:
                        self.send(cb, wayland.EV_DONE, 0)
                elif obj == registry and opcode == wayland.BIND:
                    (_name,) = struct.unpack_from("<I", body)
                    interface, offset = wayland.read_string(body, 4)
                    _version, new_id = struct.unpack_from("<II", body, offset)
                    self.binds[interface] = new_id
                    if interface == wayland.NOTIFIER:
                        notifier = new_id
                elif obj == notifier and opcode == wayland.GET_IDLE_NOTIFICATION:
                    new_id, ms, _seat = struct.unpack_from("<III", body)
                    self.notifications[new_id] = ms
                elif obj in self.notifications and opcode == wayland.DESTROY:
                    self.destroyed.append(obj)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
        if self.server:
            self.server.close()


@pytest.fixture
async def compositor(tmp_path: Path) -> Any:
    comp = FakeCompositor(tmp_path / "wayland-0", [("wl_compositor", 4), ("wl_seat", 7), ("ext_idle_notifier_v1", 2)])
    await comp.start()
    yield comp
    await comp.close()


def test_wire_format() -> None:
    msg = wayland.message(3, 1, 7, "wl_seat", 5)
    obj, word = struct.unpack_from("<II", msg)
    assert obj == 3 and word & 0xFFFF == 1 and word >> 16 == len(msg) and len(msg) % 4 == 0
    text, offset = wayland.read_string(msg, 12)
    assert text == "wl_seat" and struct.unpack_from("<I", msg, offset) == (5,)
    assert wayland.read_string(wayland.pack_string(""), 0)[0] == ""
    assert wayland.read_string(wayland.pack_string("é✓"), 0)[0] == "é✓"


def test_socket_path() -> None:
    assert wayland.socket_path({"WAYLAND_DISPLAY": "wayland-1", "XDG_RUNTIME_DIR": "/run/user/1"}) == "/run/user/1/wayland-1"
    assert wayland.socket_path({"WAYLAND_DISPLAY": "/abs/sock"}) == "/abs/sock"
    with pytest.raises(wayland.WaylandError, match="not in a Wayland session"):
        wayland.socket_path({})
    with pytest.raises(wayland.WaylandError, match="XDG_RUNTIME_DIR"):
        wayland.socket_path({"WAYLAND_DISPLAY": "wayland-1"})


async def test_idle_client_binds_and_reports(compositor: FakeCompositor) -> None:
    client = wayland.IdleClient(str(compositor.path))
    await client.connect()
    assert set(compositor.binds) == {"wl_seat", "ext_idle_notifier_v1"}
    events: list[str] = []
    oid = client.watch(90, lambda: events.append("idle"), lambda: events.append("back"))
    other = client.watch(0.0001, lambda: events.append("x"), lambda: None)
    await client.roundtrip()
    assert compositor.notifications == {oid: 90000, other: 1}  # ms, at least 1
    compositor.send(oid, wayland.EV_IDLED)
    compositor.send(oid, wayland.EV_RESUMED)
    await until(lambda: events == ["idle", "back"])
    client.unwatch(oid)
    client.unwatch(oid)  # twice: harmless
    await client.roundtrip()
    assert compositor.destroyed == [oid]
    compositor.send(oid, wayland.EV_IDLED)  # late event for a destroyed object: ignored
    await client.roundtrip()
    assert events == ["idle", "back"]
    await client.close()


async def test_idle_client_without_idle_protocol(tmp_path: Path) -> None:
    comp = FakeCompositor(tmp_path / "w", [("wl_seat", 7)])
    await comp.start()
    client = wayland.IdleClient(str(comp.path))
    with pytest.raises(wayland.WaylandError, match="does not support idle notifications"):
        await client.connect()
    await comp.close()


async def test_idle_client_protocol_error(tmp_path: Path) -> None:
    comp = FakeCompositor(tmp_path / "w", [("wl_seat", 7), ("ext_idle_notifier_v1", 1)], error=(2, "bad request"))
    await comp.start()
    client = wayland.IdleClient(str(comp.path))
    with pytest.raises(wayland.WaylandError, match="Wayland error 2: bad request"):
        await client.connect()
    await client.close()
    await comp.close()


async def test_idle_client_no_compositor(tmp_path: Path) -> None:
    with pytest.raises(wayland.WaylandError, match="cannot reach"):
        await wayland.IdleClient(str(tmp_path / "missing")).connect()


async def test_idle_client_notices_disconnect(compositor: FakeCompositor) -> None:
    client = wayland.IdleClient(str(compositor.path))
    await client.connect()
    await compositor.close()
    await until(lambda: client.closed is not None and client.closed.done())
    assert "closed" in client.closed.result()
    await client.close()


# ================================================================== IdleMonitor (polling)


async def test_idle_monitor_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    idle = [0.0]

    async def fake_idle() -> float:
        return idle[0]

    monkeypatch.setattr(sources, "idle_seconds", fake_idle)
    original_poll = IdleMonitor._poll
    monkeypatch.setattr(IdleMonitor, "_poll", lambda self, every=0.01: original_poll(self, 0.01))
    mon = IdleMonitor()
    events: list[str] = []
    short = await mon.watch(60, lambda: events.append("idle60"), lambda: events.append("back60"))
    await mon.watch(300, lambda: events.append("idle300"), lambda: events.append("back300"))
    idle[0] = 100
    await until(lambda: events == ["idle60"])
    idle[0] = 400
    await until(lambda: events == ["idle60", "idle300"])
    idle[0] = 1
    await until(lambda: len(events) == 4)
    assert sorted(events[2:]) == ["back300", "back60"]
    await mon.unwatch(short)
    assert mon._poll_task is not None
    await mon.close()
    assert mon._poll_task is None


async def test_idle_monitor_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sources, "linux_session", lambda: "x11")
    monkeypatch.setattr(sources.shutil, "which", lambda name: None)
    with pytest.raises(DesktopError, match="xprintidle"):
        await IdleMonitor().watch(60, lambda: None, lambda: None)


async def test_idle_monitor_uses_wayland(monkeypatch: pytest.MonkeyPatch, compositor: FakeCompositor) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sources, "linux_session", lambda: "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", str(compositor.path))
    mon = IdleMonitor()
    events: list[str] = []
    h1 = await mon.watch(30, lambda: events.append("idle"), lambda: None)
    h2 = await mon.watch(60, lambda: None, lambda: None)
    await mon._client.roundtrip()
    assert sorted(compositor.notifications.values()) == [30000, 60000]
    oid = mon._wayland_ids[h1]
    compositor.send(oid, wayland.EV_IDLED)
    await until(lambda: events == ["idle"])
    await mon.unwatch(h1)
    assert mon._client is not None  # still used by h2
    await mon.unwatch(h2)
    assert mon._client is None


@pytest.mark.parametrize(
    ("platform", "output", "which", "expected"),
    [
        ("darwin", b'  |   "HIDIdleTime" = 4500000000\n', None, 4.5),
        ("linux", b"12345\n", "/usr/bin/xprintidle", 12.345),
    ],
)
async def test_idle_seconds(monkeypatch: pytest.MonkeyPatch, platform: str, output: bytes, which: Any, expected: float) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sources.shutil, "which", lambda name: which)

    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        return 0, output, b""

    monkeypatch.setattr(sources, "run", fake_run)
    assert await sources.idle_seconds() == pytest.approx(expected)


async def test_idle_seconds_mac_garbage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        return 0, b"nothing here", b""

    monkeypatch.setattr(sources, "run", fake_run)
    with pytest.raises(DesktopError, match="ioreg"):
        await sources.idle_seconds()


# ======================================================================== active app


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("activewindow>>kitty,~/src", {"app": "kitty", "title": "~/src"}),
        ("activewindow>>firefox,a, b, c", {"app": "firefox", "title": "a, b, c"}),
        ("activewindow>>,", {"app": "", "title": ""}),
        ("activewindowv2>>abc123", None),
        ("workspace>>2", None),
        ("garbage", None),
    ],
)
def test_parse_hyprland_event(line: str, expected: Any) -> None:
    assert parse_hyprland_event(line) == expected


async def test_hyprland_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sock_dir = tmp_path / "hypr" / "sig"
    sock_dir.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "sig")
    writers: list[asyncio.StreamWriter] = []

    async def client(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        writers.append(w)

    server = await asyncio.start_unix_server(client, str(sock_dir / ".socket2.sock"))

    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        return 0, json.dumps({"class": "kitty", "title": "shell"}).encode(), b""

    monkeypatch.setattr(sources, "run", fake_run)
    feed = Feed("active app", sources.hyprland_source())
    got: list[Any] = []
    feed.listen(got.append)
    await until(lambda: writers and feed.has_current)
    assert feed.current == {"app": "kitty", "title": "shell"}
    writers[0].write(b"workspace>>2\nactivewindow>>firefox,News\nactivewindow>>firefox,News\nactivewindow>>kitty,shell\n")
    await until(lambda: len(got) == 2)
    assert got == [{"app": "firefox", "title": "News"}, {"app": "kitty", "title": "shell"}]
    await feed.stop()
    server.close()


async def test_hyprland_source_without_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "nope")
    with pytest.raises(DesktopError, match="event socket"):
        await sources.hyprland_source()(Feed("x", forever()))


def test_parse_xprop_window() -> None:
    out = 'WM_CLASS(STRING) = "navigator", "Firefox"\n_NET_WM_NAME(UTF8_STRING) = "Say \\"hi\\" — Firefox"\n'
    assert parse_xprop_window(out) == {"app": "Firefox", "title": 'Say "hi" — Firefox'}
    assert parse_xprop_window("WM_CLASS:  not found.\n") == {"app": "", "title": ""}


@pytest.mark.parametrize(
    ("platform", "env", "session", "expected"),
    [
        ("linux", {"HYPRLAND_INSTANCE_SIGNATURE": "x"}, "wayland", "hyprland_source"),
        ("linux", {}, "x11", "x11_source"),
        ("darwin", {}, "none", "mac_active_app_source"),
    ],
)
def test_active_app_source_choice(monkeypatch: pytest.MonkeyPatch, platform: str, env: dict, session: str, expected: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(sources, "linux_session", lambda: session)
    called: list[str] = []
    monkeypatch.setattr(sources, expected, lambda *a, **k: called.append(expected) or "src")
    assert sources.active_app_source() == "src" and called == [expected]


async def test_active_app_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    monkeypatch.setattr(sources, "linux_session", lambda: "wayland")
    with pytest.raises(DesktopError, match="Hyprland, X11 and macOS"):
        await sources.active_app_source()(Feed("x", forever()))


# =========================================================================== fake bus


class Bus:
    """A fake system.Bus: scripted answers per (member, property), signals to listeners."""

    def __init__(self, answers: dict[Any, Any] | None = None) -> None:
        self.answers = answers or {}
        self.listeners: list[Any] = []
        self.calls: list[tuple[str, str, str, list[Any]]] = []
        self.matches: list[str] = []
        self.disconnected = asyncio.Event()
        self.bus = SimpleNamespace(unique_name=":1.9", connected=True, wait_for_disconnect=self.disconnected.wait)

    def add_listener(self, listener: Any) -> None:
        if listener not in self.listeners:
            self.listeners.append(listener)

    async def owner(self, name: str) -> str | None:
        return name

    def from_service(self, msg: Any, name: str) -> bool:
        sender = getattr(msg, "sender", None)
        return sender is None or sender == name

    async def get(self) -> Any:
        return self.bus

    async def match(self, rule: str) -> None:
        self.matches.append(rule)

    async def call(self, dest, path, iface, member, signature="", body=None):
        body = body or []
        self.calls.append((dest, path, member, body))
        key = (member, body[1]) if member == "Get" else (member, dest) if (member, dest) in self.answers else member
        answer = self.answers.get(key)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(dest, path, body)
        if member == "Get":
            return [SimpleNamespace(value=answer)]
        return answer if answer is not None else []

    def signal(self, **fields: Any) -> None:
        msg = SimpleNamespace(path=fields.pop("path", "/"), interface=fields.pop("interface", ""), **fields)
        for listener in list(self.listeners):
            listener(msg)


# ============================================================================ logind


async def test_logind_session_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_SESSION_ID", "3")
    bus = Bus({"GetSession": ["/s/3"], ("Get", "LockedHint"): False})
    feed = Feed("session", sources.logind_source(bus))  # type: ignore[arg-type]
    got: list[str] = []
    feed.listen(got.append)
    await until(lambda: feed.has_current)
    assert feed.current == "unlock"
    assert any("PrepareForSleep" in r for r in bus.matches) and any("path='/s/3'" in r for r in bus.matches)
    mgr, sess = "org.freedesktop.login1.Manager", "org.freedesktop.login1.Session"
    bus.signal(interface=sess, path="/s/3", member="Lock", body=[])
    bus.signal(interface=sess, path="/s/3", member="Lock", body=[])  # already locked: no repeat
    changed = {"LockedHint": SimpleNamespace(value=False)}
    bus.signal(interface="org.freedesktop.DBus.Properties", path="/s/3", member="PropertiesChanged", body=[sess, changed, []])
    bus.signal(interface=sess, path="/s/other", member="Lock", body=[])  # another session: ignored
    bus.signal(interface=mgr, path="/org/freedesktop/login1", member="PrepareForSleep", body=[True])
    bus.signal(interface=mgr, path="/org/freedesktop/login1", member="PrepareForSleep", body=[False])
    bus.signal(interface=mgr, path="/org/freedesktop/login1", member="PrepareForSleep", body=[True])
    assert got == ["lock", "unlock", "sleep", "wake", "sleep"]
    bus.disconnected.set()  # the bus went away: the source ends, the feed retries
    await until(lambda: feed.error is not None)
    assert bus.listeners == []
    await feed.stop()


async def test_logind_session_found_by_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    bus = Bus({"GetSessionByPID": ["/s/7"]})
    assert await sources.logind_session_path(bus) == "/s/7"  # type: ignore[arg-type]
    monkeypatch.setenv("XDG_SESSION_ID", "9")
    bus = Bus({"GetSession": DesktopError("NoSuchSession"), "GetSessionByPID": ["/s/8"]})
    assert await sources.logind_session_path(bus) == "/s/8"  # type: ignore[arg-type]


async def test_logind_without_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XDG_SESSION_ID", raising=False)
    bus = Bus({"GetSessionByPID": DesktopError("NoSessionForPID")})
    with pytest.raises(DesktopError, match="no login session"):
        await sources.logind_session_path(bus)  # type: ignore[arg-type]


# ============================================================================= power


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((False, True, 99.4, "full"), {"source": "ac", "level": 99, "charging": False, "state": "full"}),
        ((True, True, 41.6, "discharging"), {"source": "battery", "level": 42, "charging": False, "state": "discharging"}),
        ((False, True, 50, "charging"), {"source": "ac", "level": 50, "charging": True, "state": "charging"}),
        ((False, False, None, None), {"source": "ac", "level": None, "charging": None, "state": None}),
    ],
)
def test_power_state(args: tuple, expected: dict) -> None:
    assert power_state(*args) == expected


@pytest.mark.parametrize(
    ("out", "expected"),
    [
        ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t95%; charging; 0:40 remaining present: true\n",
         {"source": "ac", "level": 95, "charging": True, "state": "charging"}),
        ("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t40%; discharging; 3:10 remaining present: true\n",
         {"source": "battery", "level": 40, "charging": False, "state": "discharging"}),
        ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining present: true\n",
         {"source": "ac", "level": 100, "charging": False, "state": "full"}),
        ("Now drawing from 'AC Power'\n", {"source": "ac", "level": None, "charging": None, "state": None}),
    ],
)  # fmt: skip
def test_parse_pmset(out: str, expected: dict) -> None:
    assert parse_pmset(out) == expected


async def test_upower_source(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"OnBattery": False, "IsPresent": True, "Percentage": 80.0, "State": 1}
    bus = Bus({("Get", k): (lambda d, p, b, k=k: [SimpleNamespace(value=state[k])]) for k in state})
    feed = Feed("power", sources.upower_source(bus, poll=0.01))  # type: ignore[arg-type]
    got: list[Any] = []
    feed.listen(got.append)
    await until(lambda: feed.has_current)
    assert feed.current == {"source": "ac", "level": 80, "charging": True, "state": "charging"}
    state.update(OnBattery=True, State=2)
    await until(lambda: got)
    assert got[0] == {"source": "battery", "level": 80, "charging": False, "state": "discharging"}
    await feed.stop()


async def test_upower_missing() -> None:
    bus = Bus({("Get", "OnBattery"): DesktopError("ServiceUnknown")})
    with pytest.raises(DesktopError, match="UPower"):
        await sources.upower_source(bus)(Feed("x", forever()))  # type: ignore[arg-type]


# ============================================================================= media


def test_player_label_and_metadata() -> None:
    assert player_label("org.mpris.MediaPlayer2.spotify") == "spotify"
    assert player_label("org.mpris.MediaPlayer2.brave.instance1393141") == "brave"
    assert player_label("org.mpris.MediaPlayer2.vlc.instance_42") == "vlc"
    meta = {"xesam:title": SimpleNamespace(value="Song"), "xesam:artist": SimpleNamespace(value=["A", "B"])}
    assert metadata_fields(meta) == {"title": "Song", "artist": "A, B", "album": ""}
    assert metadata_fields(None) == {"title": "", "artist": "", "album": ""}


def mpris_bus(players: dict[str, str], meta: dict | None = None) -> Bus:
    names = ["org.freedesktop.DBus", ":1.5", *(f"org.mpris.MediaPlayer2.{p}" for p in players)]

    def get(dest: str, path: str, body: list) -> list:
        short = dest.removeprefix("org.mpris.MediaPlayer2.")
        if body[1] == "PlaybackStatus":
            return [SimpleNamespace(value=players[short])]
        return [SimpleNamespace(value=meta or {})]

    return Bus({"ListNames": [names], ("Get", "PlaybackStatus"): get, ("Get", "Metadata"): get})


async def test_mpris_picks_the_playing_player() -> None:
    m = Mpris(mpris_bus({"brave.instance1": "Paused", "spotify": "Playing"}))  # type: ignore[arg-type]
    assert await m.players() == ["org.mpris.MediaPlayer2.brave.instance1", "org.mpris.MediaPlayer2.spotify"]
    assert await m.pick() == "org.mpris.MediaPlayer2.spotify"
    assert await m.pick("BRAVE") == "org.mpris.MediaPlayer2.brave.instance1"
    assert await m.pick("vlc") is None


async def test_mpris_first_player_when_none_plays() -> None:
    m = Mpris(mpris_bus({"a": "Paused", "b": "Stopped"}))  # type: ignore[arg-type]
    assert await m.pick() == "org.mpris.MediaPlayer2.a"


async def test_mpris_control() -> None:
    bus = mpris_bus({"spotify": "Playing"})
    m = Mpris(bus)  # type: ignore[arg-type]
    assert await m.control("next") == "spotify"
    assert ("org.mpris.MediaPlayer2.spotify", "/org/mpris/MediaPlayer2", "Next", []) in bus.calls
    with pytest.raises(DesktopError, match="unknown media command"):
        await m.control("rewind")
    with pytest.raises(DesktopError, match="no media player matching 'vlc'"):
        await m.control("play", "vlc")


async def test_mpris_now_playing() -> None:
    meta = {"xesam:title": SimpleNamespace(value="Song"), "xesam:album": SimpleNamespace(value="LP")}
    m = Mpris(mpris_bus({"spotify": "Playing"}, meta))  # type: ignore[arg-type]
    assert await m.now_playing() == {"player": "spotify", "status": "Playing", "title": "Song", "artist": "", "album": "LP"}
    empty = Mpris(mpris_bus({}))  # type: ignore[arg-type]
    assert (await empty.now_playing())["player"] is None


# ======================================================================= keep awake / open


@pytest.mark.parametrize(
    ("platform", "what", "expected"),
    [
        ("darwin", "sleep", ["caffeinate", "-i", "-w", str(os.getpid())]),
        ("darwin", "screen", ["caffeinate", "-di", "-w", str(os.getpid())]),
        ("linux", "sleep", "--what=sleep"),
        ("linux", "screen", "--what=sleep:idle"),
    ],
)
def test_inhibitor_command(monkeypatch: pytest.MonkeyPatch, platform: str, what: Any, expected: Any) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    cmd = Inhibitor.command(what, "backup")
    if isinstance(expected, list):
        assert cmd == expected
    else:
        assert cmd[0] == "systemd-inhibit" and expected in cmd and "--why=backup" in cmd


def test_inhibitor_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(DesktopError, match="not supported"):
        Inhibitor.command("sleep", "")


async def test_inhibitor_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Inhibitor, "command", staticmethod(lambda what, reason: ["sleep", "30"]))
    inh = Inhibitor()
    await inh.start("sleep")
    assert inh.active
    proc = inh.proc
    await inh.start("sleep")  # already active: same process
    assert inh.proc is proc
    await inh.stop()
    assert not inh.active and proc.returncode is not None
    await inh.stop()  # twice: harmless


async def test_inhibitor_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Inhibitor, "command", staticmethod(lambda what, reason: ["sh", "-c", "echo 'not allowed' >&2; exit 1"]))
    inh = Inhibitor()
    with pytest.raises(DesktopError, match="not allowed"):
        await inh.start("sleep")
    assert not inh.active
    monkeypatch.setattr(Inhibitor, "command", staticmethod(lambda what, reason: ["wirefly-no-such-tool"]))
    with pytest.raises(DesktopError, match="not installed"):
        await inh.start("sleep")


@pytest.mark.parametrize(("platform", "tool"), [("darwin", "open"), ("linux", "xdg-open")])
def test_open_command(monkeypatch: pytest.MonkeyPatch, platform: str, tool: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert sources.open_command("https://x") == [tool, "https://x"]


async def test_open_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "open_command", lambda t: ["true"])
    await sources.open_target("x")
    monkeypatch.setattr(sources, "open_command", lambda t: ["sh", "-c", "echo 'no handler' >&2; exit 3"])
    with pytest.raises(DesktopError, match="no handler"):
        await sources.open_target("x")
    monkeypatch.setattr(sources, "open_command", lambda t: ["sleep", "5"])
    await sources.open_target("x", wait=0.1)  # still launching: fine
    monkeypatch.setattr(sources, "open_command", lambda t: ["wirefly-no-such-tool"])
    with pytest.raises(DesktopError, match="not installed"):
        await sources.open_target("x")


# ============================================================================ dialogs


def test_dialog_page_escapes_the_data() -> None:
    html = dialogs.page("T</script><b>", "a\nb", ["OK", "No"], True, "def")
    data = html.split("const D = ", 1)[1].split(";\n", 1)[0]
    assert "</script>" not in data
    assert json.loads(data.replace("<\\/", "</")) == {
        "title": "T</script><b>", "message": "a\nb", "buttons": ["OK", "No"], "input": True, "default": "def",
    }  # fmt: skip


# ===================================================================== DesktopSystem


async def test_system_feeds_are_shared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    s = DesktopSystem()
    assert s.session() is s.session()
    assert s.power() is s.power()
    assert s.active_app() is s.active_app()
    assert s.now_playing("Spotify") is s.now_playing("spotify")
    assert s.now_playing("a") is not s.now_playing("b")
    assert s.idle() is s.idle()
    assert s.inhibitor() is not s.inhibitor()  # one per node
    await s.close()


async def test_system_unsupported_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "sunos5")
    s = DesktopSystem()
    for feed in (s.session(), s.power(), s.now_playing()):
        with pytest.raises(DesktopError, match="not supported"):
            await feed.source(feed)
    with pytest.raises(DesktopError, match="Linux"):
        s.mpris()
    await s.close()


def test_system_dialogs_need_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "DIALOGS", None)
    with pytest.raises(DesktopError, match="desktop window"):
        _ = DesktopSystem().dialogs
    fake = object()
    monkeypatch.setattr(system, "DIALOGS", fake)
    assert DesktopSystem().dialogs is fake


async def test_logind_session_follows_the_compositor_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hyprland lockers (Omarchy's shell, hyprlock…) lock through Wayland and never tell logind."""
    monkeypatch.setenv("XDG_SESSION_ID", "3")
    bus = Bus({"GetSession": ["/s/3"], ("Get", "LockedHint"): False})
    compositor = {"locked": False}

    async def locked() -> bool | None:
        return compositor["locked"]

    feed = Feed("session", sources.logind_source(bus, compositor_locked=locked, poll=0.01))  # type: ignore[arg-type]
    got: list[str] = []
    feed.listen(got.append)
    await until(lambda: feed.has_current)
    assert feed.current == "unlock"
    compositor["locked"] = True
    await until(lambda: got == ["lock"])
    sess = "org.freedesktop.login1.Session"
    bus.signal(interface=sess, path="/s/3", member="Lock", body=[])  # logind agrees: still locked, no repeat
    compositor["locked"] = False
    await asyncio.sleep(0.05)
    assert got == ["lock"]  # logind still says locked
    bus.signal(interface=sess, path="/s/3", member="Unlock", body=[])
    await until(lambda: got == ["lock", "unlock"])
    await feed.stop()


async def test_compositor_lock_state_at_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_SESSION_ID", "3")
    bus = Bus({"GetSession": ["/s/3"], ("Get", "LockedHint"): False})

    async def locked() -> bool | None:
        return True

    feed = Feed("session", sources.logind_source(bus, compositor_locked=locked, poll=0.01))  # type: ignore[arg-type]
    feed.listen(lambda _e: None)
    await until(lambda: feed.has_current)
    assert feed.current == "lock"
    await feed.stop()


@pytest.mark.parametrize(
    ("result", "expected"),
    [((0, '{"locked": true}', ""), True), ((0, '{"locked": false}', ""), False), ((1, "", "no"), None), ((0, "garbage", ""), None)],
)
async def test_hyprland_locked(monkeypatch: pytest.MonkeyPatch, result: tuple, expected: bool | None) -> None:
    calls = []

    async def run(*args: str, **_kw: Any) -> tuple:
        calls.append(args)
        return result

    monkeypatch.setattr(sources, "run", run)
    assert await sources.hyprland_locked() is expected
    assert calls == [("hyprctl", "-j", "locked")]


@pytest.mark.parametrize("hyprland", [True, False])
async def test_session_asks_hyprland_when_it_runs(monkeypatch: pytest.MonkeyPatch, hyprland: bool) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    if hyprland:
        monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "abc")
    else:
        monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)
    seen = {}

    def fake(bus: Any, compositor_locked: Any = None, poll: float = 1.0) -> Any:
        seen["compositor_locked"] = compositor_locked
        return forever()

    monkeypatch.setattr(sources, "logind_source", fake)
    s = DesktopSystem()
    s.session()
    assert seen["compositor_locked"] is (sources.hyprland_locked if hyprland else None)
    await s.close()


async def test_question_windows_get_a_profile_of_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Qt, a window with the persistent profile shares it with the main window; closing it broke the
    main window and kept Wirefly from quitting. Question windows are created in private mode."""
    seen: dict[str, Any] = {}

    class Events:
        def __init__(self) -> None:
            self.closed = self

        def __iadd__(self, handler: Any) -> Any:
            seen["closed"] = handler
            return self

    class Window:
        events = Events()

        def destroy(self) -> None:
            seen["destroyed"] = True

    def create_window(*_args: Any, js_api: Any = None, **_kw: Any) -> Window:
        seen["private"] = fake._state["private_mode"]
        seen["api"] = js_api
        return Window()

    fake = SimpleNamespace(_state={"private_mode": False}, create_window=create_window)
    monkeypatch.setitem(sys.modules, "webview", fake)
    task = asyncio.create_task(dialogs.PywebviewDialogs().ask("T", "Q?", ["OK"]))
    await until(lambda: "api" in seen)
    seen["api"].answer(0, None)
    answer = await task
    assert answer.button == 0
    assert seen["private"] is True
