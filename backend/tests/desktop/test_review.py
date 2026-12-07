"""Regression tests for the fixes of the last review of the desktop package.

Each test pins one fix: it fails on the code that the fix replaced. Everything runs on fakes: a fake
D-Bus connection, a fake Wayland compositor on a Unix socket in tmp_path, sandboxed commands. Nothing
touches the real desktop (no D-Bus, GUI, clipboard or notification).
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wirefly import desktop
from wirefly.desktop import install, sources, system, wayland
from wirefly.desktop.install import exec_line
from wirefly.desktop.sources import IdleMonitor, Inhibitor, open_target
from wirefly.desktop.system import (
    PORTAL,
    Bus,
    DBusNotifier,
    DesktopError,
    Hotkeys,
    PortalHotkeys,
    Shortcut,
)

if sys.platform != "win32":
    import fcntl

HAS_DBUS = importlib.util.find_spec("dbus_fast") is not None
needs_dbus = pytest.mark.skipif(not HAS_DBUS, reason="dbus-fast (desktop extra) not installed")

NOTIFICATIONS = "org.freedesktop.Notifications"


async def until(cond: Any, timeout: float = 3) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        assert loop.time() < end, "condition not met in time"
        await asyncio.sleep(0.01)


# ============================================================================ fake D-Bus


class FakeMessageBus:
    """Stands for dbus_fast.aio.MessageBus: `connect()` returns the instance, one instance per connection."""

    connections: list[FakeMessageBus] = []

    def __init__(self, bus_type: Any = None, **_: Any) -> None:
        self.bus_type = bus_type
        self.connected = True
        self.unique_name = f":1.{len(FakeMessageBus.connections) + 1}"
        self.handlers: list[Any] = []
        self.sent: list[tuple[str, list[Any]]] = []  # (member, body) of every call
        self._gone = asyncio.Event()
        FakeMessageBus.connections.append(self)

    async def connect(self) -> FakeMessageBus:
        return self

    def add_message_handler(self, handler: Any) -> None:
        self.handlers.append(handler)

    async def call(self, message: Any) -> Any:
        from dbus_fast import MessageType

        self.sent.append((message.member, list(message.body)))
        body = [":1.99"] if message.member == "GetNameOwner" else []
        return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=body)

    async def wait_for_disconnect(self) -> None:
        await self._gone.wait()

    def drop(self) -> None:
        """The bus goes away (the broker restarted, the socket closed…)."""
        self.connected = False
        self._gone.set()

    def disconnect(self) -> None:
        pass


@pytest.fixture
def fake_dbus(monkeypatch: pytest.MonkeyPatch) -> type[FakeMessageBus]:
    FakeMessageBus.connections = []
    monkeypatch.setattr("dbus_fast.aio.MessageBus", FakeMessageBus)
    return FakeMessageBus


class FakeBus:
    """Stands for system.Bus: answers calls from a script, delivers signals to listeners."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.listeners: list[Any] = []
        self.calls: list[tuple[str, str, str, list[Any]]] = []
        self.matches: list[str] = []
        self.answers = answers or {}
        self.bus = SimpleNamespace(unique_name=":1.42", connected=True)
        self.on_call: Any = None
        self.on_reconnect: list[Any] = []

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
        self.calls.append((path, iface, member, body or []))
        if self.on_call:
            self.on_call(path, iface, member, body or [])
        answer = self.answers.get(member)
        if isinstance(answer, Exception):
            raise answer
        return answer if answer is not None else []

    def signal(self, **fields: Any) -> None:
        msg = SimpleNamespace(path=fields.pop("path", "/"), interface=fields.pop("interface", ""), **fields)
        for listener in list(self.listeners):
            listener(msg)

    def close(self) -> None:
        pass


class SlowBus(FakeBus):
    """Each call yields to the event loop, as a real bus does: concurrent first calls can interleave."""

    async def call(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)
        return await super().call(*args, **kwargs)


# =================================================================== 1. Bus reconnect


@needs_dbus
async def test_bus_readds_every_match_rule_after_a_reconnect(fake_dbus: type[FakeMessageBus]) -> None:
    bus = Bus()
    bus.add_listener(lambda msg: None)
    reconnects: list[int] = []
    bus.on_reconnect.append(lambda: reconnects.append(1))
    rule_a = "type='signal',sender='org.a'"
    rule_b = "type='signal',sender='org.b'"
    await bus.match(rule_a)
    await bus.match(rule_b)
    fake_dbus.connections[0].drop()
    await until(lambda: len(fake_dbus.connections) == 2)
    second = fake_dbus.connections[1]
    await until(lambda: [body for member, body in second.sent if member == "AddMatch"] == [[rule_a], [rule_b]])
    await until(lambda: reconnects == [1])  # once, not per rule
    bus.close()


@needs_dbus
async def test_bus_watches_the_new_connection_too(fake_dbus: type[FakeMessageBus]) -> None:
    bus = Bus()
    bus.add_listener(lambda msg: None)
    await bus.match("type='signal',sender='org.a'")
    fake_dbus.connections[0].drop()
    await until(lambda: len(fake_dbus.connections) == 2)
    fake_dbus.connections[1].drop()
    await until(lambda: len(fake_dbus.connections) == 3)  # the second loss is noticed too
    bus.close()


# =============================================================== 2. Bus.from_service


@needs_dbus
async def test_from_service_accepts_only_the_owner_of_the_name(fake_dbus: type[FakeMessageBus]) -> None:
    bus = Bus()
    name = "org.example.Svc"
    assert await bus.owner(name) == ":1.99"
    assert bus.from_service(SimpleNamespace(sender=":1.99"), name) is True
    assert bus.from_service(SimpleNamespace(sender=":1.666"), name) is False  # another local program
    assert bus.from_service(SimpleNamespace(interface="x"), name) is True  # no sender: nothing to check
    await until(lambda: bus._owners.get(name) == ":1.99")  # the owner is looked up again after a stranger
    bus.close()


# ================================================================= 3. portal activation


class OwnedBus(FakeBus):
    """The portal's unique name is ':1.5': signals from any other sender are not from the portal."""

    def from_service(self, msg: Any, name: str) -> bool:
        return getattr(msg, "sender", None) == ":1.5"


async def test_portal_ignores_an_activation_from_another_sender() -> None:
    bus = OwnedBus()
    portal = PortalHotkeys(bus)  # type: ignore[arg-type]
    portal.session = "/session/1"
    bus.add_listener(portal._on_message)
    activated: list[str] = []
    portal.on_activate = activated.append
    body = ["/session/1", "ctrl-alt-b", 0, {}]
    bus.signal(sender=":1.66", interface="org.freedesktop.portal.GlobalShortcuts", member="Activated", body=body)
    assert activated == []
    bus.signal(sender=":1.5", interface="org.freedesktop.portal.GlobalShortcuts", member="Activated", body=body)
    assert activated == ["ctrl-alt-b"]


# ============================================================ 4. portal reset on reconnect


class ResettingBackend:
    """A hotkey backend that can lose its bindings: it says so with `on_reset`."""

    def __init__(self) -> None:
        self.on_activate = lambda _id: None
        self.on_reset = lambda: None
        self.applied: list[dict[str, tuple[Shortcut, str]]] = []

    async def apply(self, wanted: dict[str, tuple[Shortcut, str]]) -> dict[str, tuple[str, str]]:
        self.applied.append(dict(wanted))
        return {sid: ("green", sc.label) for sid, (sc, _) in wanted.items()}

    async def close(self) -> None:
        pass


async def settle() -> None:
    await asyncio.sleep(Hotkeys.DEBOUNCE * 3)


async def test_portal_reconnect_forgets_the_session_and_calls_on_reset() -> None:
    bus = FakeBus()
    portal = PortalHotkeys(bus)  # type: ignore[arg-type]
    await portal._setup()  # registers the reconnect hook on the bus
    portal.session = "/session/1"
    resets: list[str] = []
    portal.on_reset = lambda: resets.append("reset")
    assert len(bus.on_reconnect) == 1
    for callback in bus.on_reconnect:  # the bus was replaced
        callback()
    assert portal.session is None
    assert portal._ready is False
    assert resets == ["reset"]


async def test_hotkeys_binds_again_after_the_backend_lost_its_bindings() -> None:
    backend = ResettingBackend()
    hk = Hotkeys(backend)  # type: ignore[arg-type]
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, lambda *_: None)
    await settle()
    assert len(backend.applied) == 1
    backend.on_reset()  # wired by Hotkeys to reschedule the bind
    await settle()
    assert len(backend.applied) == 2
    assert set(backend.applied[1]) == {"ctrl-alt-a"}


# ================================================================ 5. notifier setup


@needs_dbus
async def test_two_first_notifications_listen_once_and_act_once() -> None:
    bus = SlowBus({"GetCapabilities": [["actions"]], "Notify": [5]})
    n = DBusNotifier(bus)  # type: ignore[arg-type]
    actions: list[tuple[int, str]] = []
    n.on_action = lambda i, a: actions.append((i, a))
    await asyncio.gather(
        n.notify("first", "", ["Ok"], "normal", 0),
        n.notify("second", "", ["Ok"], "normal", 0),
    )
    assert sum(1 for listener in bus.listeners if listener == n._on_message) == 1
    # the setup itself ran once: one capabilities query, one match rule (Bus.add_listener dedupes by itself)
    assert [c[2] for c in bus.calls].count("GetCapabilities") == 1
    assert bus.matches.count(f"type='signal',sender='{NOTIFICATIONS}',interface='{NOTIFICATIONS}'") == 1
    bus.signal(interface=NOTIFICATIONS, member="ActionInvoked", body=[5, "0"])
    assert actions == [(5, "0")]


@needs_dbus
async def test_failed_notifier_setup_adds_no_listener() -> None:
    bus = SlowBus({"GetCapabilities": DesktopError("ServiceUnknown")})
    n = DBusNotifier(bus)  # type: ignore[arg-type]
    for _ in range(3):
        with pytest.raises(DesktopError, match="no notification service"):
            await n.notify("a", "", [], "normal", 0)
    assert bus.listeners == []


# ==================================================== 6. idle watches after a compositor restart


GLOBALS = [("wl_compositor", 4), ("wl_seat", 7), ("ext_idle_notifier_v1", 2)]


class FakeCompositor:
    """Speaks just enough Wayland: registry globals, sync, idle notifications."""

    def __init__(self, path: Path, globals_: list[tuple[str, int]]) -> None:
        self.path = path
        self.globals = globals_
        self.notifications: dict[int, int] = {}  # object id -> timeout ms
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
                    self.send(cb, wayland.EV_DONE, 0)
                elif obj == registry and opcode == wayland.BIND:
                    interface, offset = wayland.read_string(body, 4)
                    _version, new_id = struct.unpack_from("<II", body, offset)
                    if interface == wayland.NOTIFIER:
                        notifier = new_id
                elif obj == notifier and opcode == wayland.GET_IDLE_NOTIFICATION:
                    new_id, ms, _seat = struct.unpack_from("<III", body)
                    self.notifications[new_id] = ms
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
        if self.server:
            self.server.close()


async def test_idle_watches_are_armed_again_after_the_compositor_drops_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "wayland-0"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sources, "linux_session", lambda: "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", str(path))  # absolute: used as the socket path
    monkeypatch.setattr(IdleMonitor, "RETRY", 0.05)
    first = FakeCompositor(path, GLOBALS)
    await first.start()
    mon = IdleMonitor()
    events: list[str] = []
    second: FakeCompositor | None = None
    try:
        h1 = await mon.watch(30, lambda: events.append("idle30"), lambda: None)
        await mon.watch(60, lambda: None, lambda: None)
        await until(lambda: len(first.notifications) == 2)
        await first.close()  # the connection and the listening socket go away
        path.unlink(missing_ok=True)
        second = FakeCompositor(path, GLOBALS)
        await second.start()  # the restarted compositor
        await until(lambda: sorted(second.notifications.values()) == [30000, 60000], timeout=5)
        second.send(mon._wayland_ids[h1], wayland.EV_IDLED)
        await until(lambda: events == ["idle30"])
    finally:
        await mon.close()
        if second is not None:
            await second.close()
        await first.close()


# ============================================================= 7. open_target stderr


async def test_open_target_does_not_block_a_child_that_writes_a_lot_to_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    # 3 MB on stderr: a pipe nobody reads would block the child forever
    monkeypatch.setattr(sources, "open_command", lambda target: ["sh", "-c", "head -c 3000000 /dev/zero >&2; touch DONE; sleep 5"])
    await open_target("x", wait=0.3)
    await until(lambda: (tmp_path / "DONE").exists(), timeout=5)


async def test_open_target_reports_a_fast_failure_from_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "open_command", lambda target: ["sh", "-c", "echo boom >&2; exit 1"])
    with pytest.raises(DesktopError, match="boom"):
        await open_target("x")


# ================================================================ 8. darwin keep awake


@pytest.mark.parametrize("what", ["sleep", "screen"])
def test_darwin_keep_awake_is_bound_to_this_process(monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    cmd = Inhibitor.command(what, "backup")  # type: ignore[arg-type]
    assert cmd[0] == "caffeinate"
    assert cmd[cmd.index("-w") + 1] == str(os.getpid())  # caffeinate stops when Wirefly exits


# ================================================================== 9. project lock


def test_lock_acquire_release_acquire(tmp_path: Path) -> None:
    lock = desktop.ProjectLock(tmp_path)
    assert lock.acquire()
    lock.release()
    assert not lock.path.exists()
    assert lock.acquire()
    lock.release()
    assert not lock.path.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="flock")
def test_lock_on_a_replaced_file_locks_the_file_the_path_names(tmp_path: Path) -> None:
    path = tmp_path / ".wirefly.lock"
    old = path.open("a+")
    fcntl.flock(old.fileno(), fcntl.LOCK_EX)  # a holder of the old file
    path.unlink()
    path.write_text("")  # the path now names a new file
    lock = desktop.ProjectLock(tmp_path)
    assert lock.acquire()
    other = path.open("a+")
    try:
        with pytest.raises(OSError):  # the new file is the one that is held
            fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        other.close()
        lock.release()
        old.close()


def test_lock_fails_without_holding_anything_when_the_file_keeps_changing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = desktop._same_file
    checks: list[int] = []

    def never_the_same(f: Any, path: Path) -> bool:
        checks.append(1)
        return False

    monkeypatch.setattr(desktop, "_same_file", never_the_same)
    lock = desktop.ProjectLock(tmp_path)
    assert lock.acquire() is False
    assert len(checks) == 5  # every attempt is tried, then given up
    assert lock._file is None
    monkeypatch.setattr(desktop, "_same_file", original)
    assert desktop.ProjectLock(tmp_path).acquire() is True  # nothing was left locked
    desktop.ProjectLock(tmp_path).release()


# =================================================================== 10. exec_line


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["/usr/bin/x"], "/usr/bin/x"),
        (["/home/me/My Apps/py", "-m", "m"], '"/home/me/My Apps/py" -m m'),
        (["/w/100%/x"], "/w/100%%/x"),
        # quoted, each of " ` $ \ escaped by a backslash, then every backslash doubled
        (['a"b$c`d\\e'], r'"a\\"b\\$c\\`d\\\\e"'),
    ],
    ids=["plain", "space", "percent", "quotes-dollar-backtick-backslash"],
)
def test_exec_line_quoting(command: list[str], expected: str) -> None:
    assert exec_line(command) == expected


# ========================================================= 11. launcher and relative --ui


class _Stop(Exception):
    """Stops main() right where the server would be created."""


def test_relative_ui_is_resolved_before_moving_into_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("webview")
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<html></html>")
    (tmp_path / "p").mkdir()
    monkeypatch.chdir(tmp_path)  # restored at teardown, even though main() moves into the project
    recorded: list[Path] = []

    def fake_create_app(project: Path, ui_dir: Path, registry: Any) -> None:
        recorded.append(ui_dir)
        raise _Stop()

    sockets: list[Any] = []
    real_bind = desktop.bind_socket

    def bind(host: str, preferred: int, tries: int = 10) -> Any:
        sock = real_bind("127.0.0.1", 0)  # never a fixed port
        sockets.append(sock)
        return sock

    monkeypatch.setattr("wirefly.server.create_app", fake_create_app)
    monkeypatch.setattr(install, "install_desktop_entry", lambda icon, base=None: None)
    monkeypatch.setattr(desktop, "bind_socket", bind)
    monkeypatch.setattr(system, "DIALOGS", system.DIALOGS)  # main() sets it: restored afterwards
    try:
        with pytest.raises(_Stop):
            desktop.main([str(tmp_path / "p"), "--ui", "ui"])
    finally:
        for sock in sockets:
            sock.close()
    assert recorded == [(tmp_path / "ui").resolve()]
