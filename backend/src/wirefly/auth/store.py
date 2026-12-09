"""auth.yaml: the accounts, sessions and access tokens of a project (mode 600, kept out of git).

    users:
      x99:
        role: admin
        password: scrypt$…
        must_change: false          # a first password given by someone else
        created: 1796851874.3
        handle: <base64url>         # the passkeys' user id
        totp: {secret: …, last_step: 59895062}
        recovery: [<sha256>, …]
        passkeys: [{id, public_key, sign_count, name, rp_id, created, last_used}]
    sessions:
      <sha256 of the cookie>: {id, user, created, last_seen, remember, agent, address}
    tokens:
      <sha256 of the token>: {id, user, name, created, expires, last_used}

The file is read again when it changed on disk (`wirefly user …` edits it while Wirefly runs).
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import Any

import yaml

from ..project import ignore_in_git

FILE = "auth.yaml"


def empty() -> dict[str, Any]:
    return {"users": {}, "sessions": {}, "tokens": {}}


class AuthStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._mtime: float | None = None
        self._data = empty()

    @property
    def data(self) -> dict[str, Any]:
        """The current content (read again first when the file changed)."""
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if mtime != self._mtime:
            self._mtime = mtime
            self._data = self._read() if mtime is not None else empty()
        return self._data

    def _read(self) -> dict[str, Any]:
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        data = empty()
        if isinstance(raw, dict):
            for key in data:
                value = raw.get(key)
                if isinstance(value, dict):
                    data[key] = {str(k): v for k, v in value.items() if isinstance(v, dict)}
        return data

    def save(self) -> None:
        data = self.data
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(data, sort_keys=True, allow_unicode=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # never readable by others, not even briefly
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self._mtime = self.path.stat().st_mtime
        if self.path.name == FILE:
            with contextlib.suppress(OSError):
                ignore_in_git(self.path.parent, FILE)

    # ---- shortcuts

    @property
    def users(self) -> dict[str, dict[str, Any]]:
        return self.data["users"]

    @property
    def sessions(self) -> dict[str, dict[str, Any]]:
        return self.data["sessions"]

    @property
    def tokens(self) -> dict[str, dict[str, Any]]:
        return self.data["tokens"]

    def forget_user(self, name: str) -> None:
        """Remove an account with its sessions and tokens (not saved)."""
        self.users.pop(name, None)
        for table in (self.sessions, self.tokens):
            for key in [k for k, v in table.items() if v.get("user") == name]:
                del table[key]
