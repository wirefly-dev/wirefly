"""Helpers shared by the nodes that make or read message sequences (split, join, csv, html)."""

from __future__ import annotations

import re
from typing import Any

_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\"}


def unescape(text: str) -> str:
    r"""Interpret the escapes `\n`, `\r`, `\t` and `\\` typed in a config field; others stay as typed."""
    return re.sub(r"\\([nrt\\])", lambda m: _ESCAPES[m.group(1)], text)


def new_parts(seq_id: str, index: int, count: int, type: str, **extra: Any) -> dict[str, Any]:
    """`msg.parts` in Node-RED's format: one message (`index`, from 0) of a sequence of `count`."""
    return {"id": seq_id, "index": index, "count": count, "type": type, **extra}
