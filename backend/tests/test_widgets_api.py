"""The HTML widget API, the frame guard, and node types carrying the widget they resolve to."""

from __future__ import annotations

import textwrap
from pathlib import Path

from fastapi.testclient import TestClient

from wirefly.registry import default_registry
from wirefly.server import create_app

W = "/api/html-widgets"

# Every GET route, read once: none of them changes anything (a widget's frame may load any of them by
# navigating, with no Origin header). A new GET route fails this test until someone reads it and adds it.
SAFE_GETS = {
    "/api/backup", "/api/info",
    "/api/recordings",  # the recordings kept, read from recordings/ if it exists
    "/api/recordings/{rid}",
    "/api/replay",  # the last replay's report, kept in memory
    "/api/account/push",  # the devices, read from push/devices.json if it exists
    "/api/account/push/sent",  # the notifications sent, read from push/sent.json if it exists
    "/api/widgets/{node_id}/image",  # the newest image an Image node keeps in memory
    "/api/metrics",  # counters and the Metric nodes' values, read from memory
    "/api/history",  # the kept deploys, read from history/ if it exists
    "/api/history/{entry_id}",
    "/api/profile",
    "/api/node-health",
    "/api/git/diff",  # the last commit's flows and the files' own; git runs without its optional locks
    "/api/node-types",
    "/api/flows",
    "/api/html-widgets",
    "/api/html-widgets/{name:path}",
    "/api/dashboard",
    "/api/studio/templates",
    "/api/studio/widget-templates",
    "/api/studio/nodes",
    "/api/studio/nodes/{name}",
    "/api/studio/nodes/{name}/export",
    "/api/palette/catalog",  # reads wirefly.dev/packs.json, kept in memory an hour; writes nothing
    "/api/palette/packs",
    "/api/palette/packs/{pack}/tests",
    "/api/palette/updates",
    "/api/settings",
    "/api/health",
    "/api/auth/status",  # reads; may drop an expired session (bookkeeping)
    "/api/account",
    "/api/users",
    "/api/context/{scope}",  # reads the store; a flow or node with no context gets an empty stand-in
    "/api/tests",  # the Asserts' last verdicts; running them is a POST
    "/api/git",  # git status and log, with GIT_OPTIONAL_LOCKS=0: not even the index's stat cache is written
    "/api/debugger",  # the breakpoints and the messages they hold
    "/api/flow-templates",  # files shipped with Wirefly, read
    "/api/flow-templates/{tid}",
}


def app_for(root: Path):
    return create_app(root, registry=default_registry())


def test_crud_and_events(tmp_path: Path) -> None:
    app = app_for(tmp_path)
    with TestClient(app) as client:
        events = app.state.runtime.bus.subscribe()
        assert client.put(f"{W}/house-plan", json={"html": "<svg/>"}).status_code == 200
        assert client.get(W).json() == [{"name": "house-plan", "size": 6, "owner": "", "pack": None}]
        assert client.get(f"{W}/house-plan").json() == {"name": "house-plan", "html": "<svg/>", "owner": "", "pack": None}
        assert client.post(f"{W}/house-plan/rename", json={"to": "plan"}).status_code == 200
        assert client.delete(f"{W}/plan").status_code == 200
        assert client.get(f"{W}/plan").status_code == 404
        names = []
        while not events.empty():
            e = events.get_nowait()
            if e.get("t") == "widget-file":
                names.append(e["name"])
        assert names == ["house-plan", "house-plan", "plan", "plan"]


def test_bad_name_400_and_missing_404(tmp_path: Path) -> None:
    with TestClient(app_for(tmp_path)) as client:
        assert client.put(f"{W}/A", json={"html": "x"}).status_code == 400
        assert client.get(f"{W}/nope").status_code == 404
        assert client.delete(f"{W}/nope").status_code == 404
        assert client.put(f"{W}/big", json={"html": "x" * (2 * 1024 * 1024 + 1)}).status_code == 400


def test_frame_requests_refused(tmp_path: Path) -> None:
    with TestClient(app_for(tmp_path)) as client:
        assert client.get("/api/flows", headers={"sec-fetch-dest": "iframe"}).status_code == 403
        assert client.get("/api/flows", headers={"sec-fetch-dest": "empty"}).status_code == 200
        assert client.post("/mcp", headers={"sec-fetch-dest": "iframe"}).status_code == 403


def test_no_get_route_changes_anything(tmp_path: Path) -> None:
    app = app_for(tmp_path)
    gets = {r.path for r in app.routes if "GET" in getattr(r, "methods", set()) and r.path.startswith("/api/")}
    assert gets - SAFE_GETS == set(), "read these GET routes, check they change nothing, and add them to SAFE_GETS"


def test_node_types_resolve_html_widget(tmp_path: Path) -> None:
    pack = tmp_path / "nodes" / "packs" / "meters"
    (pack / "widgets").mkdir(parents=True)
    (pack / "widgets" / "meter.html").write_text("<m>")
    (pack / "wirefly-pack.toml").write_text(
        '[pack]\nname = "meters"\nversion = "1.0"\ndescription = "Meters"\nlicense = "MIT"\nwirefly = ">=0.1"\n'
        '[nodes]\nfiles = ["meter.py"]\n'
    )
    (pack / "meter.py").write_text(
        textwrap.dedent(
            '''
            from wirefly.node import Node

            class Meter(Node):
                """A meter."""
                type = "pack-meter"
                label = "Meter"
                widget = "html:meter"
            '''
        )
    )
    with TestClient(app_for(tmp_path)) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert types["pack-meter"]["widget"] == "html:meters/meter"
        assert types["ui-gauge"]["widget"] == "gauge"


def test_wirefly_widgets_are_served_read_only(tmp_path: Path) -> None:
    with TestClient(app_for(tmp_path)) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert types["ui-clock"]["widget"] == "html:wirefly/clock"
        r = client.get(f"{W}/wirefly/timer")
        assert r.status_code == 200 and r.json()["pack"] == "wirefly" and "wirefly.onValue" in r.json()["html"]
        assert client.get(f"{W}/wirefly/nope").status_code == 404
        assert [i["name"] for i in client.get(W).json()] == []  # theirs, not the project's: not listed
