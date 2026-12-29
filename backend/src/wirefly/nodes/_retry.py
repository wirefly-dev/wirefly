"""Try again after a failure: the settings and the waits shared by the nodes that offer it."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from ..node import show_if

MAX_RETRIES = 10
MAX_DELAY = 3600.0  # seconds between two tries


def retries_field() -> Any:
    return Field(default=0, ge=0, le=MAX_RETRIES, title="Retries")


def retry_delay_field() -> Any:
    shown = show_if(retries=list(range(1, MAX_RETRIES + 1)))
    return Field(default=5, gt=0, le=MAX_DELAY, title="First delay (s)", json_schema_extra=shown)


def wait_after(tried: int, first: float, at_least: float = 0) -> float:
    """Seconds to wait after the try number `tried` (from 1): `first`, then twice as long each time."""
    return min(MAX_DELAY, max(first * 2 ** (tried - 1), at_least))
