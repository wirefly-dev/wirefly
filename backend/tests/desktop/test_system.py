"""The OS layer of the desktop nodes, with fakes for D-Bus and sandboxed commands for the clipboard."""

import asyncio
import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from wirefly.desktop import install, system
from wirefly.desktop.system import (
    APP_ID,
    Clipboard,
    DBusNotifier,
    DesktopError,
    DesktopSystem,
    Hotkeys,
    PortalHotkeys,
    Shortcut,
    hyprland_binds,
    make_clipboard,
    run,
    system_of,
)

HAS_DBUS = importlib.util.find_spec("dbus_fast") is not None
needs_dbus = pytest.mark.skipif(not HAS_DBUS, reason="dbus-fast (desktop extra) not installed")
if HAS_DBUS:
    from dbus_fast import Variant

# ============================================================================ Shortcut


@pytest.mark.parametrize(
    ("text", "label", "sid", "xdg", "pyn"),
    [
        ("Ctrl+Alt+B", "Ctrl+Alt+B", "ctrl-alt-b", "CTRL+ALT+b", "<ctrl>+<alt>+b"),
        ("alt+ctrl+b", "Ctrl+Alt+B", "ctrl-alt-b", "CTRL+ALT+b", "<ctrl>+<alt>+b"),  # order normalized
        ("cmd + shift + space", "Shift+Super+Space", "shift-super-space", "SHIFT+LOGO+space", "<shift>+<cmd>+<space>"),
        ("F5", "F5", "f5", "F5", "<f5>"),
        ("super+F12", "Super+F12", "super-f12", "LOGO+F12", "<cmd>+<f12>"),
        ("alt+esc", "Alt+Esc", "alt-escape", "ALT+Escape", "<alt>+<esc>"),
        ("ctrl+pgup", "Ctrl+PageUp", "ctrl-pageup", "CTRL+Prior", "<ctrl>+<page_up>"),
        ("Control+Option+7", "Ctrl+Alt+7", "ctrl-alt-7", "CTRL+ALT+7", "<ctrl>+<alt>+7"),
        ("win+return", "Super+Enter", "super-enter", "LOGO+Return", "<cmd>+<enter>"),
        ("Print", "Print", "print", "Print", "<print_screen>"),
        ("F24", "F24", "f24", "F24", "<f24>"),
    ],
)
def test_shortcut_forms(text: str, label: str, sid: str, xdg: str, pyn: str) -> None:
    s = Shortcut.parse(text)
    assert (s.label, s.id, s.xdg, s.pynput) == (label, sid, xdg, pyn)
    assert Shortcut.parse(s.label) == s  # the label parses back to the same shortcut


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "looks like"),
        ("   ", "looks like"),
        ("ctrl+", "looks like"),
        ("+a", "looks like"),
        ("b", "at least one modifier"),
        ("space", "at least one modifier"),
        ("hyper+a", "unknown modifier"),
        ("ctrl+ctrl+a", "twice"),
        ("ctrl+control+a", "twice"),
        ("ctrl+alt", "needs a key"),
        ("ctrl+é", "unsupported key"),
        ("ctrl+ab", "unsupported key"),
        ("ctrl+f25", "unsupported key"),
        ("ctrl+,", "unsupported key"),
    ],
)
def test_shortcut_rejects(text: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        Shortcut.parse(text)


# ====================================================================== Hotkeys manager


class FakeBackend:
    def __init__(self) -> None:
        self.on_activate = lambda _id: None
        self.applied: list[dict[str, tuple[Shortcut, str]]] = []
        self.result: dict[str, tuple[str, str]] | Exception | None = None
        self.closed = False

    async def apply(self, wanted):
        self.applied.append(dict(wanted))
        if isinstance(self.result, Exception):
            raise self.result
        if self.result is not None:
            return self.result
        return {sid: ("green", sc.label) for sid, (sc, _) in wanted.items()}

    async def close(self) -> None:
        self.closed = True


def recorder() -> tuple[list[tuple[str, str]], Any]:
    seen: list[tuple[str, str]] = []
    return seen, lambda color, text: seen.append((color, text))


async def settle() -> None:
    await asyncio.sleep(Hotkeys.DEBOUNCE * 3)


async def test_hotkeys_batches_registrations() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    s1, st1 = recorder()
    s2, st2 = recorder()
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st1)
    hk.register(Shortcut.parse("ctrl+alt+b"), "B!", lambda: None, st2)
    await settle()
    assert len(backend.applied) == 1  # one bind for a whole deploy
    assert set(backend.applied[0]) == {"ctrl-alt-a", "ctrl-alt-b"}
    assert backend.applied[0]["ctrl-alt-a"][1] == "Wirefly: Ctrl+Alt+A"  # default description
    assert backend.applied[0]["ctrl-alt-b"][1] == "B!"
    assert s1 == [("yellow", "registering…"), ("green", "Ctrl+Alt+A")]
    assert s2[-1] == ("green", "Ctrl+Alt+B")


async def test_same_shortcut_twice_is_bound_once_and_fires_both() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    fired: list[str] = []
    hk.register(Shortcut.parse("ctrl+alt+a"), "first", lambda: fired.append("a"), lambda *_: None)
    hk.register(Shortcut.parse("alt+ctrl+a"), "second", lambda: fired.append("b"), lambda *_: None)
    await settle()
    assert backend.applied[-1]["ctrl-alt-a"][1] == "first"
    backend.on_activate("ctrl-alt-a")
    assert sorted(fired) == ["a", "b"]


async def test_activation_only_fires_matching_shortcut() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    fired: list[str] = []
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: fired.append("a"), lambda *_: None)
    hk.register(Shortcut.parse("ctrl+alt+b"), "", lambda: fired.append("b"), lambda *_: None)
    await settle()
    backend.on_activate("ctrl-alt-b")
    backend.on_activate("unknown")
    assert fired == ["b"]


async def test_unregister_rebinds_the_rest() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    a = hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, lambda *_: None)
    hk.register(Shortcut.parse("ctrl+alt+b"), "", lambda: None, lambda *_: None)
    await settle()
    hk.unregister(a)
    hk.unregister(a)  # twice: harmless
    await settle()
    assert set(backend.applied[-1]) == {"ctrl-alt-b"}


async def test_unregister_all_applies_empty_set() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    a = hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, lambda *_: None)
    await settle()
    hk.unregister(a)
    await settle()
    assert backend.applied[-1] == {}


async def test_backend_error_turns_every_status_red() -> None:
    backend = FakeBackend()
    backend.result = DesktopError("no portal here")
    hk = Hotkeys(backend)
    seen, st = recorder()
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st)
    await settle()
    assert seen[-1] == ("red", "no portal here")


async def test_unexpected_backend_failure_does_not_escape() -> None:
    backend = FakeBackend()
    backend.result = KeyError("boom")
    hk = Hotkeys(backend)
    seen, st = recorder()
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st)
    await settle()
    assert seen[-1][0] == "red" and "shortcuts failed" in seen[-1][1]


async def test_missing_status_is_red() -> None:
    backend = FakeBackend()
    backend.result = {}
    hk = Hotkeys(backend)
    seen, st = recorder()
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st)
    await settle()
    assert seen[-1] == ("red", "not registered")


async def test_first_press_turns_a_pending_shortcut_green() -> None:
    backend = FakeBackend()
    backend.result = {"ctrl-alt-a": ("yellow", "bind it in Hyprland: …")}
    hk = Hotkeys(backend)
    seen, st = recorder()
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st)
    await settle()
    assert seen[-1][0] == "yellow"
    backend.on_activate("ctrl-alt-a")
    assert seen[-1] == ("green", "Ctrl+Alt+A")
    backend.on_activate("ctrl-alt-a")
    assert seen.count(("green", "Ctrl+Alt+A")) == 1  # reported once
    hk.register(Shortcut.parse("ctrl+alt+b"), "", lambda: None, lambda *_: None)  # rebind: stays green
    await settle()
    assert seen[-1] == ("green", "Ctrl+Alt+A")


async def test_status_not_sent_to_removed_registration() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    seen, st = recorder()
    a = hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: None, st)
    hk.unregister(a)
    await settle()
    assert seen == [("yellow", "registering…")]


async def test_close_stops_everything() -> None:
    backend = FakeBackend()
    hk = Hotkeys(backend)
    fired: list[int] = []
    hk.register(Shortcut.parse("ctrl+alt+a"), "", lambda: fired.append(1), lambda *_: None)
    await hk.close()
    assert backend.closed
    backend.on_activate("ctrl-alt-a")
    assert fired == []


# ======================================================================== fake D-Bus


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


def portal_with(bus: FakeBus, bound: dict[str, str] | None, code: int = 0) -> PortalHotkeys:
    """A PortalHotkeys whose requests are answered like the real portal."""
    portal = PortalHotkeys(bus)  # type: ignore[arg-type]

    def answer(path, iface, member, body):
        if iface != "org.freedesktop.portal.GlobalShortcuts":
            return
        options = body[-1]
        token = options["handle_token"].value
        req = f"/org/freedesktop/portal/desktop/request/1_42/{token}"
        if member == "CreateSession":
            results = {"session_handle": Variant("s", "/session/1")}
        else:
            shortcuts = [(sid, {"trigger_description": Variant("s", t)}) for sid, t in (bound or {}).items()]
            results = {"shortcuts": Variant("a(sa{sv})", shortcuts)}
        asyncio.get_running_loop().call_soon(lambda: bus.signal(path=req, interface="org.freedesktop.portal.Request", member="Response", body=[code, results]))

    bus.on_call = answer
    return portal


@pytest.fixture
def no_hyprland(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HYPRLAND_INSTANCE_SIGNATURE", raising=False)


@needs_dbus
async def test_portal_binds_and_reports_triggers(no_hyprland: None) -> None:
    bus = FakeBus()
    portal = portal_with(bus, {"ctrl-alt-b": "Ctrl+Alt+B (KDE)"})
    statuses = await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "do it")})
    assert statuses == {"ctrl-alt-b": ("green", "Ctrl+Alt+B (KDE)")}
    members = [c[2] for c in bus.calls]
    assert members[:3] == ["Register", "Get", "CreateSession"] and "BindShortcuts" in members
    register = next(c for c in bus.calls if c[2] == "Register")
    assert register[3][0] == APP_ID
    bind = next(c for c in bus.calls if c[2] == "BindShortcuts")
    session, shortcuts, parent, _ = bind[3]
    assert session == "/session/1" and parent == ""
    sid, props = shortcuts[0]
    assert sid == "ctrl-alt-b"
    assert props["description"].value == "do it" and props["preferred_trigger"].value == "CTRL+ALT+b"


@needs_dbus
async def test_portal_without_trigger_uses_the_label(no_hyprland: None) -> None:
    portal = portal_with(FakeBus(), {"ctrl-alt-b": ""})
    assert await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")}) == {"ctrl-alt-b": ("green", "Ctrl+Alt+B")}


@needs_dbus
async def test_portal_on_hyprland_asks_to_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "x")

    async def binds() -> dict[str, str]:
        return {"ctrl-alt-c": "CTRL+ALT+C"}

    monkeypatch.setattr(system, "hyprland_binds", binds)
    portal = portal_with(FakeBus(), {"ctrl-alt-b": "", "ctrl-alt-c": ""})
    statuses = await portal.apply({sid: (Shortcut.parse(sid.replace("-", "+")), "") for sid in ("ctrl-alt-b", "ctrl-alt-c")})
    assert statuses["ctrl-alt-b"] == ("yellow", f"bind it in Hyprland: global, {APP_ID}:ctrl-alt-b")
    assert statuses["ctrl-alt-c"] == ("green", "CTRL+ALT+C")


@needs_dbus
async def test_portal_shortcut_missing_from_answer_is_refused(no_hyprland: None) -> None:
    portal = portal_with(FakeBus(), {})
    assert await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")}) == {"ctrl-alt-b": ("red", "refused by the portal")}


@needs_dbus
async def test_portal_refusal(no_hyprland: None) -> None:
    portal = portal_with(FakeBus(), {}, code=1)
    with pytest.raises(DesktopError, match="refused"):
        await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")})


@needs_dbus
async def test_portal_missing(no_hyprland: None) -> None:
    bus = FakeBus({"Get": DesktopError("no such interface")})
    portal = portal_with(bus, {})
    with pytest.raises(DesktopError, match="GlobalShortcuts portal"):
        await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")})


@needs_dbus
async def test_portal_registry_refusal_is_harmless(no_hyprland: None) -> None:
    portal = portal_with(FakeBus({"Register": DesktopError("App info not found")}), {"ctrl-alt-b": ""})
    assert (await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")}))["ctrl-alt-b"][0] == "green"


@needs_dbus
async def test_portal_rebind_closes_the_old_session(no_hyprland: None) -> None:
    bus = FakeBus()
    portal = portal_with(bus, {"ctrl-alt-b": ""})
    await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")})
    await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")})
    closes = [c for c in bus.calls if c[2] == "Close"]
    assert closes and closes[0][0] == "/session/1"
    await portal.apply({})
    assert portal.session is None


@needs_dbus
async def test_portal_activation_is_filtered_by_session(no_hyprland: None) -> None:
    bus = FakeBus()
    portal = portal_with(bus, {"ctrl-alt-b": ""})
    got: list[str] = []
    portal.on_activate = got.append
    await portal.apply({"ctrl-alt-b": (Shortcut.parse("ctrl+alt+b"), "")})
    bus.signal(interface="org.freedesktop.portal.GlobalShortcuts", member="Activated", body=["/session/other", "ctrl-alt-b", 0, {}])
    bus.signal(interface="org.freedesktop.portal.GlobalShortcuts", member="Activated", body=["/session/1", "ctrl-alt-b", 0, {}])
    assert got == ["ctrl-alt-b"]


async def test_hyprland_binds_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    binds = [
        {"dispatcher": "global", "arg": f"{APP_ID}:ctrl-alt-b", "modmask": 12, "key": "b"},
        {"dispatcher": "global", "arg": f"{APP_ID}:super-shift-f5", "modmask": 65, "key": "F5"},
        {"dispatcher": "global", "arg": "omarchy:menu", "modmask": 64, "key": "m"},
        {"dispatcher": "exec", "arg": "kitty", "modmask": 64, "key": "t"},
        {"dispatcher": "__lua", "arg": "4", "modmask": 0, "key": "x"},
    ]

    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        assert cmd[:2] == ("hyprctl", "binds")
        return 0, json.dumps(binds).encode(), b""

    monkeypatch.setattr(system, "run", fake_run)
    assert await hyprland_binds() == {"ctrl-alt-b": "Ctrl+Alt+B", "super-shift-f5": "Shift+Super+F5"}


@pytest.mark.parametrize("output", [b"not json", b"{}", b"null"])
async def test_hyprland_binds_tolerates_garbage(monkeypatch: pytest.MonkeyPatch, output: bytes) -> None:
    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        return 0, output, b""

    monkeypatch.setattr(system, "run", fake_run)
    assert await hyprland_binds() == {}


async def test_hyprland_binds_without_hyprctl(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run(*cmd: str, **_: Any) -> tuple[int, bytes, bytes]:
        raise DesktopError("hyprctl is not installed")

    monkeypatch.setattr(system, "run", fake_run)
    assert await hyprland_binds() == {}


# ===================================================================== notifications


@needs_dbus
async def test_dbus_notify_arguments() -> None:
    bus = FakeBus({"GetCapabilities": [["actions", "body-markup"]], "Notify": [42]})
    n = DBusNotifier(bus, "/icon.png")  # type: ignore[arg-type]
    nid = await n.notify("Title", "a < b & c", ["Snooze", "Done"], "critical", 2.5)
    assert nid == 42
    body = next(c for c in bus.calls if c[2] == "Notify")[3]
    app, replaces, icon, title, text, actions, hints, expire = body
    assert (app, replaces, icon, title) == ("Wirefly", 0, "/icon.png", "Title")
    assert text == "a &lt; b &amp; c"  # escaped for servers that render markup
    assert actions == ["default", "", "0", "Snooze", "1", "Done"]
    assert hints["urgency"].value == 2
    assert expire == 2500


@needs_dbus
async def test_dbus_notify_plain_server() -> None:
    bus = FakeBus({"GetCapabilities": [["body"]], "Notify": [7]})
    n = DBusNotifier(bus)  # type: ignore[arg-type]
    await n.notify("T", "a < b", ["X"], "low", 0)
    _, _, _, _, text, actions, hints, expire = next(c for c in bus.calls if c[2] == "Notify")[3]
    assert text == "a < b" and actions == [] and hints["urgency"].value == 0 and expire == -1


@needs_dbus
async def test_dbus_notify_capabilities_asked_once() -> None:
    bus = FakeBus({"GetCapabilities": [["actions"]], "Notify": [1]})
    n = DBusNotifier(bus)  # type: ignore[arg-type]
    await n.notify("a", "", [], "normal", 0)
    await n.notify("b", "", [], "normal", 0)
    assert [c[2] for c in bus.calls].count("GetCapabilities") == 1


@needs_dbus
async def test_dbus_notify_without_service() -> None:
    n = DBusNotifier(FakeBus({"GetCapabilities": DesktopError("ServiceUnknown")}))  # type: ignore[arg-type]
    with pytest.raises(DesktopError, match="no notification service"):
        await n.notify("a", "", [], "normal", 0)


@needs_dbus
async def test_dbus_notify_signals() -> None:
    bus = FakeBus({"GetCapabilities": [["actions"]], "Notify": [5]})
    n = DBusNotifier(bus)  # type: ignore[arg-type]
    actions: list[tuple[int, str]] = []
    closed: list[int] = []
    n.on_action = lambda i, a: actions.append((i, a))
    n.on_closed = closed.append
    await n.notify("a", "", ["Ok"], "normal", 0)
    bus.signal(interface="org.freedesktop.Notifications", member="ActionInvoked", body=[5, "0"])
    bus.signal(interface="org.freedesktop.Notifications", member="NotificationClosed", body=[5, 2])
    bus.signal(interface="org.other", member="ActionInvoked", body=[5, "x"])
    assert actions == [(5, "0")] and closed == [5]
    await n.close()
    bus.signal(interface="org.freedesktop.Notifications", member="ActionInvoked", body=[5, "0"])
    assert actions == [(5, "0")]


class FakeNotifier:
    def __init__(self) -> None:
        self.on_action = lambda _i, _a: None
        self.on_closed = lambda _i: None
        self.next = 0

    async def notify(self, *args: Any) -> int:
        self.next += 1
        return self.next

    async def close(self) -> None:
        pass


async def test_system_routes_actions_to_their_notification() -> None:
    fake = FakeNotifier()
    sysm = DesktopSystem(notifier=fake)  # type: ignore[arg-type]
    got: list[tuple[str, str]] = []
    a = await sysm.notify("a", "", [], on_action=lambda k: got.append(("a", k)))
    b = await sysm.notify("b", "", [], on_action=lambda k: got.append(("b", k)))
    fake.on_action(b, "0")
    fake.on_action(a, "default")
    fake.on_action(99, "0")  # unknown notification
    assert got == [("b", "0"), ("a", "default")]
    fake.on_closed(a)
    fake.on_action(a, "0")
    assert len(got) == 2


async def test_system_forget() -> None:
    fake = FakeNotifier()
    sysm = DesktopSystem(notifier=fake)  # type: ignore[arg-type]
    got: list[str] = []

    def cb(key: str) -> None:
        got.append(key)

    nid = await sysm.notify("a", "", [], on_action=cb)
    sysm.forget(cb)
    fake.on_action(nid, "0")
    assert got == []


async def test_system_bounds_pending_notifications() -> None:
    fake = FakeNotifier()
    sysm = DesktopSystem(notifier=fake)  # type: ignore[arg-type]
    got: list[int] = []
    for i in range(system.MAX_PENDING_NOTIFICATIONS + 10):
        await sysm.notify("a", "", [], on_action=lambda _k, i=i: got.append(i))
    fake.on_action(1, "0")  # the oldest was dropped
    fake.on_action(fake.next, "0")
    assert got == [system.MAX_PENDING_NOTIFICATIONS + 9]


async def test_unsupported_platform_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "sunos5")
    with pytest.raises(DesktopError, match="not supported"):
        await DesktopSystem().notify("a", "b", [])


def test_system_of_is_shared_and_replaceable() -> None:
    rt = SimpleNamespace(services={})
    first = system_of(rt)
    assert system_of(rt) is first
    fake = object()
    rt2 = SimpleNamespace(services={"desktop": fake})
    assert system_of(rt2) is fake


# ========================================================================= clipboard


def sandbox_clipboard(tmp_path: Path, **kw: Any) -> Clipboard:
    """A clipboard stored in a file, driven by shell commands like the real tools."""
    store = tmp_path / "clip"
    store.write_text("")
    return Clipboard(["sh", "-c", f'cat "{store}"'], ["sh", "-c", f'cat > "{store}"'], **kw)


async def test_clipboard_roundtrip(tmp_path: Path) -> None:
    c = sandbox_clipboard(tmp_path)
    await c.write("héllo ✓\nline 2")
    assert await c.read() == "héllo ✓\nline 2"


async def test_clipboard_write_does_not_wait_for_background_server(tmp_path: Path) -> None:
    store = tmp_path / "clip"
    # like wl-copy / xclip: the command returns but leaves a process holding its output
    c = Clipboard(["sh", "-c", f'cat "{store}"'], ["sh", "-c", f'cat > "{store}"; (sleep 3 &)'])
    loop = asyncio.get_running_loop()
    start = loop.time()
    await c.write("x")
    assert loop.time() - start < 1.5
    assert store.read_text() == "x"


async def test_clipboard_empty_code_reads_empty(tmp_path: Path) -> None:
    c = Clipboard(["sh", "-c", "echo 'Nothing is copied' >&2; exit 1"], ["true"], empty_codes=(1,))
    assert await c.read() == ""


async def test_clipboard_read_failure(tmp_path: Path) -> None:
    c = Clipboard(["sh", "-c", "echo oops >&2; exit 3"], ["true"])
    with pytest.raises(DesktopError, match="oops"):
        await c.read()


async def test_clipboard_write_failure() -> None:
    c = Clipboard(["true"], ["sh", "-c", "exit 4"])
    with pytest.raises(DesktopError, match="exited with 4"):
        await c.write("x")


async def test_missing_tool() -> None:
    c = Clipboard(["wirefly-no-such-tool"], ["wirefly-no-such-tool"])
    with pytest.raises(DesktopError, match="not installed"):
        await c.read()


async def test_run_timeout() -> None:
    with pytest.raises(DesktopError, match="did not answer"):
        await run("sleep", "5", timeout=0.1)


async def test_run_passes_env() -> None:
    code, out, _ = await run("sh", "-c", 'printf "%s" "$BN_TEST"', env={"BN_TEST": "yes"})
    assert (code, out) == (0, b"yes")


async def wait_for(cond: Any, timeout: float = 3) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        assert loop.time() < end, "condition not met in time"
        await asyncio.sleep(0.02)


async def test_clipboard_polling_watch(tmp_path: Path) -> None:
    store = tmp_path / "clip"
    c = sandbox_clipboard(tmp_path, poll=0.02)
    store.write_text("before")
    got: list[str] = []
    c.watch(got.append)
    await asyncio.sleep(0.1)
    assert got == []  # the content at start is not a change
    store.write_text("one")
    await wait_for(lambda: got == ["one"])
    store.write_text("one")
    await asyncio.sleep(0.1)
    assert got == ["one"]  # same text again: no change
    store.write_text("")
    await wait_for(lambda: got == ["one", ""])
    await c.unwatch(got.append)
    store.write_text("after")
    await asyncio.sleep(0.1)
    assert got == ["one", ""]


async def test_clipboard_watch_shared_between_listeners(tmp_path: Path) -> None:
    store = tmp_path / "clip"
    c = sandbox_clipboard(tmp_path, poll=0.02)
    a: list[str] = []
    b: list[str] = []
    c.watch(a.append)
    c.watch(b.append)
    task = c._task
    await asyncio.sleep(0.05)
    store.write_text("x")
    await wait_for(lambda: a == ["x"] and b == ["x"])
    await c.unwatch(a.append)
    assert c._task is task and not task.done()  # still needed by b
    await c.unwatch(b.append)
    assert c._task is None and task.done()


async def test_clipboard_event_watch(tmp_path: Path) -> None:
    store = tmp_path / "clip"
    store.write_text("start")
    ticks = tmp_path / "ticks"
    ticks.write_text("")
    # the watcher prints a line per change (like `wl-paste --watch … echo`); the content is read apart
    script = tmp_path / "watch.sh"
    script.write_text(f'tail -n +1 -f "{ticks}"\n')
    c = Clipboard(["sh", "-c", f'cat "{store}"'], ["true"], watch_cmd=["sh", str(script)])
    got: list[str] = []
    c.watch(got.append)
    await asyncio.sleep(0.2)

    def change(text: str) -> None:
        store.write_text(text)
        with ticks.open("a") as f:
            f.write("x\n")

    change("new ✓")
    await wait_for(lambda: got == ["new ✓"])
    change("new ✓")  # same text again: not a change
    await asyncio.sleep(0.2)
    change("")
    await wait_for(lambda: len(got) == 2)
    change("x" * 200_000)  # longer than a pipe line can be: still reported
    await wait_for(lambda: len(got) == 3)
    assert got[1] == "" and len(got[2]) == 200_000
    await c.close()
    assert c._task is None

async def test_clipboard_watch_with_unreadable_clipboard(tmp_path: Path) -> None:
    store = tmp_path / "clip"
    state = tmp_path / "ok"
    c = Clipboard(["sh", "-c", f'test -f "{state}" && cat "{store}" || exit 3'], ["true"], poll=0.02)
    got: list[str] = []
    c.watch(got.append)
    await asyncio.sleep(0.1)
    store.write_text("now readable")
    state.write_text("")
    await wait_for(lambda: got == ["now readable"])
    await c.close()


@pytest.mark.parametrize(
    ("platform", "env", "tools", "expect"),
    [
        ("darwin", {}, [], "pbpaste"),
        ("linux", {"WAYLAND_DISPLAY": "wayland-1"}, ["wl-paste"], "wl-paste"),
        ("linux", {"WAYLAND_DISPLAY": "wayland-1"}, [], "wl-clipboard"),
        ("linux", {"DISPLAY": ":0"}, ["xclip"], "xclip"),
        ("linux", {"DISPLAY": ":0"}, [], "needs xclip"),
        ("linux", {}, [], "no graphical session"),
        ("win32", {}, [], "not supported"),
    ],
)
def test_make_clipboard_per_platform(monkeypatch: pytest.MonkeyPatch, platform: str, env: dict, tools: list, expect: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    for key in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(system.shutil, "which", lambda name: f"/usr/bin/{name}" if name in tools else None)
    made = make_clipboard()
    if isinstance(made, DesktopError):
        assert expect in str(made)
    else:
        assert made.read_cmd[0] == expect
        if expect == "wl-paste":
            assert made.watch_cmd and "--watch" in made.watch_cmd


def test_system_clipboard_error_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(DesktopError, match="not supported"):
        DesktopSystem().clipboard()


async def test_desktop_system_close_with_nothing_created() -> None:
    await DesktopSystem().close()


# ====================================================================== desktop entry


def test_desktop_entry_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    icon = tmp_path / "icon.png"
    icon.write_bytes(b"png")
    entry = install.install_desktop_entry(icon, base=tmp_path / "share")
    assert entry == tmp_path / "share" / "applications" / f"{APP_ID}.desktop"
    text = entry.read_text()
    assert "Name=Wirefly" in text and f"Icon={APP_ID}" in text and f"StartupWMClass={APP_ID}" in text
    assert (tmp_path / "share/icons/hicolor/512x512/apps" / f"{APP_ID}.png").read_bytes() == b"png"
    assert install.install_desktop_entry(icon, base=tmp_path / "share") is None  # unchanged: not rewritten


def test_desktop_entry_refreshed_when_command_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(install, "launch_command", lambda: ["/old/wirefly-desktop"])
    entry = install.install_desktop_entry(None, base=tmp_path)
    assert entry and "Exec=/old/wirefly-desktop" in entry.read_text() and "Icon=wirefly" in entry.read_text()
    monkeypatch.setattr(install, "launch_command", lambda: ["/new path/Wirefly"])
    entry = install.install_desktop_entry(None, base=tmp_path)
    assert entry and 'Exec="/new path/Wirefly"' in entry.read_text()


def test_desktop_entry_only_on_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert install.install_desktop_entry(None, base=tmp_path) is None
    assert not any(tmp_path.iterdir())


def test_desktop_entry_unwritable_is_not_fatal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert install.install_desktop_entry(None, base=blocker) is None  # base is a file: OSError swallowed


def test_launch_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/Wirefly/Wirefly")
    assert install.launch_command() == ["/opt/Wirefly/Wirefly"]
    monkeypatch.delattr(sys, "frozen")
    script = tmp_path / "wirefly-desktop"
    script.write_text("")
    monkeypatch.setattr(sys, "argv", [str(script)])
    assert install.launch_command() == [str(script)]
    monkeypatch.setattr(sys, "argv", ["/usr/lib/python/pytest"])
    assert install.launch_command()[1:] == ["-m", "wirefly.desktop"]


async def test_closing_pynput_hotkeys_never_blocks_the_event_loop() -> None:
    """pynput's stop() is synchronous: it runs in a thread, and at most 2 s are waited for it."""
    import time

    from wirefly.desktop.system import PynputHotkeys

    class SlowListener:
        stopped = False

        def stop(self) -> None:
            time.sleep(0.3)
            SlowListener.stopped = True

    hk = PynputHotkeys()
    hk.listener = SlowListener()
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    ticker = asyncio.create_task(tick())
    await hk.close()
    ticker.cancel()
    assert SlowListener.stopped and hk.listener is None
    assert ticks > 10  # the loop kept running while the listener stopped
