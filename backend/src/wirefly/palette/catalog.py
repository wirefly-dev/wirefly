"""The pack catalogue: packs listed on wirefly.dev, shown in Manage palette › Install.

wirefly.dev publishes `packs.json`, built from the packs that pass `wirefly pack check`. Wirefly reads it
(over https, at most 1 MB, kept an hour), keeps the entries it understands, and says for each one whether
it is installed and whether it runs on this Wirefly. Installing one is the usual git install: its preview
runs every check again on this server before anything is written. `WIREFLY_CATALOG_URL` reads another
catalogue (a mirror, or a file:// path for a machine without internet access).
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from pydantic import BaseModel, Field, ValidationError, field_validator

from .. import __version__
from ..studio.service import PACK_NAME_RE

log = logging.getLogger("wirefly.palette.catalog")

DEFAULT_URL = "https://wirefly.dev/packs.json"
MAX_BYTES = 1 << 20
TTL = 3600.0
TIMEOUT = 10.0
MAX_PACKS = 500


class CatalogNode(BaseModel):
    type: str = Field(max_length=100)
    label: str = Field(default="", max_length=100)


class CatalogPack(BaseModel):
    name: str
    title: str = Field(default="", max_length=100)
    description: str = Field(default="", max_length=500)
    version: str = Field(default="", max_length=50)
    license: str = Field(default="", max_length=100)
    authors: list[str] = Field(default_factory=list, max_length=20)
    homepage: str | None = Field(default=None, max_length=500)
    url: str = Field(max_length=500)
    ref: str | None = Field(default=None, max_length=200)
    wirefly: str = Field(default="", max_length=100)
    category: str = Field(default="", max_length=50)
    nodes: list[CatalogNode] = Field(default_factory=list, max_length=200)
    platforms: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not PACK_NAME_RE.match(v):
            raise ValueError("not a pack name")
        return v

    @field_validator("url", "homepage")
    @classmethod
    def _https(cls, v: str | None) -> str | None:
        # what reaches git comes from the internet: an https address, nothing git could read as an option
        if v is not None and not re.match(r"^https://[^\s]+$", v):
            raise ValueError("an https:// address")
        return v

    @field_validator("ref")
    @classmethod
    def _ref(cls, v: str | None) -> str | None:
        if v is not None and (not v or v.startswith("-") or any(c.isspace() for c in v)):
            raise ValueError("not a branch or tag")
        return v

    @field_validator("wirefly")
    @classmethod
    def _spec(cls, v: str) -> str:
        try:
            SpecifierSet(v)
        except InvalidSpecifier as exc:
            raise ValueError("not a version specifier") from exc
        return v


def catalog_url() -> str:
    return os.environ.get("WIREFLY_CATALOG_URL", "").strip() or DEFAULT_URL


def runs_here(spec: str, version: str = __version__) -> bool:
    return SpecifierSet(spec).contains(version, prereleases=True) if spec else True


def parse(data: Any) -> list[CatalogPack]:
    """The entries of a catalogue that make sense; the others are left out (and logged)."""
    if not isinstance(data, dict) or not isinstance(data.get("packs"), list):
        raise ValueError("not a pack catalogue (no packs list)")
    out: dict[str, CatalogPack] = {}
    for raw in data["packs"][:MAX_PACKS]:
        try:
            pack = CatalogPack.model_validate(raw)
        except ValidationError as exc:
            log.warning("pack catalogue: entry left out: %s", exc.errors()[0].get("msg"))
            continue
        out.setdefault(pack.name, pack)  # the first one of a name wins
    return list(out.values())


class Catalog:
    """The catalogue read last, kept TTL seconds."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.transport = transport
        self.packs: list[CatalogPack] = []
        self.fetched = 0.0  # time.time() of the last good read
        self.url = ""
        self.error = ""

    async def _read(self, url: str) -> Any:
        if url.startswith("file://"):
            path = Path(url[len("file://") :])
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("the catalogue is larger than 1 MB")
            return json.loads(path.read_text(encoding="utf-8"))
        if not url.startswith("https://"):
            raise ValueError("the catalogue address must be https:// or file://")
        async with (
            httpx.AsyncClient(transport=self.transport, timeout=TIMEOUT, follow_redirects=True) as client,
            client.stream("GET", url, headers={"accept": "application/json"}) as r,
        ):
            r.raise_for_status()
            body = bytearray()
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    raise ValueError("the catalogue is larger than 1 MB")
        return json.loads(bytes(body))

    async def get(self, refresh: bool = False) -> list[CatalogPack]:
        url = catalog_url()
        if not refresh and url == self.url and self.packs and time.time() - self.fetched < TTL:
            return self.packs
        try:
            packs = parse(await self._read(url))
        except (OSError, ValueError, httpx.HTTPError) as exc:  # JSONDecodeError is a ValueError
            self.error = f"cannot read the pack catalogue ({url}): {exc}"
            log.warning("%s", self.error)
            if url != self.url:
                self.packs = []
            return self.packs
        self.packs, self.fetched, self.url, self.error = packs, time.time(), url, ""
        return packs

    async def listing(self, installed: dict[str, str | None], refresh: bool = False) -> dict[str, Any]:
        """The catalogue for Manage palette. `installed`: pack name → the git URL it came from."""
        packs = await self.get(refresh)
        rows = []
        for p in packs:
            row = p.model_dump()
            row["installed"] = p.name in installed
            # a pack of that name from another repository: installing this one would be refused (name taken)
            row["other_source"] = p.name in installed and _same_repo(installed[p.name], p.url) is False
            row["runs_here"] = runs_here(p.wirefly)
            rows.append(row)
        rows.sort(key=lambda r: (r["title"] or r["name"]).lower())
        return {"packs": rows, "url": catalog_url(), "fetched": self.fetched or None, "error": self.error}


def _same_repo(a: str | None, b: str) -> bool | None:
    """Whether two git addresses name the same repository (None: the installed one is unknown)."""
    if not a:
        return None

    def norm(u: str) -> str:
        return re.sub(r"(\.git)?/*$", "", u.strip().lower())

    return norm(a) == norm(b)
