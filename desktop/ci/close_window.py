"""Windows: close a project's Wirefly window as its close button does (WM_CLOSE), for the CI smoke tests.

    python desktop/ci/close_window.py <project folder name> [timeout seconds]

The app titles its window "Wirefly — <project name>". Waits for a visible top-level window with that
title, lists the Wirefly windows found (handle, process, visible, class, title) and posts WM_CLOSE to it.
Exit 1 when none appeared in time. (By title, not by PID: Git Bash's PIDs are not the app's.)
"""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

WM_CLOSE = 0x0010


def wirefly_windows() -> list[tuple[int, int, bool, str, str]]:
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    found: list[tuple[int, int, bool, str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd: int, _: int) -> bool:
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        if title.value.startswith("Wirefly"):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            found.append((hwnd, owner.value, bool(user32.IsWindowVisible(hwnd)), cls.value, title.value))
        return True

    user32.EnumWindows(visit, 0)
    return found


def main(argv: list[str]) -> int:
    project = argv[0]
    deadline = time.monotonic() + (float(argv[1]) if len(argv) > 1 else 60)
    while True:
        wins = wirefly_windows()
        target = next((w for w in wins if w[2] and w[4].endswith(f" {project}")), None)
        if target or time.monotonic() > deadline:
            break
        time.sleep(1)
    for hwnd, pid, visible, cls, title in wins:
        print(f"  window {hwnd} pid={pid} visible={visible} class={cls!r} title={title!r}")
    if not target:
        print(f"no visible window titled 'Wirefly — {project}'")
        return 1
    ctypes.windll.user32.PostMessageW(target[0], WM_CLOSE, 0, 0)  # type: ignore[attr-defined]
    print(f"WM_CLOSE sent to {target[4]!r} (pid {target[1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
