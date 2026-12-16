"""Desktop app: the Wirefly server embedded in a native window.

The runtime runs exactly as with `wirefly run`, in a background thread, listening on
localhost only (unless `--lan`). The window shows the same UI the browser would. Closing
the window stops the flows cleanly and quits.

Needs the `desktop` extra (pywebview + a web engine): `uv sync --extra desktop`.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import traceback
from contextlib import suppress
from pathlib import Path
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

import uvicorn

from ..cli import DEFAULT_PORT, _default_ui_dir

log = logging.getLogger("wirefly.desktop")

APP_NAME = "Wirefly"
PORT_TRIES = 10  # 1890..1899, then any free port


def data_dir(name: str = APP_NAME) -> Path:
    """Where the desktop app keeps its default project and browser storage, per OS."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / name
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / name.lower()


def migrate_data_dir() -> None:
    """The app was BlueNode until 0.6: move its data folder (default project, browser storage) once."""
    from ..legacy import adopt_folder

    adopt_folder(data_dir("BlueNode"), data_dir())


APP_MUTEX = "WireflyDesktop"  # the Windows installer (desktop/windows/wirefly.iss) waits while it exists


def hold_app_mutex() -> object | None:
    """Windows: a named mutex held while the app runs, so the installer asks to close it first."""
    if sys.platform != "win32":
        return None
    import ctypes

    return ctypes.windll.kernel32.CreateMutexW(None, False, APP_MUTEX)  # type: ignore[attr-defined]


LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def configure_logging(level: str, stderr: object | None = sys.stderr, folder: Path | None = None) -> Path | None:
    """Log to stderr, and to `<folder>/wirefly.log` when there is no console to read it.

    A windowed build has none: PyInstaller sets `sys.stderr` to None on Windows. The frozen Windows app
    always keeps the file, so its log can be found after a problem. Returns the file, or None.
    """
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    root.setLevel(level.upper())
    formatter = logging.Formatter(LOG_FORMAT)
    if stderr is not None:
        console = logging.StreamHandler(stderr)  # type: ignore[arg-type]
        console.setFormatter(formatter)
        root.addHandler(console)
    if stderr is not None and not (sys.platform == "win32" and getattr(sys, "frozen", False)):
        return None
    folder = folder or data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "wirefly.log"
    file = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    file.setFormatter(formatter)
    root.addHandler(file)
    return path


def bind_socket(host: str, preferred: int, tries: int = PORT_TRIES) -> socket.socket:
    """Bind a listening socket on the first free port from `preferred`, else any free port.

    A stable port matters: the window's local storage (UI preferences) is per origin.
    The socket is handed to uvicorn as is, so no other process can grab the port meanwhile.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    candidates = [*range(preferred, preferred + tries), 0] if preferred else [0]
    for port in candidates:
        sock = socket.socket(family, socket.SOCK_STREAM)
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            continue
        sock.listen(128)
        return sock
    raise OSError(f"no free port on {host}")


class ProjectLock:
    """An exclusive lock on a project folder: two runtimes on one project would fight over its files."""

    def __init__(self, project: Path) -> None:
        self.path = project / ".wirefly.lock"
        self._file: IO[str] | None = None

    def acquire(self) -> bool:
        for _ in range(5):
            f = self.path.open("a+", encoding="utf-8")
            try:
                if sys.platform == "win32":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                f.close()
                return False
            # the holder may have removed the file between our open and our lock: we would then hold
            # a lock on a file nobody else sees — check that we locked the file the path names now
            if sys.platform == "win32" or _same_file(f, self.path):
                self._file = f
                return True
            f.close()
        return False

    def write_port(self, port: int) -> None:
        """Note the running server's port next to the lock, for a second start to find it (`.wirefly.port`,
        removed with the lock). Not in the lock file itself: on Windows its locked byte is unreadable."""
        if self._file is None:
            return
        with suppress(OSError):
            (self.path.parent / ".wirefly.port").write_text(str(port), encoding="utf-8")

    def release(self) -> None:
        if self._file is None:
            return
        with suppress(OSError):
            (self.path.parent / ".wirefly.port").unlink()
        # removed while still locked: nobody can lock this file again after we let it go
        with suppress(OSError):
            self.path.unlink()
        with suppress(OSError):
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        self._file.close()
        self._file = None


def running_port(project: Path) -> int | None:
    """The port of the Wirefly that holds the project's lock, or None."""
    try:
        return int((project / ".wirefly.port").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def show_running_instance(project: Path, timeout: float = 3) -> bool:
    """Ask the Wirefly already running on `project` to show its window; True when it did."""
    import urllib.request

    port = running_port(project)
    if port is None:
        log.info("no port noted for the running Wirefly")
        return False
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/desktop/show", data=b"", method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return r.status == 200
    except OSError as e:
        log.info("the running Wirefly (port %s) did not answer: %s", port, e)
        return False


def add_show_route(app: object, show: Callable[[], None]) -> None:
    """`POST /api/desktop/show`: a second start of the app brings this one's window back."""

    def endpoint() -> dict[str, bool]:
        show()
        return {"ok": True}

    app.add_api_route("/api/desktop/show", endpoint, methods=["POST"])  # type: ignore[attr-defined]
    # before the UI's static files, mounted on "/": they would answer first (405)
    routes = app.router.routes  # type: ignore[attr-defined]
    routes.insert(0, routes.pop())


def quit_on_session_end(quit_app: Callable[[], None]) -> bool:
    """Windows: quit cleanly when the user logs off or shuts down, instead of blocking it from the tray.

    Closing the window only hides it while there is a tray icon, and Windows asks the same window to
    close at shutdown: without this, it reports that Wirefly prevents the shutdown, then kills it.
    """
    if sys.platform != "win32":
        return False
    try:
        with suppress(ImportError):
            import clr  # noqa: F401 - pythonnet, loaded by pywebview's WinForms backend
        from Microsoft.Win32 import SystemEvents  # type: ignore[import-not-found]

        SystemEvents.SessionEnding += lambda _sender, _args: quit_app()
        return True
    except Exception:  # noqa: BLE001 - the app still works, only a shutdown is not clean
        log.exception("session end watch")
        return False


def _already_running(project: Path) -> None:
    """A second start on a project: bring the running one's window back, or say why nothing happens."""
    if show_running_instance(project):
        log.info("Wirefly already runs on %s: its window is shown", project)
        return
    message = f"Wirefly is already running on {project}."
    log.warning(message)
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "Wirefly", 0x40)  # type: ignore[attr-defined]


def _same_file(f: IO[str], path: Path) -> bool:
    try:
        a, b = os.fstat(f.fileno()), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def thread_stacks() -> str:
    """Every thread's current stack: what a stop that hangs is waiting for."""
    names = {t.ident: t.name for t in threading.enumerate()}
    return "\n".join(
        f"--- {names.get(ident, ident)}\n{''.join(traceback.format_stack(frame))}" for ident, frame in sys._current_frames().items()
    )


class EmbeddedServer:
    """The Wirefly server running in a background thread."""

    def __init__(self, app: object, sock: socket.socket) -> None:
        self.sock = sock
        self.server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="warning", lifespan="on", timeout_graceful_shutdown=2
            )
        )
        self.thread = threading.Thread(
            target=self._run, name="wirefly-server", daemon=True
        )
        self.error: BaseException | None = None

    @property
    def port(self) -> int:
        return self.sock.getsockname()[1]

    def _run(self) -> None:
        try:
            self.server.run(sockets=[self.sock])
        except BaseException as e:  # noqa: BLE001 - reported to the main thread
            self.error = e

    def start(self, timeout: float = 30) -> None:
        """Start and wait until the server accepts requests (flows deployed)."""
        self.thread.start()
        ready = threading.Event()

        def watch() -> None:
            while self.thread.is_alive() and not self.server.started:
                ready.wait(0.05)
            ready.set()

        threading.Thread(target=watch, daemon=True).start()
        if not ready.wait(timeout) or not self.server.started:
            self.stop()
            raise RuntimeError(
                f"Wirefly server did not start: {self.error or 'timeout'}"
            )

    def stop(self, timeout: float = 15) -> None:
        """Stop the flows (lifespan shutdown) and the server."""
        self.server.should_exit = True
        self.thread.join(timeout)
        if self.thread.is_alive():
            log.warning("the server is still stopping after %ss; where each thread is:\n%s", timeout, thread_stacks())
        with suppress(OSError):
            self.sock.close()


def on_termination(callback: Callable[[], None]) -> None:
    """Call `callback` (from a helper thread) on Ctrl+C / SIGTERM.

    The GUI event loop runs in native code, so Python-level signal handlers would only run
    once it returns — never. The C-level handler, however, writes to the wakeup fd at once.
    """
    reader, writer = socket.socketpair()
    writer.setblocking(False)
    signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: None)

    def watch() -> None:
        _keep_open = writer  # the wakeup fd must outlive this function
        if reader.recv(1):
            log.info("termination signal, closing")
            callback()

    threading.Thread(target=watch, name="wirefly-signals", daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == [
        "--studio-worker"
    ]:  # frozen app: the Studio sandbox re-launches this binary
        from ..studio.worker import main as worker

        worker()
        return 0
    parser = argparse.ArgumentParser(
        prog="wirefly-desktop", description="Wirefly desktop app"
    )
    parser.add_argument(
        "project",
        nargs="?",
        type=Path,
        default=None,
        help="project folder (default: per-user folder)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="preferred port (default: 1890, then the next free one)",
    )
    parser.add_argument(
        "--lan",
        action="store_true",
        help="also serve the local network (dashboard on a phone…)",
    )
    parser.add_argument(
        "--ui", type=Path, default=None, help="folder of the built UI (default: auto)"
    )
    parser.add_argument("--log-level", default="info")
    parser.add_argument("--debug", action="store_true", help="enable the web inspector")
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="no tray icon: closing the window quits (default: keep running in the tray)",
    )
    from ..legacy import adopt_env, warn_env

    adopted = adopt_env()
    args = parser.parse_args(argv)

    migrate_data_dir()  # before the log file, which lives in the data folder
    log_file = configure_logging(args.log_level)
    if log_file:
        log.info("log file: %s", log_file)
    warn_env(adopted)
    app_mutex = hold_app_mutex()  # noqa: F841 - kept until the process exits
    if sys.platform == "linux":
        from .sandbox import apply_sandbox_policy

        if apply_sandbox_policy():  # before Qt WebEngine is imported
            log.info("Chromium sandbox off: this system blocks unprivileged user namespaces")

    try:
        import webview
    except ImportError:
        print(
            "The desktop app needs the 'desktop' extra: uv sync --extra desktop",
            file=sys.stderr,
        )
        return 2

    from ..registry import default_registry
    from ..server import create_app
    from .install import install_desktop_entry
    from .nodes import NODES as DESKTOP_NODES
    from .system import APP_ID, default_icon
    from .tray import create_tray, qt_application

    project = (args.project or data_dir() / "project").expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)
    ui = args.ui or bundled_ui_dir() or _default_ui_dir()
    ui = ui.expanduser().resolve() if ui else None  # now: the process later moves to the project folder
    if not ui or not (ui / "index.html").exists():
        print(
            "Wirefly UI not found: build it (cd frontend && npm run build) or pass --ui",
            file=sys.stderr,
        )
        return 2

    lock = ProjectLock(project)
    if not lock.acquire():
        _already_running(project)
        return 1

    tray = None
    try:
        os.chdir(
            project
        )  # relative paths in nodes are relative to the project, as with `wirefly run`
        install_desktop_entry(default_icon())
        registry = default_registry()
        registry.register_all(DESKTOP_NODES)
        from . import system as desktop_system
        from .dialogs import PywebviewDialogs

        desktop_system.DIALOGS = PywebviewDialogs()  # the Ask node's windows
        sock = bind_socket("0.0.0.0" if args.lan else "127.0.0.1", args.port)
        from ..auth import AuthConfig

        # this computer (the window) needs no sign-in; other devices (--lan) do
        app = create_app(project, ui.resolve(), registry, auth=AuthConfig(enabled=True, trust_loopback=True))
        show_hook: list[Callable[[], None]] = [lambda: None]  # set once the window exists
        add_show_route(app, lambda: show_hook[0]())
        server = EmbeddedServer(app, sock)
        server.start()
        lock.write_port(server.port)
        url = f"http://127.0.0.1:{server.port}/"
        log.info("project %s — %s", project, url)

        webview.settings["ALLOW_DOWNLOADS"] = True  # Studio "export plugin"
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        title = f"Wirefly — {project.name}"
        window = webview.create_window(
            title,
            url,
            width=1440,
            height=900,
            min_size=(900, 600),
            text_select=True,
        )
        gui = gui_backend()
        quitting = threading.Event()

        def quit_app() -> None:
            quitting.set()
            window.destroy()

        def show_window() -> None:
            window.show()
            window.restore()

        show_hook[0] = show_window
        quit_on_session_end(quit_app)
        tray = None
        if not args.no_tray:
            if gui == "qt":  # kept referenced: a QApplication without a Python reference is destroyed
                qt_app = qt_application(APP_ID, "Wirefly")  # noqa: F841
            tray = create_tray(gui, icon_path(), title, show_window, quit_app)

        def closing() -> bool:
            """With a tray icon, closing the window only hides it: flows keep running."""
            if tray is None or quitting.is_set():
                return True
            threading.Thread(target=window.hide, daemon=True).start()
            log.info("window hidden, Wirefly keeps running in the tray")
            return False

        window.events.closing += closing
        window.events.shown += lambda: log.info("window shown")
        on_termination(quit_app)
        storage = data_dir() / "webview"
        storage.mkdir(parents=True, exist_ok=True)
        webview.start(
            gui=gui,
            debug=args.debug,
            private_mode=False,
            storage_path=str(storage),
            icon=icon_path(),
        )
        log.info("window closed, stopping flows")
        if tray is not None:
            tray.stop()
        tray = None
        server.stop()
        log.info(
            "flows stopped"
            if not server.thread.is_alive()
            else "flows did not stop in time"
        )
    finally:
        if tray is not None:  # also after an error: pystray's thread would keep the process alive
            tray.stop()
        lock.release()
    return 0


def gui_backend() -> str | None:
    """Qt on Linux (pip wheels, no system packages needed); the OS web view elsewhere."""
    return os.environ.get("WIREFLY_GUI") or (
        "qt" if sys.platform.startswith("linux") else None
    )


def bundled_ui_dir() -> Path | None:
    """The UI shipped inside a frozen (PyInstaller) app."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "ui" if base else None


def icon_path() -> str | None:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[1]))
    # WinForms (the Windows window) only takes .ico; the PNG everywhere else
    icon = base / "assets" / ("icon.ico" if sys.platform == "win32" else "icon.png")
    return str(icon) if icon.exists() else None

