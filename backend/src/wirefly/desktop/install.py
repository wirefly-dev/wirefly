"""Linux: install the app's .desktop entry and icon for the current user.

It puts Wirefly in the application launcher, and gives it a stable app id
(`dev.wirefly.Wirefly`) for the desktop portals: global shortcuts are then named
`dev.wirefly.Wirefly:<shortcut>` whatever started the app.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path

from .system import APP_ID

log = logging.getLogger("wirefly.desktop")


def xdg_data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def launch_command() -> list[str]:
    """How to start this very app again: the AppImage, the frozen binary, or the `wirefly-desktop` script.

    Inside an AppImage, `sys.executable` lives in a mount that changes at every start: the AppImage's own
    path is in `$APPIMAGE`.
    """
    appimage = os.environ.get("APPIMAGE")
    if appimage and Path(appimage).is_file():
        return [appimage]
    if getattr(sys, "frozen", False):
        return [sys.executable]
    script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
    if script and script.name == "wirefly-desktop" and script.exists():
        return [str(script)]
    return [sys.executable, "-m", "wirefly.desktop"]


_RESERVED = set(' \t\n"\'\\><~|&;$*?#()`')


def exec_line(command: list[str]) -> str:
    """The Exec value of a .desktop file (freedesktop.org spec: not shell quoting).

    Arguments with reserved characters go in double quotes with `"`, `` ` ``, `$` and `\\` escaped;
    then backslashes are doubled again (string-value escaping) and `%` becomes `%%` (field codes).
    """
    parts = []
    for arg in command:
        if arg and not _RESERVED & set(arg):
            parts.append(arg)
        else:
            quoted = "".join("\\" + c if c in '"`$\\' else c for c in arg)
            parts.append(f'"{quoted}"')
    return " ".join(parts).replace("\\", "\\\\").replace("%", "%%")


def desktop_entry(command: list[str], icon: str) -> str:
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Name=Wirefly",
            "GenericName=Flow-based automation",
            "Comment=Visual flows for IoT and automation, in Python",
            f"Exec={exec_line(command)}",
            f"Icon={icon}",
            "Terminal=false",
            "Categories=Development;Utility;",
            "StartupNotify=true",
            f"StartupWMClass={APP_ID}",
            "",
        ]
    )


LEGACY_APP_ID = "dev.bluenode.BlueNode"  # Wirefly was BlueNode until 0.6


def remove_legacy_entry(base: Path) -> None:
    """Remove BlueNode's launcher entry and icon, which would start the old app."""
    for path in (
        base / "applications" / f"{LEGACY_APP_ID}.desktop",
        base / "icons" / "hicolor" / "512x512" / "apps" / f"{LEGACY_APP_ID}.png",
    ):
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            log.info("could not remove %s: %s", path, e)


def install_desktop_entry(icon: Path | None, base: Path | None = None) -> Path | None:
    """Write (or refresh) the entry; returns its path, or None when nothing was needed or possible."""
    if not sys.platform.startswith("linux"):
        return None
    base = base or xdg_data_home()
    entry = base / "applications" / f"{APP_ID}.desktop"
    remove_legacy_entry(base)
    icon_name = "wirefly"
    try:
        if icon and icon.exists():
            target = base / "icons" / "hicolor" / "512x512" / "apps" / f"{APP_ID}.png"
            if not target.exists() or target.read_bytes() != icon.read_bytes():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(icon, target)
            icon_name = APP_ID
        content = desktop_entry(launch_command(), icon_name)
        if entry.exists() and entry.read_text(encoding="utf-8") == content:
            return None
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(content, encoding="utf-8")
    except OSError as e:
        log.info("could not install the desktop entry: %s", e)
        return None
    log.info("installed %s", entry)
    return entry
