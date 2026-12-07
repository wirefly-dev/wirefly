"""A minimal Wayland client for one thing: idle notifications (ext-idle-notify-v1).

Wayland lets a client ask the compositor "tell me when the user has been idle for N ms"
(KDE, GNOME 47+, Hyprland, sway…). The wire protocol is simple enough to speak directly over
the compositor's socket, without a C library: little-endian 32-bit words, each message being
`object id`, `size << 16 | opcode`, then the arguments (strings are length-prefixed, padded to 4).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import struct
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger("wirefly.desktop")

DISPLAY_ID = 1
# wl_display
SYNC, GET_REGISTRY = 0, 1
EV_ERROR, EV_DELETE_ID = 0, 1
# wl_registry
BIND = 0
EV_GLOBAL, EV_GLOBAL_REMOVE = 0, 1
# wl_callback
EV_DONE = 0
# ext_idle_notifier_v1 / ext_idle_notification_v1
DESTROY, GET_IDLE_NOTIFICATION = 0, 1
EV_IDLED, EV_RESUMED = 0, 1

NOTIFIER = "ext_idle_notifier_v1"
SEAT = "wl_seat"
MAX_TIMEOUT_MS = 2**32 - 1


class WaylandError(RuntimeError):
    pass


def socket_path(env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    display = env.get("WAYLAND_DISPLAY")
    if not display:
        raise WaylandError("not in a Wayland session")
    if display.startswith("/"):
        return display
    runtime = env.get("XDG_RUNTIME_DIR")
    if not runtime:
        raise WaylandError("XDG_RUNTIME_DIR is not set")
    return os.path.join(runtime, display)


def pack_string(text: str) -> bytes:
    data = text.encode() + b"\0"
    return struct.pack("<I", len(data)) + data + b"\0" * (-len(data) % 4)


def message(obj: int, opcode: int, *args: int | str) -> bytes:
    body = b"".join(pack_string(a) if isinstance(a, str) else struct.pack("<I", a) for a in args)
    return struct.pack("<II", obj, (8 + len(body)) << 16 | opcode) + body


def read_string(body: bytes, offset: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<I", body, offset)
    start = offset + 4
    text = body[start : start + length - 1].decode(errors="replace") if length else ""
    return text, start + length + (-length % 4)


@dataclass
class Watch:
    timeout_ms: int
    on_idle: Callable[[], None]
    on_resume: Callable[[], None]


class IdleClient:
    """One connection to the compositor; any number of idle timeouts on it."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self._next_id = 2
        self.globals: dict[str, tuple[int, int]] = {}  # interface -> (name, version)
        self.registry = 0
        self.notifier = 0
        self.seat = 0
        self.watches: dict[int, Watch] = {}
        self._callbacks: dict[int, asyncio.Future[None]] = {}
        self._task: asyncio.Task[None] | None = None
        self.closed: asyncio.Future[str] | None = None  # resolved with the reason when the connection ends

    def _new_id(self) -> int:
        oid = self._next_id
        self._next_id += 1
        return oid

    def _send(self, data: bytes) -> None:
        if self.writer is None:
            raise WaylandError("not connected")
        self.writer.write(data)

    async def connect(self) -> None:
        path = self.path or socket_path()
        try:
            self.reader, self.writer = await asyncio.open_unix_connection(path)
        except OSError as e:
            raise WaylandError(f"cannot reach the compositor: {e}") from e
        self.closed = asyncio.get_running_loop().create_future()
        self._task = asyncio.get_running_loop().create_task(self._read_loop())
        self.registry = self._new_id()
        self._send(message(DISPLAY_ID, GET_REGISTRY, self.registry))
        await self.roundtrip()
        if NOTIFIER not in self.globals or SEAT not in self.globals:
            await self.close()
            raise WaylandError("the compositor does not support idle notifications (ext-idle-notify-v1)")
        self.notifier = self._bind(NOTIFIER, 1)
        self.seat = self._bind(SEAT, 1)
        await self.roundtrip()

    def _bind(self, interface: str, version: int) -> int:
        name, available = self.globals[interface]
        oid = self._new_id()
        self._send(message(self.registry, BIND, name, interface, min(version, available), oid))
        return oid

    async def roundtrip(self, timeout: float = 5) -> None:
        cb = self._new_id()
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._callbacks[cb] = fut
        self._send(message(DISPLAY_ID, SYNC, cb))
        assert self.writer is not None and self.closed is not None
        await self.writer.drain()
        done, _ = await asyncio.wait({fut, self.closed}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if fut not in done:
            raise WaylandError(self.closed.result() if self.closed.done() else "the compositor did not answer")

    def watch(self, seconds: float, on_idle: Callable[[], None], on_resume: Callable[[], None]) -> int:
        """Be told when the user has been idle for `seconds`, and when they come back."""
        oid = self._new_id()
        ms = max(1, min(MAX_TIMEOUT_MS, round(seconds * 1000)))
        self.watches[oid] = Watch(ms, on_idle, on_resume)
        self._send(message(self.notifier, GET_IDLE_NOTIFICATION, oid, ms, self.seat))
        return oid

    def unwatch(self, oid: int) -> None:
        if self.watches.pop(oid, None) is not None and self.writer is not None and not self.writer.is_closing():
            self._send(message(oid, DESTROY))

    async def _read_loop(self) -> None:
        assert self.reader is not None and self.closed is not None
        reason = "the compositor closed the connection"
        try:
            while True:
                header = await self.reader.readexactly(8)
                obj, word = struct.unpack("<II", header)
                size, opcode = word >> 16, word & 0xFFFF
                if size < 8:
                    reason = "corrupt message from the compositor"
                    break
                body = await self.reader.readexactly(size - 8)
                error = self._dispatch(obj, opcode, body)
                if error:
                    reason = error
                    break
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        except struct.error:
            reason = "corrupt message from the compositor"
        if not self.closed.done():
            self.closed.set_result(reason)

    def _dispatch(self, obj: int, opcode: int, body: bytes) -> str | None:
        if obj == DISPLAY_ID:
            if opcode == EV_ERROR:
                _, code = struct.unpack_from("<II", body)
                text, _ = read_string(body, 8)
                return f"Wayland error {code}: {text}"
            return None  # delete_id
        if obj == self.registry and opcode == EV_GLOBAL:
            (name,) = struct.unpack_from("<I", body)
            interface, offset = read_string(body, 4)
            (version,) = struct.unpack_from("<I", body, offset)
            self.globals.setdefault(interface, (name, version))
        elif obj in self._callbacks and opcode == EV_DONE:
            fut = self._callbacks.pop(obj)
            if not fut.done():
                fut.set_result(None)
        elif obj in self.watches:
            w = self.watches[obj]
            try:
                (w.on_idle if opcode == EV_IDLED else w.on_resume)()
            except Exception:
                log.exception("idle listener")
        return None

    async def close(self) -> None:
        for oid in list(self.watches):
            self.unwatch(oid)
        if self.writer is not None:
            with contextlib.suppress(Exception):
                self.writer.close()
            self.writer = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
