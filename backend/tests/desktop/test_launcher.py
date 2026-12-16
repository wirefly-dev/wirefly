"""Desktop launcher: everything but the window itself (no GUI needed)."""

import json
import socket
import sys
import urllib.request
from pathlib import Path

import pytest

from wirefly import desktop
from wirefly.desktop import EmbeddedServer, ProjectLock, bind_socket, data_dir
from wirefly.server import create_app


def get(port: int, path: str) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
        return json.loads(r.read())


# ---- port -------------------------------------------------------------------


def test_bind_prefers_the_requested_port() -> None:
    probe = bind_socket("127.0.0.1", 0)
    free = probe.getsockname()[1]
    probe.close()
    sock = bind_socket("127.0.0.1", free, tries=1)
    try:
        assert sock.getsockname()[1] == free
    finally:
        sock.close()


def test_bind_skips_a_busy_port() -> None:
    busy = bind_socket("127.0.0.1", 0)
    port = busy.getsockname()[1]
    try:
        sock = bind_socket("127.0.0.1", port, tries=3)
        try:
            assert sock.getsockname()[1] != port
        finally:
            sock.close()
    finally:
        busy.close()


def test_bind_falls_back_to_any_free_port() -> None:
    busy = bind_socket("127.0.0.1", 0)
    port = busy.getsockname()[1]
    try:
        sock = bind_socket(
            "127.0.0.1", port, tries=1
        )  # only the busy one to try, then 0
        try:
            assert sock.getsockname()[1] not in (0, port)
        finally:
            sock.close()
    finally:
        busy.close()


def test_bound_socket_listens() -> None:
    sock = bind_socket("127.0.0.1", 0)
    try:
        client = socket.create_connection(sock.getsockname(), timeout=2)
        client.close()
    finally:
        sock.close()


# ---- project lock ------------------------------------------------------------


def test_lock_is_exclusive(tmp_path: Path) -> None:
    first, second = ProjectLock(tmp_path), ProjectLock(tmp_path)
    assert first.acquire()
    try:
        assert not second.acquire()
    finally:
        first.release()
    assert second.acquire()
    second.release()


def test_lock_file_removed_on_release(tmp_path: Path) -> None:
    lock = ProjectLock(tmp_path)
    assert lock.acquire()
    assert lock.path.exists()
    lock.release()
    assert not lock.path.exists()


def test_release_twice_is_harmless(tmp_path: Path) -> None:
    lock = ProjectLock(tmp_path)
    lock.release()  # never acquired
    assert lock.acquire()
    lock.release()
    lock.release()


def test_stale_lock_file_does_not_block(tmp_path: Path) -> None:
    (tmp_path / ".wirefly.lock").write_text("")  # left behind by a killed app
    lock = ProjectLock(tmp_path)
    assert lock.acquire()
    lock.release()


def test_different_projects_lock_independently(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, b = ProjectLock(tmp_path / "a"), ProjectLock(tmp_path / "b")
    assert a.acquire() and b.acquire()
    a.release()
    b.release()


# ---- embedded server ----------------------------------------------------------


def test_embedded_server_serves_and_stops(tmp_path: Path) -> None:
    server = EmbeddedServer(create_app(tmp_path), bind_socket("127.0.0.1", 0))
    server.start()
    try:
        assert get(server.port, "/api/info")["name"] == tmp_path.name
    finally:
        server.stop()
    assert not server.thread.is_alive()
    with pytest.raises(OSError):
        get(server.port, "/api/info")


def test_embedded_server_runs_the_project_flows(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    (tmp_path / "flows" / "main.yaml").write_text(
        "id: main\nlabel: Main\nnodes:\n  - id: n1\n    type: inject\n    config: {}\n"
    )
    server = EmbeddedServer(create_app(tmp_path), bind_socket("127.0.0.1", 0))
    server.start()
    try:
        flows = get(server.port, "/api/flows")
        assert [n["id"] for t in flows["tabs"] for n in t["nodes"]] == ["n1"]
    finally:
        server.stop()


def test_embedded_server_start_failure_is_reported(tmp_path: Path) -> None:
    async def broken(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.failed", "message": "boom"})

    server = EmbeddedServer(broken, bind_socket("127.0.0.1", 0))
    with pytest.raises(RuntimeError, match="did not start"):
        server.start(timeout=10)
    assert not server.thread.is_alive()


# ---- folders and CLI ----------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("linux", {"XDG_DATA_HOME": "/x/data"}, Path("/x/data/wirefly")),
        ("linux", {}, Path.home() / ".local/share/wirefly"),
        ("darwin", {}, Path.home() / "Library/Application Support/Wirefly"),
        ("win32", {"APPDATA": "/x/roaming"}, Path("/x/roaming/Wirefly")),
    ],
)
def test_data_dir_per_os(
    monkeypatch: pytest.MonkeyPatch, platform: str, env: dict, expected: Path
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    for key in ("XDG_DATA_HOME", "APPDATA"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert data_dir() == expected


def test_gui_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WIREFLY_GUI", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert desktop.gui_backend() == "qt"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert desktop.gui_backend() is None
    monkeypatch.setenv("WIREFLY_GUI", "gtk")
    assert desktop.gui_backend() == "gtk"


def test_bundled_ui_dir_only_when_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert desktop.bundled_ui_dir() is None
    monkeypatch.setattr(sys, "_MEIPASS", "/frozen", raising=False)
    assert desktop.bundled_ui_dir() == Path("/frozen/ui")


def test_icon_is_shipped() -> None:
    assert desktop.icon_path() is not None


def test_missing_ui_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    pytest.importorskip("webview")
    monkeypatch.chdir(tmp_path)
    assert desktop.main([str(tmp_path / "p"), "--ui", str(tmp_path / "nope")]) == 2
    assert "UI not found" in capsys.readouterr().err


def test_already_running_project_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    pytest.importorskip("webview")
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<html></html>")
    project = tmp_path / "p"
    project.mkdir()
    monkeypatch.chdir(tmp_path)
    held = ProjectLock(project)
    assert held.acquire()
    try:
        assert desktop.main([str(project), "--ui", str(ui)]) == 1
        assert "already running" in capsys.readouterr().err
    finally:
        held.release()


# ---- logging without a console ------------------------------------------------

import io  # noqa: E402
import logging  # noqa: E402


@pytest.fixture
def clean_logging():
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for h in list(root.handlers):
        if h not in before:
            root.removeHandler(h)
            h.close()


def _flush() -> None:
    for h in logging.getLogger().handlers:
        h.flush()


def test_no_console_logs_to_file(tmp_path: Path, clean_logging) -> None:
    path = desktop.configure_logging("info", stderr=None, folder=tmp_path)
    assert path == tmp_path / "wirefly.log"
    logging.getLogger("wirefly.desktop").info("flows stopped")
    _flush()
    assert "flows stopped" in path.read_text(encoding="utf-8")


def test_console_only_by_default(tmp_path: Path, clean_logging) -> None:
    out = io.StringIO()
    assert desktop.configure_logging("info", stderr=out, folder=tmp_path) is None
    logging.getLogger("wirefly.desktop").info("hello")
    _flush()
    assert "hello" in out.getvalue()
    assert not (tmp_path / "wirefly.log").exists()


def test_log_file_under_unicode_data_dir(tmp_path: Path, clean_logging) -> None:
    folder = tmp_path / "Élodie Martin"
    path = desktop.configure_logging("info", stderr=None, folder=folder)
    logging.getLogger("wirefly.desktop").info("démarré")
    _flush()
    assert path is not None and "démarré" in path.read_text(encoding="utf-8")


# ---- the launcher entry of an AppImage --------------------------------------

from wirefly.desktop.install import exec_line, launch_command  # noqa: E402


def test_appimage_is_the_launch_command(tmp_path: Path, monkeypatch) -> None:
    image = tmp_path / "Wirefly-x86_64.AppImage"
    image.write_bytes(b"")
    monkeypatch.setenv("APPIMAGE", str(image))
    assert launch_command() == [str(image)]


def test_appimage_path_with_spaces_in_exec(tmp_path: Path, monkeypatch) -> None:
    image = tmp_path / "Mes Téléchargements" / "Wirefly-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"")
    monkeypatch.setenv("APPIMAGE", str(image))
    assert exec_line(launch_command()) == f'"{image}"'


def test_stale_appimage_variable_ignored(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("APPIMAGE", raising=False)
    expected = launch_command()
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "gone.AppImage"))
    assert launch_command() == expected


# ---- the installer's "app is running" mutex (Windows) -------------------------


def test_app_mutex_only_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert desktop.hold_app_mutex() is None


def test_app_mutex_name_matches_the_installer() -> None:
    iss = (Path(__file__).resolve().parents[3] / "desktop" / "windows" / "wirefly.iss").read_text()
    assert f"AppMutex={desktop.APP_MUTEX}" in iss


def test_windows_window_icon_is_an_ico(monkeypatch) -> None:
    """WinForms only takes .ico files as a window icon (a PNG crashes the window)."""
    monkeypatch.setattr(sys, "platform", "win32")
    icon = desktop.icon_path()
    assert icon is not None and icon.endswith(".ico")
    assert Path(icon).read_bytes()[:4] == b"\x00\x00\x01\x00"  # ICO header


def test_other_systems_window_icon_is_the_png(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert desktop.icon_path().endswith("icon.png")


# ---- review fixes: installer scope, second instance, session end, cleanup -----

import http.server  # noqa: E402
import types  # noqa: E402

ISS = Path(__file__).resolve().parents[3] / "desktop" / "windows" / "wirefly.iss"


def test_installer_is_per_user_only() -> None:
    """'All users' would install into the admin's own profile, unreadable by the other accounts."""
    iss = ISS.read_text(encoding="utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert "PrivilegesRequiredOverridesAllowed" not in iss


def test_lock_holder_port_is_readable(tmp_path: Path) -> None:
    lock = ProjectLock(tmp_path)
    assert lock.acquire()
    try:
        lock.write_port(18900)
        assert desktop.running_port(tmp_path) == 18900
    finally:
        lock.release()
    assert desktop.running_port(tmp_path) is None


def test_second_instance_asks_the_first_to_show(tmp_path: Path) -> None:
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    import threading

    threading.Thread(target=srv.handle_request, daemon=True).start()
    lock = ProjectLock(tmp_path)
    assert lock.acquire()
    try:
        lock.write_port(srv.server_address[1])
        assert desktop.show_running_instance(tmp_path) is True
    finally:
        lock.release()
        srv.server_close()
    assert hits == ["/api/desktop/show"]


def test_second_instance_without_a_running_server(tmp_path: Path) -> None:
    lock = ProjectLock(tmp_path)
    assert lock.acquire()
    try:
        probe = bind_socket("127.0.0.1", 0)
        free = probe.getsockname()[1]
        probe.close()
        lock.write_port(free)  # nobody listens there
        assert desktop.show_running_instance(tmp_path) is False
    finally:
        lock.release()


def test_show_route_calls_back(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from wirefly.registry import default_registry

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html>", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    app = create_app(project, ui, default_registry())  # with the UI mounted on "/", as in the app
    shown: list[bool] = []
    desktop.add_show_route(app, lambda: shown.append(True))
    with TestClient(app) as client:
        assert client.post("/api/desktop/show").status_code == 200
    assert shown == [True]


def test_session_end_quits_on_windows(monkeypatch) -> None:
    """Windows shutdown / log off: quit cleanly instead of blocking it from the tray."""

    class Event:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    system_events = types.SimpleNamespace(SessionEnding=Event())
    microsoft = types.ModuleType("Microsoft")
    win32 = types.ModuleType("Microsoft.Win32")
    win32.SystemEvents = system_events
    monkeypatch.setitem(sys.modules, "Microsoft", microsoft)
    monkeypatch.setitem(sys.modules, "Microsoft.Win32", win32)
    monkeypatch.setattr(sys, "platform", "win32")
    quit_calls: list[bool] = []
    assert desktop.quit_on_session_end(lambda: quit_calls.append(True)) is True
    for handler in system_events.SessionEnding.handlers:
        handler(None, None)
    assert quit_calls == [True]


def test_session_end_elsewhere_is_a_no_op(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert desktop.quit_on_session_end(lambda: None) is False


def _launcher():
    import importlib.util

    spec = importlib.util.spec_from_file_location("bn_launcher", Path(__file__).resolve().parents[3] / "desktop" / "launcher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # __name__ is not "__main__": nothing starts
    return module


@pytest.mark.parametrize(("outcome", "code"), [(lambda: 0, 0), (lambda: 3, 3), (lambda: 1 / 0, 1), (lambda: sys.exit(2), 2)])
def test_launcher_always_exits_the_process(monkeypatch, outcome, code) -> None:
    """Whatever main() does — return, raise, sys.exit — the frozen app ends: no thread (a tray icon)
    can keep a windowless process alive."""
    launcher = _launcher()
    exits: list[int] = []
    monkeypatch.setattr(launcher.os, "_exit", exits.append)
    launcher.run(outcome)
    assert exits == [code]


def test_a_stop_that_hangs_logs_where_every_thread_is(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """A node that blocks the event loop on stop: the app quits anyway and says what was stuck."""
    import time

    from wirefly.node import Node

    class Stuck(Node):
        type = "zz-stuck"

        async def on_stop(self) -> None:
            time.sleep(3)  # blocks the whole loop: no timeout of the runtime can end it

    app = create_app(tmp_path)
    app.state.runtime.registry.register(Stuck, "plugin")
    (tmp_path / "flows").mkdir()
    (tmp_path / "flows" / "main.yaml").write_text("id: main\nlabel: Main\nnodes:\n  - id: s\n    type: zz-stuck\n    config: {}\n")
    server = EmbeddedServer(app, bind_socket("127.0.0.1", 0))
    server.start()
    with caplog.at_level("WARNING", logger="wirefly.desktop"):
        server.stop(timeout=0.5)
    assert "still stopping" in caplog.text and "on_stop" in caplog.text and "--- wirefly-server" in caplog.text
    server.thread.join(10)
