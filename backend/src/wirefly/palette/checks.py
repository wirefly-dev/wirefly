"""The checks of an install or update preview, shown one by one, passed or failed.

Each check has an `id`, a `label`, a `state` (`ok`, `warning`: installable but read this, `error`: not
installable, `skipped`: an earlier check failed) and a `detail`. They are listed in a fixed order whatever
the order they were made in; checks for parts a pack does not have are left out.
"""

from __future__ import annotations

from typing import Any, Literal

State = Literal["ok", "warning", "error", "skipped"]
ORDER = ["manifest", "name", "wirefly", "platform", "links", "nodes", "package", "requires", "widgets", "system", "examples", "tests"]


class Checks:
    def __init__(self) -> None:
        self._items: dict[str, dict[str, Any]] = {}

    def add(self, id: str, label: str, state: State, detail: str | list[str] = "") -> None:
        assert id in ORDER, id
        text = "\n".join(detail) if isinstance(detail, list) else detail
        self._items[id] = {"id": id, "label": label, "state": state, "detail": text}

    def skip(self, id: str, label: str, why: str = "needs a valid manifest") -> None:
        self.add(id, label, "skipped", why)

    def state(self, id: str) -> State | None:
        item = self._items.get(id)
        return item["state"] if item else None

    @property
    def ok(self) -> bool:
        return not any(c["state"] == "error" for c in self._items.values())

    def items(self) -> list[dict[str, Any]]:
        return [self._items[i] for i in ORDER if i in self._items]

    def summary(self) -> str:
        return summary(self.items())


def summary(items: list[dict[str, Any]]) -> str:
    """One line above the install button: `11 checks passed`, `10 passed, 1 warning`, `Not installable: 1 check failed`."""
    count = {s: sum(1 for c in items if c["state"] == s) for s in ("ok", "warning", "error", "skipped")}
    if count["error"]:
        return f"Not installable: {count['error']} check{'s' if count['error'] != 1 else ''} failed"
    passed = count["ok"] + count["warning"]
    if not count["warning"]:
        return f"{passed} check{'s' if passed != 1 else ''} passed"
    return f"{count['ok']} passed, {count['warning']} warning{'s' if count['warning'] != 1 else ''}"
