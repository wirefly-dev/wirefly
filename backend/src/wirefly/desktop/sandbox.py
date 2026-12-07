"""Qt WebEngine's sandbox on Linux: off only where the system forbids what it needs.

Chromium's sandbox, inside Qt WebEngine run from pip wheels or an AppImage, needs unprivileged user
namespaces. Ubuntu 23.10 and later (24.04 LTS included) restrict them with AppArmor, and some kernels turn
them off: the window then stays blank or the web engine crashes. There, and only there, the sandbox is
turned off. The window shows Wirefly's own UI from 127.0.0.1 and the user's widgets, which are trusted
like nodes (which run with the user's rights anyway). A `QTWEBENGINE_DISABLE_SANDBOX` the user set wins.
"""

from __future__ import annotations

import os
from collections.abc import Callable, MutableMapping
from pathlib import Path

VARIABLE = "QTWEBENGINE_DISABLE_SANDBOX"


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _can_unshare() -> bool:
    """Whether a new user namespace can be made, tried in a child process (the app itself is untouched)."""
    unshare = getattr(os, "unshare", None)
    flag = getattr(os, "CLONE_NEWUSER", None)
    if unshare is None or flag is None or not hasattr(os, "fork"):
        return True  # cannot tell: leave the sandbox as Qt decides
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        try:
            unshare(flag)
        except OSError:
            os._exit(1)
        os._exit(0)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status) == 0


def userns_blocked(proc: Path = Path("/proc"), trial: Callable[[], bool] = _can_unshare) -> bool:
    """True when unprivileged user namespaces are not available to this process."""
    apparmor = _read(proc / "sys/kernel/apparmor_restrict_unprivileged_userns")
    clone = _read(proc / "sys/kernel/unprivileged_userns_clone")
    if apparmor == "1" or clone == "0":
        return True
    if apparmor is not None or clone is not None:
        return False
    return not trial()


def apply_sandbox_policy(
    environ: MutableMapping[str, str] = os.environ,
    proc: Path = Path("/proc"),
    trial: Callable[[], bool] = _can_unshare,
) -> bool:
    """Turn the sandbox off when the system blocks it; True when this call turned it off."""
    if VARIABLE in environ:
        return False
    if not userns_blocked(proc, trial):
        return False
    environ[VARIABLE] = "1"
    return True
