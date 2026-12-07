"""System tray icon: Wirefly keeps running (flows, hotkeys…) when its window is closed.

Qt's QSystemTrayIcon on Linux (StatusNotifierItem: waybar, KDE, GNOME with the AppIndicator
extension…), an NSStatusItem on macOS, a pystray icon (its own thread) on Windows. They are created
before the GUI loop starts; menu actions run the given callbacks in a helper thread, so they may call
pywebview.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger("wirefly.desktop")


def _in_thread(fn: Callable[[], None]) -> Callable[..., None]:
    return lambda *_: threading.Thread(target=fn, daemon=True).start()


class Tray:
    """A created tray icon (kept referenced so it is not garbage collected)."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle

    def stop(self) -> None:
        """Remove the icon (pystray runs its own thread; Qt and Cocoa icons go with the GUI loop)."""
        stop = getattr(self.handle, "stop", None)
        if callable(stop):
            stop()


def create_tray(gui: str | None, icon: str | None, title: str, on_open: Callable[[], None], on_quit: Callable[[], None]) -> Tray | None:
    """Show the tray icon; None when the platform or desktop has no tray."""
    try:
        if gui == "qt":
            return _qt_tray(icon, title, on_open, on_quit)
        import sys

        if sys.platform == "darwin":
            return _cocoa_tray(icon, title, on_open, on_quit)
        if sys.platform == "win32":
            return _win_tray(icon, title, on_open, on_quit)
    except Exception:
        log.exception("tray icon")
    return None


def qt_application(app_id: str, name: str) -> Any:
    """Create the QApplication before pywebview does, so the tray can exist (pywebview reuses it)."""
    import sys

    import webview.platforms.qt  # noqa: F401 - imports QtWebEngine before the application exists
    from qtpy.QtGui import QGuiApplication
    from qtpy.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    QGuiApplication.setDesktopFileName(app_id)  # Wayland app id: matches the .desktop entry and its icon
    QGuiApplication.setApplicationName(name)
    app.setQuitOnLastWindowClosed(False)  # a hidden window must not end the app
    return app


def _qt_tray(icon: str | None, title: str, on_open: Callable[[], None], on_quit: Callable[[], None]) -> Tray | None:
    from qtpy.QtGui import QIcon
    from qtpy.QtWidgets import QMenu, QSystemTrayIcon

    if not QSystemTrayIcon.isSystemTrayAvailable():
        log.info("no system tray: closing the window quits Wirefly")
        return None
    tray = QSystemTrayIcon(QIcon(icon) if icon else QIcon())
    tray.setToolTip(title)
    menu = QMenu()
    menu.addAction("Open Wirefly").triggered.connect(_in_thread(on_open))
    menu.addSeparator()
    menu.addAction("Quit Wirefly").triggered.connect(_in_thread(on_quit))
    tray.setContextMenu(menu)

    def activated(reason: Any) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:  # left click
            _in_thread(on_open)()

    tray.activated.connect(activated)
    tray.show()
    return Tray((tray, menu))


def _win_tray(icon: str | None, title: str, on_open: Callable[[], None], on_quit: Callable[[], None]) -> Tray | None:
    import pystray

    image = None
    if icon:
        from PIL import Image

        image = Image.open(icon)
    menu = pystray.Menu(
        pystray.MenuItem("Open Wirefly", _in_thread(on_open), default=True),  # default: a click on the icon
        pystray.MenuItem("Quit Wirefly", _in_thread(on_quit)),
    )
    handle = pystray.Icon("Wirefly", image, title, menu=menu)
    handle.run_detached()
    return Tray(handle)


def _cocoa_tray(icon: str | None, title: str, on_open: Callable[[], None], on_quit: Callable[[], None]) -> Tray | None:
    import AppKit
    from Foundation import NSObject

    AppKit.NSApplication.sharedApplication()

    class _Target(NSObject):  # type: ignore[misc]
        def openApp_(self, _sender: Any) -> None:
            _in_thread(on_open)()

        def quitApp_(self, _sender: Any) -> None:
            _in_thread(on_quit)()

    target = _Target.alloc().init()
    item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
    button = item.button()
    image = AppKit.NSImage.alloc().initWithContentsOfFile_(icon) if icon else None
    if image is not None:
        image.setSize_((18, 18))
        button.setImage_(image)
    else:
        button.setTitle_("Wirefly")
    button.setToolTip_(title)
    menu = AppKit.NSMenu.alloc().init()
    for label, selector in (("Open Wirefly", "openApp:"), (None, None), ("Quit Wirefly", "quitApp:")):
        if label is None:
            menu.addItem_(AppKit.NSMenuItem.separatorItem())
            continue
        entry = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(label, selector, "")
        entry.setTarget_(target)
        menu.addItem_(entry)
    item.setMenu_(menu)
    return Tray((item, menu, target))
