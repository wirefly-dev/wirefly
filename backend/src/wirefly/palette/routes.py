"""The palette's HTTP routes: the only place they are declared (server.py calls `register`).

Errors: 400 bad input, 404 unknown pack, 409 clash or stale / reused token, 422 validation, 503 `git` missing.
"""

from __future__ import annotations

import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..registry import Registry
from ..studio.service import Studio
from .duplicate import copy_widget, duplicate_source
from .files import install_file, preview_file
from .deps import DepsUnavailable
from .catalog import Catalog
from .git import GitError, GitMissing, discard, install_git, list_packs, preview_git, preview_update, install_update, remove_pack
from .startup import ensure_deps
from .tests import TestsError, Workspace, list_tests, note_imported, plan_import
from .tokens import PreviewStore
from .updates import UpdateChecker


class FilePreviewIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    code: str


class GitPreviewIn(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    ref: str | None = Field(default=None, max_length=200)


class DuplicateIn(BaseModel):
    type: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)


class TokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)


async def _git_missing(_request: Request, exc: GitMissing) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=503)


async def _deps_unavailable(_request: Request, exc: DepsUnavailable) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=503)


async def _git_error(_request: Request, exc: GitError) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=400)


async def _nothing() -> None:
    return None


def register(
    app: FastAPI,
    studio: Studio,
    registry: Registry,
    redeploy: Callable[[], Awaitable[None]] = _nothing,
    workspace: Workspace | None = None,
    updates: UpdateChecker | None = None,
    catalog: Catalog | None = None,
) -> None:
    """Declare the routes; `redeploy` starts the deployed nodes whose type just appeared, `workspace` is the
    running project the test flows of a pack are imported into (without it, they are not offered), `updates`
    checks the packs' repositories for newer commits."""
    previews = PreviewStore(on_expire=discard)
    preview_dir = Path(tempfile.gettempdir()) / "wirefly-palette"  # clones of git previews, until installed or expired
    app.add_exception_handler(GitMissing, _git_missing)
    app.add_exception_handler(GitError, _git_error)
    app.add_exception_handler(DepsUnavailable, _deps_unavailable)

    def not_installing(pack: str) -> None:
        """An update or a removal waits for the install of the pack's dependencies (it writes their folder)."""
        if studio.deps_state.get(pack, {}).get("state") == "installing":
            raise HTTPException(409, f"the dependencies of {pack!r} are being installed: try again when it is done")

    def take(token: str, kind: str) -> dict[str, Any]:
        try:
            return previews.take(token, kind)
        except KeyError as exc:
            raise HTTPException(409, "this preview expired or was already installed: preview it again") from exc

    # ---- duplicate a node into a project node

    @app.post("/api/palette/duplicate")
    async def duplicate(body: DuplicateIn) -> dict[str, Any]:
        try:
            name, new_type, code = duplicate_source(registry, studio, body.type, body.label)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        report = await studio.save(name, code)
        if not report.get("ok"):
            studio.delete(name)  # nothing half-made is left in the project
            raise HTTPException(422, {"message": "the copy does not load", "problems": report.get("problems", [])})
        return {"name": name, "type": new_type, "label": body.label.strip(), "widget": copy_widget(registry, studio, body.type)}

    # ---- install from a .py file

    @app.post("/api/palette/install/file/preview")
    async def install_file_preview(body: FilePreviewIn) -> dict[str, Any]:
        try:
            preview = await preview_file(studio, body.filename, body.code)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {**preview, "token": previews.put("file", preview)}

    @app.post("/api/palette/install/file")
    async def install_file_route(body: TokenIn) -> dict[str, Any]:
        return await install_file(studio, take(body.token, "file"))

    # ---- install a pack from git

    @app.post("/api/palette/install/git/preview")
    async def install_git_preview(body: GitPreviewIn) -> dict[str, Any]:
        try:
            preview = await preview_git(studio, preview_dir, body.url, body.ref)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        hidden = {k: preview.pop(k) for k in ("dir", "paths")}  # kept with the token, not shown
        return {**preview, "token": previews.put("git", {**preview, **hidden})}

    @app.post("/api/palette/install/git")
    async def install_git_route(body: TokenIn) -> dict[str, Any]:
        return await install_git(studio, take(body.token, "git"))

    # ---- packs: list, update, remove

    @app.get("/api/palette/packs")
    async def packs() -> list[dict[str, Any]]:
        return list_packs(studio)

    # ---- the catalogue of wirefly.dev (installing one is the git install above)

    app.state.pack_catalog = catalog = catalog or Catalog()

    @app.get("/api/palette/catalog")
    async def pack_catalog(refresh: bool = False) -> dict[str, Any]:
        installed = {p["pack"]: p["url"] for p in list_packs(studio)}
        return await catalog.listing(installed, refresh)

    # ---- updates: the newest commit of each pack's repository (nothing is downloaded)

    def checker() -> UpdateChecker:
        if updates is None:
            raise HTTPException(404, "pack updates are not checked here")
        return updates

    @app.get("/api/palette/updates")
    async def pack_updates() -> dict[str, Any]:
        return checker().snapshot()

    @app.post("/api/palette/updates/check")
    async def check_updates() -> dict[str, Any]:
        return await checker().check()

    # ---- a pack's test flows: listed, imported one tab at a time

    def pack_dir(pack: str) -> None:
        try:
            if not studio.pack_path(pack).is_dir():
                raise HTTPException(404, f"no pack {pack!r}")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/palette/packs/{pack}/tests")
    async def pack_tests(pack: str) -> dict[str, Any]:
        pack_dir(pack)
        if workspace is None:
            raise HTTPException(404, "test flows cannot be imported here")
        try:
            return {"tabs": list_tests(studio, pack, registry, workspace.flows())}
        except TestsError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/palette/packs/{pack}/tests/{tab}")
    async def import_pack_test(pack: str, tab: str) -> dict[str, Any]:
        """Import a test tab (and the tabs it uses) into the project, deployed at once."""
        pack_dir(pack)
        if workspace is None:
            raise HTTPException(404, "test flows cannot be imported here")

        def change(flows: Any, dashboard: dict[str, Any]) -> Any:
            return plan_import(studio, pack, registry, tab, flows, dashboard)

        try:
            deployed, tabs = await workspace.apply(change)
        except TestsError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        note_imported(studio, pack, tabs)
        return {"tabs": tabs, **deployed}

    @app.post("/api/palette/packs/{pack}/update/preview")
    async def update_preview(pack: str) -> dict[str, Any]:
        not_installing(pack)
        try:
            preview = await preview_update(studio, preview_dir, pack)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        hidden = {k: preview.pop(k) for k in ("dir", "paths")}  # kept with the token, not shown
        return {**preview, "token": previews.put("update", {**preview, **hidden})}

    @app.post("/api/palette/packs/{pack}/update")
    async def update_install(pack: str, body: TokenIn) -> dict[str, Any]:
        data = take(body.token, "update")
        if data["name"] != pack:
            discard(data)
            raise HTTPException(409, f"this preview is for the pack {data['name']!r}, not {pack!r}")
        if studio.deps_state.get(pack, {}).get("state") == "installing":
            discard(data)
            not_installing(pack)
        return await install_update(studio, data)

    @app.post("/api/palette/packs/{pack}/deps/retry")
    async def deps_retry(pack: str) -> dict[str, Any]:
        try:
            if not studio.pack_path(pack).is_dir():
                raise HTTPException(404, f"no pack {pack!r}")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if studio.deps_state.get(pack, {}).get("state") != "failed":
            raise HTTPException(409, f"the dependencies of {pack!r} did not fail: nothing to retry")
        if await ensure_deps(studio, pack):
            await redeploy()
        return next(p for p in list_packs(studio) if p["pack"] == pack)

    @app.delete("/api/palette/packs/{pack}")
    async def pack_remove(pack: str) -> dict[str, Any]:
        not_installing(pack)
        try:
            restart = remove_pack(studio, pack)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "restart": restart}
