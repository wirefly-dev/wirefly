"""Command line: `wirefly run [PROJECT_DIR]`, `wirefly user …` (the accounts of a project)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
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

    user = sub.add_parser("user", help="the accounts of a project (when locked out, or for scripts)")
    actions = user.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="list the accounts").add_argument("project", nargs="?", default=".", type=Path)
    for action, text in (
        ("add", "add an account (asks its password)"),
        ("password", "give an account a new password; it is signed out everywhere"),
        ("reset-2fa", "remove an account's two-factor codes, recovery codes and passkeys"),
        ("remove", "remove an account"),
        ("role", "change an account's role: admin, dashboard (uses the widgets) or view (read only)"),
    ):
        p = actions.add_parser(action, help=text)
        p.add_argument("name")
        if action == "role":
            p.add_argument("role", choices=["admin", "dashboard", "view"])
        p.add_argument("project", nargs="?", default=".", type=Path)
        if action == "add":
            p.add_argument("--role", default="admin", choices=["admin", "dashboard", "view"], help="default: admin")
    args = parser.parse_args()
    if args.cmd == "user":
        sys.exit(user_command(args))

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
    from .auth import AuthConfig

    auth_on = os.environ.get("WIREFLY_AUTH", "on").strip().lower() not in ("off", "0", "false", "no")
    app = create_app(project, ui_dir, auth=AuthConfig(enabled=auth_on))
    print(f"Wirefly — project {project} — http://localhost:{args.port}", flush=True)  # noqa: T201
    code = app.state.auth.setup_code if app.state.auth.needs_setup() else None
    if code:
        print(f"No account yet: create the first one at http://localhost:{args.port}/#/setup?code={code}", flush=True)  # noqa: T201
    elif not auth_on:
        print("Sign-in is off (WIREFLY_AUTH=off): whoever reaches this port can use Wirefly", flush=True)  # noqa: T201
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


# ---------------------------------------------------------------- wirefly user …


def _ask_password() -> str:
    """The new password: typed twice at a terminal, or one line of standard input (scripts)."""
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Again: ") != first:
        raise SystemExit("the two passwords differ")
    return first


def user_command(args: argparse.Namespace) -> int:
    from .auth import Auth, AuthConfig, AuthError

    project = args.project.resolve()
    path = Path(os.environ["WIREFLY_AUTH_FILE"]) if os.environ.get("WIREFLY_AUTH_FILE") else project / "auth.yaml"
    auth = Auth(path, AuthConfig(enabled=False))
    try:
        if args.action == "list":
            users = auth.users_list()
            if not users:
                print("No account.")  # noqa: T201
            for u in users:
                extra = ", ".join(u["two_factor"]) or "password only"
                print(f"{u['name']}  {u['role']}  ({extra}{', first password' if u['must_change'] else ''})")  # noqa: T201
        elif args.action == "add":
            name = asyncio.run(auth.add_user(args.name, _ask_password(), must_change=False, role=args.role))
            print(f"Account {name} added ({args.role}).")  # noqa: T201
        elif args.action == "role":
            auth.set_role(args.name, args.role)
            print(f"{args.name} is now {args.role}.")  # noqa: T201
        elif args.action == "password":
            asyncio.run(auth.set_password(args.name, _ask_password()))
            print(f"New password for {args.name}; its sessions are closed.")  # noqa: T201
        elif args.action == "reset-2fa":
            auth.reset_two_factor(args.name)
            print(f"{args.name} signs in with the password alone now.")  # noqa: T201
        elif args.action == "remove":
            auth.remove_user(args.name)
            print(f"Account {args.name} removed.")  # noqa: T201
    except AuthError as exc:
        print(f"wirefly user {args.action}: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":
    main()
