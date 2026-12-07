"""Command line: `wirefly run [PROJECT_DIR]`."""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import uvicorn

DEFAULT_PORT = 1890


def _default_ui_dir() -> Path | None:
    env = os.environ.get("WIREFLY_UI_DIR")
    if env:
        return Path(env)
    # development checkout: <repo>/frontend/dist
    candidate = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    return candidate if candidate.exists() else None


def main() -> None:
    from .legacy import adopt_env, warn_env

    adopted = adopt_env()  # before the defaults below read WIREFLY_PORT
    parser = argparse.ArgumentParser(prog="wirefly", description="Wirefly flow runtime")
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run a project")
    run.add_argument("project", nargs="?", default=".", type=Path, help="project folder (default: .)")
    run.add_argument("--host", default="0.0.0.0")
    run.add_argument("--port", type=int, default=int(os.environ.get("WIREFLY_PORT", DEFAULT_PORT)))
    run.add_argument("--ui", type=Path, default=None, help="folder of the built UI (default: auto)")
    run.add_argument("--log-level", default="info")
    args = parser.parse_args()

    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    warn_env(adopted)

    from .server import create_app

    project = args.project.resolve()
    project.mkdir(parents=True, exist_ok=True)
    ui = args.ui or _default_ui_dir()
    ui_dir = ui.resolve() if ui else None
    # relative paths in nodes (e.g. File out "errors.log") are relative to the project
    os.chdir(project)
    # flows can call their own server: ${WIREFLY_PORT} is the port really served, even with --port
    os.environ["WIREFLY_PORT"] = str(args.port)
    app = create_app(project, ui_dir)
    print(f"Wirefly — project {project} — http://localhost:{args.port}")  # noqa: T201
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
