"""Backups: a whole project in one zip, and its restoration.

The zip holds `wirefly-backup.json` (what it is), `project/…` (the files, readable by any zip tool) and, with a
passphrase, `private.enc`: the private files, as a zip encrypted with AES-256-GCM under a key drawn from the
passphrase (scrypt). Without a passphrase the private files are left out, never written in clear.

Private: what the project keeps out of git (accounts, secrets, deploy history, SSH key, the nodes' own folders…),
but what nodes remember and show (CLEAR). Left out of every backup: the packs' dependencies, installed again at
the next start, and the backups themselves.

A restoration is checked whole and laid out in `.restore/`, then put in place at the next start, before anything
reads the project. The files it replaces go to `.before-restore-<time>/`.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import io
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

import yaml
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from packaging.version import InvalidVersion, Version

from . import __version__
from .palette.deps import DEPS_DIR
from .project import data_dir, ignore_in_git, write_file

log = logging.getLogger("wirefly.backup")

FORMAT = 1
MANIFEST = "wirefly-backup.json"
SEALED = "private.enc"
SEAL = b"wirefly-backup-1"  # authenticated with the private files
FOLDER = "backups"
STAGED = ".restore"
BEFORE = ".before-restore-"
MIN_PASSPHRASE = 8
MAX_SIZE = 2 * 1024**3  # bytes unpacked: more is refused, on both sides
KEEP = 7  # automatic backups
HOUR = 3  # of the night, local time
PASSPHRASE_ENV = "WIREFLY_BACKUP_PASSPHRASE"

PRIVATE = {"auth.yaml", "secrets.yaml", "push", "history", "recordings", ".ssh", ".env"}  # even when .gitignore does not say so
CLEAR = {"context", "charts", "maps", "heatmaps", "measures"}
SQLITE = b"SQLite format 3\0"
SQLITE_ASIDE = ("-journal", "-wal", "-shm")  # what goes with a database: its copy is whole without them
SKIPPED_DIRS = {"__pycache__", ".venv", "node_modules"}
_CREDENTIALS = re.compile(rb"://[^/\s@]+@")


class BackupError(ValueError):
    """Why a backup or a restoration cannot be done, in words for the user."""


# ------------------------------------------------------------------ what goes in


def _ours(rel: PurePosixPath) -> bool:
    """Wirefly's own working folders: never backed up, never restored."""
    top = rel.parts[0]
    return top in (FOLDER, STAGED, f"{STAGED}.tmp") or top.startswith(BEFORE) or rel.parts[:3] == ("nodes", "packs", DEPS_DIR)


def _ignored(root: Path) -> list[str]:
    path = root / ".gitignore"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
    return [line.strip() for line in lines if line.strip() and not line.startswith(("#", "!"))]


def _private(rel: PurePosixPath, ignored: list[str]) -> bool:
    if rel.parts[0] in PRIVATE:
        return True
    if rel.parts[0] in CLEAR:
        return False
    for line in ignored:
        pattern = line.rstrip("/")
        if "/" in pattern:  # from the project's root
            pattern = pattern.lstrip("/")
            if any(fnmatch.fnmatchcase(str(p), pattern) for p in (rel, *rel.parents)):
                return True
        elif any(fnmatch.fnmatchcase(part, pattern) for part in rel.parts):
            return True
    return False


def _is_sqlite(path: Path) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return f.read(len(SQLITE)) == SQLITE


def _walk(root: Path) -> Iterator[tuple[PurePosixPath, Path]]:
    """The folders and files of the project, links to folders left out."""
    for folder, dirs, files in os.walk(root):
        here = Path(folder)
        kept = []
        for name in sorted(dirs):
            path = here / name
            rel = PurePosixPath(path.relative_to(root).as_posix())
            if name in SKIPPED_DIRS or _ours(rel):
                continue
            if path.is_symlink():
                log.warning("backup: %s is a link to a folder, left out", rel)
                continue
            kept.append(name)
            yield rel, path
        dirs[:] = kept
        for name in sorted(files):
            path = here / name
            if name.endswith(SQLITE_ASIDE) and _is_sqlite(here / name.rsplit("-", 1)[0]):
                continue
            if path.is_file() and not (name.startswith(".") and name.endswith(".tmp")):  # not a file being written
                yield PurePosixPath(path.relative_to(root).as_posix()), path


def _read(path: Path) -> bytes:
    """The file's bytes; for an SQLite database, which may be written right now, a copy of its last complete state."""
    if not _is_sqlite(path):
        return path.read_bytes()
    fd, name = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with contextlib.closing(sqlite3.connect(path, timeout=30)) as db, contextlib.closing(sqlite3.connect(name)) as copy:
            db.backup(copy)
        return Path(name).read_bytes()
    except sqlite3.DatabaseError as exc:  # damaged: kept as it is
        log.warning("backup: %s copied as a plain file (%s)", path.name, exc)
        return path.read_bytes()
    finally:
        os.unlink(name)


def _add(z: zipfile.ZipFile, name: str, data: bytes, mode: int) -> None:
    info = zipfile.ZipInfo(name, time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (mode & 0o777) << 16
    z.writestr(info, data)


def _key(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(passphrase.encode())


def create(root: Path, target: Path, passphrase: str = "") -> dict[str, Any]:
    """Write a backup of the project to `target`; what it says of itself."""
    if passphrase and len(passphrase) < MIN_PASSPHRASE:
        raise BackupError(f"the passphrase needs {MIN_PASSPHRASE} characters at least")
    if target.parent.resolve() == (root / FOLDER).resolve():
        data_dir(root, FOLDER)  # made, and kept out of git
    ignored = _ignored(root)
    size = files = left_out = 0
    inner = io.BytesIO()  # shortcut: the private files are held in memory, stream them if projects keep gigabytes there
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    try:
        with (
            open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as raw,
            zipfile.ZipFile(raw, "w") as z,
            zipfile.ZipFile(inner, "w") as private,
        ):
            for rel, path in _walk(root):
                hidden = _private(rel, ignored)
                if path.is_dir():
                    if passphrase or not hidden:  # git needs its empty folders
                        (private if hidden else z).writestr(f"{'' if hidden else 'project/'}{rel}/", b"")
                    continue
                try:
                    data, mode = _read(path), path.stat().st_mode
                except FileNotFoundError:  # removed meanwhile
                    continue
                # a repository's address may hold a password
                hidden = hidden or (rel.parts[-2:] == (".git", "config") and bool(_CREDENTIALS.search(data)))
                if hidden and not passphrase:
                    left_out += 1
                    continue
                size += len(data)
                if size > MAX_SIZE:
                    raise BackupError(f"the project is larger than {MAX_SIZE // 1024**3} GB")
                files += 1
                _add(private if hidden else z, str(rel) if hidden else f"project/{rel}", data, mode)
            private.close()
            if passphrase:
                salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
                sealed = AESGCM(_key(passphrase, salt)).encrypt(nonce, inner.getvalue(), SEAL)
                z.writestr(SEALED, salt + nonce + sealed)
            about = {
                "format": FORMAT,
                "wirefly": __version__,
                "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                "files": files,
                "private": bool(passphrase),
                "left_out": left_out,
            }
            z.writestr(MANIFEST, json.dumps(about, indent=2))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return about


def file_name() -> str:
    return f"wirefly-{datetime.now():%Y-%m-%d-%H%M%S}.zip"


# ------------------------------------------------------------------ restore


def _entries(z: zipfile.ZipFile, prefix: str = "") -> Iterator[tuple[PurePosixPath, zipfile.ZipInfo]]:
    """The entries under `prefix`, refused when one would be written outside the project."""
    for info in z.infolist():
        if not info.filename.startswith(prefix) or info.filename == prefix:
            continue
        name = info.filename[len(prefix) :]
        parts = name.rstrip("/").split("/")
        if any(p in ("", ".", "..") for p in parts) or (os.name == "nt" and re.search(r"[\\:]", name)):
            raise BackupError(f"not a safe backup: it holds {name!r}")
        rel = PurePosixPath(*parts)
        if _ours(rel):
            raise BackupError(f"not a safe backup: it holds {name!r}")
        yield rel, info


def _unpack(z: zipfile.ZipFile, into: Path, prefix: str = "", private: bool = False) -> None:
    for rel, info in _entries(z, prefix):
        path = into / rel
        if info.is_dir():
            path.mkdir(parents=True, exist_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(z.read(info))  # its checksum is checked
        path.chmod(0o600 if private else 0o755 if info.external_attr >> 16 & 0o100 else 0o644)


def _size(z: zipfile.ZipFile) -> int:
    return sum(i.file_size for i in z.infolist())


def _about(z: zipfile.ZipFile) -> dict[str, Any]:
    try:
        about = json.loads(z.read(MANIFEST))
        found, version = int(about["format"]), Version(about["wirefly"])
    except (KeyError, ValueError, TypeError, InvalidVersion):
        raise BackupError("not a Wirefly backup") from None
    if found > FORMAT or version > Version(__version__):
        raise BackupError(f"made by Wirefly {version}, newer than this one ({__version__}): update Wirefly first")
    return about


def _check_project(folder: Path) -> None:
    if not (folder / "wirefly.yaml").is_file() and not (folder / "flows").is_dir():
        raise BackupError("the backup holds no project")
    for path in [*folder.glob("*.yaml"), *folder.glob("flows/*.yaml"), *folder.glob("subflows/*.yaml")]:
        try:
            yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError):
            raise BackupError(f"{path.relative_to(folder)} cannot be read in this backup") from None


def stage(root: Path, file: Path, passphrase: str = "", without_private: bool = False) -> dict[str, Any]:
    """Check a backup whole and lay it out, for `apply_staged` at the next start. The project is not touched."""
    tmp = root / f"{STAGED}.tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        with zipfile.ZipFile(file) as z:
            about = _about(z)
            if _size(z) > MAX_SIZE:
                raise BackupError(f"the backup unpacks to more than {MAX_SIZE // 1024**3} GB")
            sealed = z.read(SEALED) if SEALED in z.namelist() and not without_private else b""
            if sealed and not passphrase:
                raise BackupError("this backup needs its passphrase")
            if passphrase and not sealed and not without_private:
                raise BackupError("this backup has no passphrase: it was made without the secrets and accounts. Leave it empty")
            root.mkdir(parents=True, exist_ok=True)
            ignore_in_git(root, f"{STAGED}*/")
            tmp.mkdir(mode=0o700)
            project = tmp / "project"
            project.mkdir()
            _unpack(z, project, "project/")
        if sealed:
            try:
                clear = AESGCM(_key(passphrase, sealed[:16])).decrypt(sealed[16:28], sealed[28:], SEAL)
            except (InvalidTag, ValueError):
                raise BackupError("wrong passphrase, or a damaged backup") from None
            with zipfile.ZipFile(io.BytesIO(clear)) as z:
                if _size(z) > MAX_SIZE:
                    raise BackupError(f"the backup unpacks to more than {MAX_SIZE // 1024**3} GB")
                _unpack(z, project, private=True)
            if (project / ".ssh").is_dir():
                (project / ".ssh").chmod(0o700)
        _check_project(project)
        plan: dict[str, Any] = {"before": f"{BEFORE}{datetime.now():%Y-%m-%d-%H%M%S}", "private": bool(sealed), "created": about["created"]}
        plan["names"] = sorted(p.name for p in project.iterdir())
        write_file(tmp / "restore.json", json.dumps(plan))
        cancel(root)
        tmp.rename(root / STAGED)
        return plan
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error):  # damaged, or not a zip we write
        raise BackupError("not a Wirefly backup, or a damaged one") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def staged(root: Path) -> dict[str, Any] | None:
    """The restoration waiting for a restart, if any."""
    try:
        return json.loads((root / STAGED / "restore.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cancel(root: Path) -> None:
    shutil.rmtree(root / STAGED, ignore_errors=True)


def apply_staged(root: Path) -> None:
    """Put a waiting restoration in place. Cut short, it goes on at the next start; when it cannot be done, the
    project is put back as it was."""
    plan = staged(root)
    if plan is None:
        return
    staging, before = root / STAGED, root / plan["before"]
    source, moved = staging / "project", staging / "moved"
    # a backup without the private files: those of this project stay
    stays = [] if plan["private"] else _ignored(root)
    try:
        before.mkdir(mode=0o700, exist_ok=True)
        if not moved.exists():
            for path in sorted(root.iterdir()):
                rel = PurePosixPath(path.name)
                if not _ours(rel) and (plan["private"] or path.name in plan["names"] or not _private(rel, stays)):
                    path.rename(before / path.name)
            moved.touch()
        for path in sorted(source.iterdir()):
            path.rename(root / path.name)
        deps, target = before / "nodes/packs" / DEPS_DIR, root / "nodes/packs" / DEPS_DIR
        if deps.is_dir() and target.parent.is_dir():
            deps.rename(target)  # those still right for the packs are not installed again
    except OSError as exc:
        log.error("the backup could not be restored, the project is as before: %s", exc)
        _put_back(root, before, source, plan["names"] if moved.exists() else [])
        cancel(root)
        return
    # the restored .gitignore may not know them, and they hold secrets
    for name in (f"{BEFORE}*/", f"{FOLDER}/", f"{STAGED}*/"):
        ignore_in_git(root, name)
    cancel(root)
    log.warning("backup of %s restored; the files it replaced are in %s", plan["created"], before.name)


def _put_back(root: Path, before: Path, source: Path, placed: list[str]) -> None:
    for name in placed:  # what was already restored goes back to the staging folder, thrown away after
        if (root / name).exists() and not (source / name).exists():
            (root / name).rename(source / name)
    for path in list(before.iterdir()):
        if not (root / path.name).exists():
            path.rename(root / path.name)
    if not any(before.iterdir()):
        before.rmdir()


# ------------------------------------------------------------------ every night


def automatic(root: Path) -> list[Path]:
    """The automatic backups, newest first."""
    return sorted((root / FOLDER).glob("auto-*.zip"), reverse=True)


def last_night(now: datetime) -> datetime:
    slot = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def create_automatic(root: Path) -> Path:
    target = root / FOLDER / f"auto-{file_name()}"
    create(root, target, os.environ.get(PASSPHRASE_ENV, ""))
    for old in automatic(root)[KEEP:]:
        old.unlink(missing_ok=True)
    return target


class NightlyBackup:
    """Makes the night's backup when the setting is on; late, if Wirefly was not running at that hour."""

    def __init__(self, root: Path, enabled: Callable[[], bool], emit: Callable[[dict[str, Any]], None]) -> None:
        self.root = root
        self.enabled = enabled
        self.emit = emit
        self._tried: datetime | None = None  # the night already tried: a failure waits for the next one

    async def tick(self, now: datetime) -> None:
        night = last_night(now)
        if not self.enabled() or self._tried == night:
            return
        newest = next(iter(automatic(self.root)), None)
        if newest and newest.stat().st_mtime >= night.timestamp():
            return
        self._tried = night
        try:
            made = await asyncio.to_thread(create_automatic, self.root)
            log.info("backup made: %s", made.name)
        except (OSError, ValueError) as exc:
            log.error("the automatic backup failed: %s", exc)
            self.emit({"t": "toast", "text": f"The automatic backup failed: {exc}", "level": "error", "admins": True})

    async def run(self) -> None:
        while True:
            try:
                await self.tick(datetime.now())
            except Exception:
                log.exception("automatic backup")
            await asyncio.sleep(600)


def temporary() -> Path:
    fd, name = tempfile.mkstemp(suffix=".zip", prefix="wirefly-")
    os.close(fd)
    return Path(name)
