"""Wirefly was called BlueNode until 0.6: what an install of BlueNode left behind keeps working.

- `BLUENODE_*` environment variables stand for `WIREFLY_*` ones that are not set;
- a project's `bluenode.yaml` becomes its `wirefly.yaml`;
- the desktop app's data folder moves to its new name (see `desktop.migrate_data_dir`);
- `bluenode/<name>` widgets are Wirefly's own `wirefly/<name>` (see `widgets.py`).
"""

from __future__ import annotations

import logging
import os
from collections.abc import MutableMapping
from pathlib import Path

log = logging.getLogger("wirefly.legacy")

OLD_NAME = "bluenode"
ENV_PREFIX, OLD_ENV_PREFIX = "WIREFLY_", "BLUENODE_"
PROJECT_FILE, OLD_PROJECT_FILE = "wirefly.yaml", "bluenode.yaml"


def adopt_env(environ: MutableMapping[str, str] = os.environ) -> list[str]:
    """Copy each `BLUENODE_X` into `WIREFLY_X` when that one is unset; returns the names adopted."""
    adopted = []
    for key, value in list(environ.items()):
        if key.startswith(OLD_ENV_PREFIX):
            new = ENV_PREFIX + key[len(OLD_ENV_PREFIX) :]
            if new not in environ:
                environ[new] = value
                adopted.append(key)
    return adopted


def warn_env(adopted: list[str]) -> None:
    """Once logging is set up: name the `BLUENODE_*` variables `adopt_env` took."""
    if adopted:
        log.warning("%s: rename to WIREFLY_* (BlueNode is now Wirefly)", ", ".join(sorted(adopted)))


def adopt_project_file(root: Path) -> None:
    """Rename `bluenode.yaml` to `wirefly.yaml` in a project written by BlueNode."""
    old, new = root / OLD_PROJECT_FILE, root / PROJECT_FILE
    if old.is_file() and not new.exists():
        try:
            old.rename(new)
        except OSError as e:
            log.warning("could not rename %s to %s: %s", old, new.name, e)
        else:
            log.info("renamed %s to %s", old, new.name)


def adopt_folder(old: Path, new: Path) -> Path:
    """Move `old` to `new` when only `old` exists; returns the folder to use (`old` if the move failed)."""
    if new.exists() or not old.is_dir():
        return new
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
    except OSError as e:
        log.warning("could not move %s to %s, using it where it is: %s", old, new, e)
        return old
    log.info("moved %s to %s", old, new)
    return new
