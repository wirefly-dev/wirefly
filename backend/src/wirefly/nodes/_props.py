"""Dot-path access to message properties: "msg.payload", "msg.a.b" or "a.b"."""

from typing import Any


def _keys(path: str) -> list[str]:
    """Split "msg.a.b" (the "msg." prefix is optional) into ["a", "b"]."""
    if path.startswith("msg."):
        path = path[len("msg.") :]
    if not path:
        return []
    keys = path.split(".")
    if any(not k for k in keys):
        raise ValueError(f"invalid property path (empty segment): {path!r}")
    return keys


def _split(path: str) -> tuple[list[str], str]:
    """Return (parent keys, last key) of a non-empty path."""
    keys = _keys(path)
    if not keys:
        raise ValueError(f"invalid property path: {path!r}")
    return keys[:-1], keys[-1]


def get_prop(msg: dict[str, Any], path: str) -> Any:
    """Return the value at `path`, or None when a key is missing."""
    current: Any = msg
    for key in _keys(path):
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def has_prop(msg: dict[str, Any], path: str) -> bool:
    """True if every key of `path` exists (even when the value is None)."""
    current: Any = msg
    for key in _keys(path):
        if not isinstance(current, dict) or key not in current:
            return False
        current = current[key]
    return True


def set_prop(msg: dict[str, Any], path: str, value: Any) -> None:
    """Set the value at `path`, creating intermediate dicts as needed."""
    parents, last = _split(path)
    current = msg
    for key in parents:
        if not isinstance(current.get(key), dict):
            current[key] = {}
        current = current[key]
    current[last] = value


def del_prop(msg: dict[str, Any], path: str) -> None:
    """Remove the value at `path` if it exists."""
    parents, last = _split(path)
    current: Any = msg
    for key in parents:
        if not isinstance(current, dict) or key not in current:
            return
        current = current[key]
    if isinstance(current, dict):
        current.pop(last, None)
