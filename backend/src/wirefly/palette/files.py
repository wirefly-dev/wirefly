"""Install a node from a .py file: a preview (validated in the Studio's worker, nothing saved), then the install.

The install saves the file exactly as previewed (the token keeps the code), as a Studio node: nodes/<name>.py.
"""

from __future__ import annotations

import keyword
import re
from typing import Any

from fastapi import HTTPException

from ..studio.service import Studio

WARNING = (
    "This code will run on the Wirefly server, with the server's rights. "
    "Read it before you install it."
)
MAX_NAME = 41  # the Studio's file name rule: ^[a-z][a-z0-9_]{0,40}$


def base_name(filename: str) -> str:
    """The Studio name a .py upload gets: its file name in lower case, other characters as `_`."""
    leaf = re.split(r"[\\/]", filename.strip())[-1]
    if not leaf.lower().endswith(".py") or len(leaf) == 3:
        raise ValueError("a Python file (.py) is expected")
    stem = re.sub(r"[^a-z0-9_]+", "_", leaf[:-3].lower()).strip("_")
    stem = re.sub(r"^[^a-z]+", "", stem)  # a name starts with a letter
    if keyword.iskeyword(stem):
        stem = f"{stem}_node"
    return stem[:MAX_NAME].rstrip("_") or "node"


def unique_name(studio: Studio, stem: str) -> str:
    """`stem`, or `stem_2`, `stem_3`… while a file of that name exists in nodes/."""
    name, n = stem, 2
    while studio.path(name).exists():
        suffix = f"_{n}"
        name = stem[: MAX_NAME - len(suffix)] + suffix
        n += 1
    return name


def problems_of(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The problems of a Studio report, in the Preview's shape."""
    return [{"message": p["message"], "line": p.get("line"), "kind": p.get("kind", "error")} for p in report.get("problems", [])]


def first_error(problems: list[dict[str, Any]]) -> str:
    """The first error message among problems (for a refusal's detail)."""
    return next((p["message"] for p in problems if p["kind"] == "error"), "the code does not validate")


async def preview_file(studio: Studio, filename: str, code: str) -> dict[str, Any]:
    """The Preview of a .py file (without its token)."""
    name = unique_name(studio, base_name(filename))
    report = await studio.validate(name, code)
    ok = bool(report.get("ok"))
    nodes = [{"type": n["type"], "label": n["label"], "category": n["category"]} for n in report.get("nodes", [])]
    file = {"file": f"{name}.py", "code": code, "ok": ok, "nodes": nodes, "problems": problems_of(report)}
    return {"kind": "file", "name": name, "files": [file], "ok": ok, "warning": WARNING}


async def install_file(studio: Studio, data: dict[str, Any]) -> dict[str, Any]:
    """Install what a preview showed: `data` is the Preview kept under its token."""
    name = data["name"]
    code = data["files"][0]["code"]
    if not data["ok"]:
        raise HTTPException(422, f"not installed: {first_error(data['files'][0]['problems'])}")
    if studio.path(name).exists():
        raise HTTPException(409, f"nodes/{name}.py already exists: preview the file again")
    report = await studio.validate(name, code)  # again: the project may have changed since the preview
    if not report.get("ok"):
        problems = problems_of(report)
        raise HTTPException(409, f"not installed, the project changed since the preview: {first_error(problems)}")
    await studio.save(name, code)
    return {"name": name, "types": [n["type"] for n in report.get("nodes", [])]}
