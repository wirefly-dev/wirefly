"""Watch: a message when files change in a folder."""

from __future__ import annotations

import asyncio
import fnmatch
import os
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from ..node import Node

EVENT_NAMES = {1: "created", 2: "modified", 3: "deleted"}  # watchfiles.Change values
WAIT_FOR_PATH = 2.0  # seconds between checks while the watched path does not exist
GROUP_SECONDS = 0.3  # the same event on the same file within this time of the last message is one change


def patterns(text: str) -> list[str]:
    return [p.strip() for p in text.split(",") if p.strip()]


class Watch(Node):
    """Sends a message when a file is created, changed or deleted in a folder.

    ### Outputs
    - **Output** — one message per change: `payload` and `filename` are the full path of the file
      (so a File in node wired after it reads that file), `file` is its name, `event` is `created`,
      `modified` or `deleted`, and `topic` its path relative to the watched folder.

    ### Configuration
    - **Path** — the folder (or single file) to watch. A relative path is relative to the project
      folder; `~` is the home folder. Default `.`: the project folder.
    - **Subfolders** — also watch the folders inside, at any depth. Off by default.
    - **Files** — only files whose name matches one of these patterns, separated by commas, e.g.
      `*.pdf, *.jpg`. Empty (default): every file.
    - **Events** — `all` (default), or only `created`, `modified` or `deleted`.

    ### Details
    - Changes made within a short time are grouped, so saving a file sends one `modified`, not several.
    - Hidden files and editor temporary files are sent like any other: use **Files** to filter them.
    - If the path does not exist yet, the node waits for it (status yellow) and starts watching when it appears.
    - Status: green `watching`, yellow `waiting for …`, red on error.
    """

    type = "watch"
    label = "Watch"
    category = "storage"
    icon = "eye"
    inputs = 0
    outputs = 1

    class Config(Node.Config):
        path: str = Field(default=".", title="Path", max_length=4096)
        recursive: bool = Field(default=False, title="Subfolders")
        pattern: str = Field(default="", title="Files", max_length=1000)
        events: Literal["all", "created", "modified", "deleted"] = Field(default="all", title="Events")

        @field_validator("path")
        @classmethod
        def _check_path(cls, value: str) -> str:
            if not value.strip():
                raise ValueError("a path is required")
            if "\0" in value:
                raise ValueError("the path contains a NUL character")
            return value

    _stop_event: asyncio.Event | None = None

    def resolved(self) -> Path:
        return Path(os.path.expanduser(self.config.path.strip())).resolve()

    async def on_start(self) -> None:
        self._stop_event = asyncio.Event()
        self.create_task(self._watch(self.resolved(), self._stop_event))

    def _wanted(self, path: Path, event: str) -> bool:
        if self.config.events != "all" and event != self.config.events:
            return False
        pats = patterns(self.config.pattern)
        return not pats or any(fnmatch.fnmatch(path.name, p) for p in pats)

    async def _watch(self, root: Path, stop: asyncio.Event) -> None:
        from watchfiles import awatch

        while not root.exists():
            self.status("yellow", f"waiting for {self.config.path}"[:80])
            try:
                await asyncio.wait_for(stop.wait(), WAIT_FOR_PATH)
                return
            except TimeoutError:
                pass
        self.status("green", "watching")
        root_is_file = not root.is_dir()
        base = root.parent if root_is_file else root
        try:
            sent: dict[tuple[Path, str], float] = {}  # (path, event) -> when it was last sent
            async for changes in awatch(root, recursive=self.config.recursive, stop_event=stop, debounce=300, step=50):
                now = time.monotonic()
                sent = {k: t for k, t in sent.items() if now - t < GROUP_SECONDS}
                for change, raw in sorted(changes, key=lambda c: (c[1], c[0])):
                    path = Path(raw)
                    event = EVENT_NAMES.get(int(change), "modified")
                    if (path, event) in sent:
                        continue  # one save split over several batches (a slow machine): already sent
                    if root_is_file and path != root:
                        continue  # watching one file: some systems also report its neighbours
                    if not self.config.recursive and not root_is_file and path.parent != root and path != root:
                        continue  # watchfiles may report deeper paths on some systems
                    if not self._wanted(path, event):
                        continue
                    topic = str(path.relative_to(base)) if path.is_relative_to(base) else path.name
                    await self.send(self.new_message(str(path), topic, event=event, filename=str(path), file=path.name))
                    sent[(path, event)] = now
        except (OSError, RuntimeError) as e:
            self.status("red", str(e)[:80])
            raise

    async def on_stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()


NODES: list[type[Node]] = [Watch]
