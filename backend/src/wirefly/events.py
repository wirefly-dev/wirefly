"""Event bus: runtime → editor/dashboard clients (over WebSocket).

Events are small JSON dicts with a "t" (type) key. Messages are sanitized
before leaving the runtime: bytes become {"$bytes": <base64 preview>, "size": n},
long strings and deep structures are truncated, unknown objects are repr()'d.
"""

from __future__ import annotations

import asyncio
import base64
import math
import logging
from typing import Any

log = logging.getLogger("wirefly.events")

MAX_STR = 4000
MAX_BYTES_PREVIEW = 512
MAX_DEPTH = 8
MAX_ITEMS = 200
# widget values: the node bounds its own data (table rows, map traces, chart labels…), the dashboard needs it whole
WIDGET_MAX_ITEMS = 20_000
MAX_INT = 2**53  # integers JavaScript represents exactly


def sanitize(value: Any, depth: int = 0, max_items: int = MAX_ITEMS) -> Any:
    """Make any message value JSON-serializable and reasonably small."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        # beyond what JSON consumers hold exactly (and Python refuses to print very large ints)
        return value if -MAX_INT <= value <= MAX_INT else _big_int(value)
    if isinstance(value, float):
        # NaN/Infinity are not JSON: the browser would drop the whole event frame
        return value if math.isfinite(value) else repr(value).replace("inf", "Infinity").replace("nan", "NaN")
    if isinstance(value, str):
        return value if len(value) <= MAX_STR else value[:MAX_STR] + "…"
    if isinstance(value, bytes | bytearray | memoryview):
        raw = bytes(value)
        return {"$bytes": base64.b64encode(raw[:MAX_BYTES_PREVIEW]).decode(), "size": len(raw)}
    if depth >= MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        out = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= max_items:
                out["…"] = f"{len(value) - max_items} more keys"
                break
            out[_key(k)] = sanitize(v, depth + 1, max_items)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        items = list(value)
        out_list = [sanitize(v, depth + 1, max_items) for v in items[:max_items]]
        if len(items) > max_items:
            out_list.append(f"… {len(items) - max_items} more items")
        return out_list
    return _repr(value)


def _big_int(value: int) -> str:
    digits = value.bit_length() * 30103 // 100000 + 1  # ≈ number of decimal digits
    if digits > 400:
        return f"<integer of about {digits} digits>"
    return str(value)


def _repr(value: Any) -> str:
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - a broken __repr__ must not take the event stream down
        text = f"<{type(value).__name__}>"
    return text if len(text) <= MAX_STR else text[:MAX_STR] + "…"


def _key(key: Any) -> str:
    text = key if isinstance(key, str) else _repr(key) if not isinstance(key, int | float | bool) else str(key)
    return text if len(text) <= 200 else text[:200] + "…"


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def emit(self, event: dict[str, Any]) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # slow client: drop the oldest event rather than blocking the runtime
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
