"""Turning message values into JSON for the outside world (MQTT, HTTP, WebSocket, files).

Messages may hold anything Python allows: bytes nested in lists, tuples, sets,
NaN, objects… `json.dumps` either crashes on them or produces invalid JSON (`NaN`).
Every node that writes JSON goes through `dumps()` so the rules are the same
everywhere:

* bytes → text if valid UTF-8, else base64 text;
* tuples and sets → lists; dict keys → strings;
* NaN / ±Infinity → null (they are not JSON);
* any other object → its str();
* circular or absurdly deep structures → ValueError (a clear, catchable error).
"""

from __future__ import annotations

import base64
import json
import math
from typing import Any

MAX_DEPTH = 100


def jsonable(value: Any, _depth: int = 0) -> Any:
    if _depth > MAX_DEPTH:
        raise ValueError(f"value is nested more than {MAX_DEPTH} levels deep (or circular): cannot write it as JSON")
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, bytes | bytearray | memoryview):
        raw = bytes(value)
        try:
            return raw.decode()
        except UnicodeDecodeError:
            return base64.b64encode(raw).decode()
    if isinstance(value, dict):
        return {str(k): jsonable(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(v, _depth + 1) for v in value]
    return str(value)


def dumps(value: Any) -> str:
    """JSON text that any JSON parser accepts, and that always encodes as UTF-8."""
    data = jsonable(value)
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            # a lone surrogate (JSON accepts "\ud800"): keep it as an escape rather than fail on write
            text = json.dumps(data, ensure_ascii=True, allow_nan=False)
    return text
