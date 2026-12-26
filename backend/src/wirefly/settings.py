"""The project's settings: the `settings:` mapping of wirefly.yaml, edited in the Settings dialog.

They belong to the project (and to its git repository), not to a browser: the server acts on them even
when no editor is open. A value missing or not understood falls back to its default.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

PackUpdates = Literal["off", "1h", "6h", "1d", "7d"]

#: seconds between two checks of the packs' repositories (None: never)
UPDATE_EVERY: dict[str, int | None] = {"off": None, "1h": 3600, "6h": 6 * 3600, "1d": 86400, "7d": 7 * 86400}


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: how often the server asks each pack's repository for a newer commit
    pack_updates: PackUpdates = "1d"
    #: commit the project to its git repository after each deploy (when it is in one)
    git_autocommit: bool = False
    #: back the project up every night, in its backups/ folder
    nightly_backup: bool = False


def read(data: dict[str, Any]) -> Settings:
    """The settings of wirefly.yaml: each key kept when valid, its default otherwise."""
    fields = Settings.model_fields
    kept: dict[str, Any] = {}
    for key, value in data.items():
        if key not in fields:
            continue
        try:
            Settings(**{key: value})
        except ValidationError:
            continue
        kept[key] = value
    return Settings(**kept)


def merge(data: dict[str, Any], change: dict[str, Any]) -> tuple[Settings, dict[str, Any]]:
    """Apply a change (validated: ValidationError) to the stored mapping; keys Wirefly does not know are kept."""
    settings = Settings(**{**read(data).model_dump(), **change})
    return settings, {**data, **settings.model_dump()}
