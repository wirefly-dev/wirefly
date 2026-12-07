"""Packs' dependencies at start-up.

- An update that changed the dependencies of a pack whose packages were in use left them in
  `<tag>.new`: they replace the old ones before anything is loaded (`swap_pending`).
- A pack whose requirements are not installed for this machine (a project copied to a Raspberry Pi, a
  new Python) is not loaded by the Studio; `ensure_deps` installs them, then loads it. The server runs it
  in the background after the first deploy, then redeploys so the nodes waiting for it start.
"""

from __future__ import annotations

import logging
import shutil

from ..studio.service import Studio
from . import deps
from .git import _other_deps

log = logging.getLogger("wirefly.palette")


def swap_pending(studio: Studio) -> None:
    """`<tag>.new` folders (installed by an update, waiting for a restart) replace `<tag>`."""
    root = deps.deps_root(studio.packs_dir)
    if not root.is_dir():
        return
    for pending in root.glob(f"*/{deps.platform_tag()}.new"):
        current = pending.with_name(deps.platform_tag())
        try:
            shutil.rmtree(current, ignore_errors=True)
            pending.rename(current)
        except OSError as exc:  # never stop Wirefly from starting: kept for the next start
            log.warning("pack dependencies %s not swapped in: %s", pending, exc)


async def ensure_deps(studio: Studio, pack: str) -> bool:
    """Install the pack's requirements for this machine, then load the pack. True when it is loaded."""
    try:
        reqs = studio.pack_requirements(pack)
    except (ValueError, OSError) as exc:
        studio._waiting(pack, "failed", str(exc))
        studio._changed()
        return False
    target = deps.deps_path(studio.packs_dir, pack)
    studio._waiting(pack, "installing", None)
    studio._changed()
    try:
        shutil.rmtree(target, ignore_errors=True)  # never mix with what a previous attempt left
        await deps.install(reqs, target, _other_deps(studio, pack))
    except Exception as exc:  # noqa: BLE001 - a missing package, no network, a full disk…: Retry later
        log.warning("pack %s: dependencies not installed: %s", pack, exc)
        shutil.rmtree(target, ignore_errors=True)
        studio._waiting(pack, "failed", str(exc))
        studio._changed()
        return False
    if not studio.pack_path(pack).is_dir():  # removed meanwhile
        shutil.rmtree(target.parent, ignore_errors=True)
        studio.deps_state.pop(pack, None)
        return False
    if not studio.deps_ready(pack):
        studio._changed()
        return False
    studio.load_pack(pack)
    return True


def waiting_packs(studio: Studio) -> list[str]:
    return [pack for pack, state in studio.deps_state.items() if state.get("state") == "installing"]
