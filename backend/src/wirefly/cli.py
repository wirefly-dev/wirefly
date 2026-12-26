"""Command line: `wirefly run [PROJECT_DIR]`, `wirefly test [PROJECT_DIR]`, `wirefly user …` (the accounts of a project),
`wirefly pack check`."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import os
import sys
import zipfile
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
    pack = sub.add_parser("pack", help="work on a pack")
    pack_actions = pack.add_subparsers(dest="action", required=True)
    check = pack_actions.add_parser(
        "check",
        help="run the checks Manage palette runs before installing a pack",
        description="Run, on a pack being written, every check Manage palette makes before installing it "
        "(the same code, this Wirefly's version and platform). Exit code: 0 installable, 1 refused, 2 not checked.",
    )
    check.add_argument("folder", nargs="?", default=".", type=Path, help="the pack's folder (default: .)")
    check.add_argument("--head", action="store_true", help="check the last commit only, as an install from git sees it")
    check.add_argument("--json", action="store_true", help="print the preview as JSON")
    save = sub.add_parser("backup", help="write the whole project to one zip")
    save.add_argument("project", nargs="?", default=".", type=Path, help="project folder (default: .)")
    save.add_argument("-o", "--output", type=Path, default=None, help="the zip to write (default: wirefly-<date>.zip here)")
    restore = sub.add_parser("restore", help="restore a backup: checked now, put in place when Wirefly next starts")
    restore.add_argument("file", type=Path, help="the zip")
    restore.add_argument("project", nargs="?", default=".", type=Path, help="project folder (default: .)")
    for p in (save, restore):
        p.add_argument(
            "--without-secrets", action="store_true", help="leave out accounts, secrets, deploy history and other private files"
        )
    test = sub.add_parser(
        "test",
        help="run a project's tests (Assert nodes, started by Injects marked Test input)",
        description="Start the project without its web server, run its tests as the editor's Tests tab does, "
        "and stop. Exit code: 0 every Assert passed, 1 one failed or gave no verdict, 2 no Assert to run.",
    )
    test.add_argument("project", nargs="?", default=".", type=Path, help="project folder (default: .)")
    test.add_argument("--tab", default=None, help="the id of one flow tab (default: every tab)")
    test.add_argument("--max-wait", type=float, default=60, help="seconds a run may last at most (default: 60)")
    test.add_argument("--json", action="store_true", help="print the report as JSON")
    test.add_argument("--log-level", default="warning")
    args = parser.parse_args()
    if args.cmd == "test":
        sys.exit(test_command(args))
    if args.cmd == "user":
        sys.exit(user_command(args))
    if args.cmd in ("backup", "restore"):
        sys.exit(backup_command(args))
    if args.cmd == "pack":
        sys.exit(pack_check_command(args))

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



# ---------------------------------------------------------------- wirefly pack check


def _passphrase(confirm: bool) -> str:
    """WIREFLY_BACKUP_PASSPHRASE, else typed at a terminal, else one line of standard input."""
    from .backup import PASSPHRASE_ENV

    if found := os.environ.get(PASSPHRASE_ENV):
        return found
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    typed = getpass.getpass("Passphrase: ")
    if confirm and getpass.getpass("Again: ") != typed:
        raise SystemExit("the two passphrases differ")
    return typed


def backup_command(args: argparse.Namespace) -> int:
    from . import backup

    root = args.project.resolve()
    try:
        if args.cmd == "backup":
            if not (root / "wirefly.yaml").is_file() and not (root / "flows").is_dir():
                raise backup.BackupError(f"{root} is not a Wirefly project (no wirefly.yaml, no flows/)")
            passphrase = "" if args.without_secrets else _passphrase(confirm=True)
            if not passphrase and not args.without_secrets:
                raise backup.BackupError("no passphrase given: give one, or use --without-secrets")
            target = args.output or Path(backup.file_name())
            about = backup.create(root, target, passphrase)
            print(f"{target}: {about['files']} files, " + ("secrets included, encrypted" if passphrase else "WITHOUT secrets and accounts"))  # noqa: T201
        else:
            with zipfile.ZipFile(args.file) as z:
                sealed = backup.SEALED in z.namelist() and not args.without_secrets
            plan = backup.stage(root, args.file, _passphrase(confirm=False) if sealed else "", args.without_secrets)
            print(  # noqa: T201
                f"Backup of {plan['created']} checked{'' if plan['private'] else ', WITHOUT secrets and accounts'}. "
                f"Start Wirefly (or restart it) to put it in place in {root}."
            )
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f"wirefly {args.cmd}: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    return 0


def test_command(args: argparse.Namespace) -> int:
    import json

    from .flowtests import run_project

    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)-7s %(name)s: %(message)s")
    root = args.project.resolve()
    if not (root / "wirefly.yaml").is_file() and not (root / "flows").is_dir():
        print(f"{root} is not a Wirefly project (no wirefly.yaml, no flows/)", file=sys.stderr)
        return 2
    try:
        report = asyncio.run(run_project(root, args.tab, args.max_wait))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    else:
        marks = {"pass": "✓", "fail": "✗", "running": "…", "waiting": "·"}
        tab = None
        for row in report["results"]:
            if row["tab_label"] != tab:
                tab = row["tab_label"]
                print(f"\n{tab}")
            why = f" — {row['text']}" if row["text"] else (" — no verdict" if row["state"] in ("running", "waiting") else "")
            print(f"  {marks[row['state']]} {row['name']}{why}")
        for nid, err in report.get("deploy_errors", {}).items():
            print(f"\n! node {nid} did not start: {err}")
        s = report["summary"]
        total = len(report["results"])
        print(f"\n{s['pass']} passed, {s['fail']} failed, {s['running'] + s['waiting']} without a verdict ({total} asserts, {report['last_run']['seconds']:g} s)")
    if not report["results"]:
        if not args.json:
            print("no Assert node to run", file=sys.stderr)
        return 2
    return 0 if report["summary"]["pass"] == len(report["results"]) else 1


def pack_check_command(args: argparse.Namespace) -> int:
    import json

    from . import __version__
    from .palette.local import CheckError, check_folder, report

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        preview = asyncio.run(check_folder(args.folder, head=args.head))
    except CheckError as exc:
        print(f"wirefly pack check: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    if args.json:
        preview.pop("paths", None)
        for f in preview.get("files", []):
            f.pop("code", None)
        print(json.dumps(preview, indent=2, ensure_ascii=False, default=str))  # noqa: T201
    else:
        print(report(preview, __version__))  # noqa: T201
    return 0 if preview["ok"] else 1


if __name__ == "__main__":
    main()
