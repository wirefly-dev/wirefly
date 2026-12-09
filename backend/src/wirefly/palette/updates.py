"""Pack updates: which installed packs have a newer commit on their repository.

Each pack's repository is asked for the commit its branch (or tag) points at, with `git ls-remote`: nothing
is downloaded, and nothing changes in the pack. The server checks at start and then at the interval of the
`pack_updates` setting; the result goes to every editor on the live connection (`pack-updates`).

A pack installed at a commit (its ref is a commit id) has no update: ls-remote finds no branch of that name.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..studio.service import Studio
from .git import GitError, GitMissing, _records, git

log = logging.getLogger(__name__)

#: seconds a check of one repository may take
LS_REMOTE_TIMEOUT = 30.0
#: repositories asked at the same time
PARALLEL = 4
#: seconds after start before the first check (the flows start first)
FIRST_DELAY = 20.0


def latest_of(listing: str, ref: str | None) -> str | None:
    """The commit `git ls-remote` gives for a branch or a tag (peeled), or for HEAD when no ref is given."""
    found: dict[str, str] = {}
    for line in listing.splitlines():
        sha, _, name = line.partition("\t")
        if name:
            found.setdefault(name.strip(), sha.strip())
    if not ref:
        return found.get("HEAD")
    for name in (f"refs/heads/{ref}", f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", ref):
        if name in found:
            return found[name]
    return None


async def remote_commit(path: Path, ref: str | None) -> str | None:
    """The newest commit of the pack's branch or tag on its repository (None: not found, e.g. a commit id)."""
    args = [ref, f"{ref}^{{}}"] if ref else ["HEAD"]
    out = await git("ls-remote", "--", "origin", *args, cwd=path, timeout=LS_REMOTE_TIMEOUT)
    return latest_of(out, ref)


class UpdateChecker:
    """Checks the packs' repositories now and then; `snapshot()` is what the API and the live connection show."""

    def __init__(self, studio: Studio, emit: Callable[[dict[str, Any]], None], every: Callable[[], int | None]) -> None:
        self.studio = studio
        self.emit = emit
        self.every = every  # seconds between checks, read from the settings each time (None: never)
        self.checked: float | None = None
        self.checking = False
        self.latest: dict[str, dict[str, Any]] = {}  # pack -> {"commit": str | None, "error": str | None}
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def snapshot(self) -> dict[str, Any]:
        """The last check: for each installed pack, its commit, the newest one found and an error, if any."""
        packs: dict[str, Any] = {}
        for name, record in _records(self.studio).items():
            if not self.studio.pack_path(name).is_dir():
                continue
            seen = self.latest.get(name, {})
            installed = str(record.get("commit") or "")
            latest = seen.get("commit")
            packs[name] = {
                "installed": installed,
                "latest": latest,
                "error": seen.get("error"),
                "available": bool(latest and installed and latest != installed),
            }
        return {"checked": self.checked, "checking": self.checking, "every": self.every(), "packs": packs}

    async def _one(self, name: str, record: dict[str, Any], gate: asyncio.Semaphore) -> None:
        path = self.studio.pack_path(name)
        if not path.is_dir():
            return
        async with gate:
            try:
                ref = record.get("ref")
                commit = await remote_commit(path, None if ref is None else str(ref))
                self.latest[name] = {"commit": commit, "error": None}
            except (GitError, GitMissing) as exc:
                self.latest[name] = {"commit": None, "error": str(exc).splitlines()[-1] if str(exc) else "git failed"}

    async def check(self) -> dict[str, Any]:
        """Ask every pack's repository now (one check at a time: a second call waits for the first)."""
        async with self._lock:
            self.checking = True
            self.emit({"t": "pack-updates", "data": self.snapshot()})
            try:
                records = _records(self.studio)
                gate = asyncio.Semaphore(PARALLEL)
                await asyncio.gather(*(self._one(name, rec, gate) for name, rec in records.items()))
                self.latest = {k: v for k, v in self.latest.items() if k in records}
                self.checked = time.time()
            finally:
                self.checking = False
            snap = self.snapshot()
            self.emit({"t": "pack-updates", "data": snap})
            found = [k for k, v in snap["packs"].items() if v["available"]]
            if found:
                log.info("pack updates available: %s", ", ".join(found))
            return snap

    def reschedule(self) -> None:
        """The interval changed: the waiting loop reads it again."""
        self._wake.set()

    def _due_in(self, now: float) -> float | None:
        every = self.every()
        if every is None:
            return None
        if self.checked is None:
            return FIRST_DELAY
        return max(0.0, self.checked + every - now)

    async def run(self) -> None:
        while True:
            self._wake.clear()
            delay = self._due_in(time.time())
            if delay is None:
                await self._wake.wait()
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), delay)
                continue  # woken: the interval changed
            try:
                await self.check()
            except Exception:  # never stop the loop
                log.exception("checking pack updates failed")
                self.checked = time.time()

    def start(self) -> None:
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
