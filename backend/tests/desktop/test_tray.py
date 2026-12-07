"""The Windows tray icon (pystray), with a fake pystray: the real one needs a Windows desktop."""

from __future__ import annotations

import sys
import threading
import types

import pytest

from wirefly.desktop import tray as tray_mod


class FakeItem:
    def __init__(self, text, action, default=False):
        self.text, self.action, self.default = text, action, default


class FakeMenu:
    def __init__(self, *items):
        self.items = items


class FakeIcon:
    def __init__(self, name, image=None, title=None, menu=None):
        self.name, self.image, self.title, self.menu = name, image, title, menu
        self.detached = self.stopped = False

    def run_detached(self):
        self.detached = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def windows(monkeypatch):
    fake = types.ModuleType("pystray")
    fake.Icon, fake.Menu, fake.MenuItem = FakeIcon, FakeMenu, FakeItem
    monkeypatch.setitem(sys.modules, "pystray", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    return fake


def callbacks():
    events = {"open": threading.Event(), "quit": threading.Event()}
    return events, (lambda: events["open"].set()), (lambda: events["quit"].set())


def test_windows_gets_a_tray(windows) -> None:
    _, on_open, on_quit = callbacks()
    t = tray_mod.create_tray("edgechromium", None, "Wirefly — home", on_open, on_quit)
    assert t is not None
    icon = t.handle
    assert icon.detached and icon.title == "Wirefly — home"
    assert [i.text for i in icon.menu.items] == ["Open Wirefly", "Quit Wirefly"]
    assert icon.menu.items[0].default is True


def test_windows_menu_calls_back(windows) -> None:
    events, on_open, on_quit = callbacks()
    icon = tray_mod.create_tray(None, None, "Wirefly", on_open, on_quit).handle
    for item in icon.menu.items:
        item.action(icon, item)
    assert events["open"].wait(2) and events["quit"].wait(2)


def test_tray_stop_stops_icon(windows) -> None:
    _, on_open, on_quit = callbacks()
    t = tray_mod.create_tray(None, None, "Wirefly", on_open, on_quit)
    t.stop()
    assert t.handle.stopped


def test_stop_without_pystray_handle_is_harmless() -> None:
    tray_mod.Tray(("qt tray", "menu")).stop()


def test_no_pystray_no_tray(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "pystray", None)  # import fails
    monkeypatch.setattr(sys, "platform", "win32")
    _, on_open, on_quit = callbacks()
    assert tray_mod.create_tray(None, None, "Wirefly", on_open, on_quit) is None
