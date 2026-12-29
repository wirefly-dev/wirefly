"""HTTP/WebSocket server: REST API for the editor, live events, static UI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import os
import re
import secrets
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import unquote

import yaml
from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_serializer,
    model_validator,
    StrictStr,
    ValidationError,
)

from . import __version__
from .context import SCOPES, Context, context_rows, storable
from .events import sanitize
from .flowtests import tests_of
from . import backup, flowtemplates, vcs
from .fields import FieldError, validate_config
from .importers.nodered import convert as convert_node_red
from .jsonutil import jsonable
from .nodes.http import BodyTooLarge, max_body, max_pending, read_body
from .nodes.widgets import UiFile, file_name
from .palette.routes import register as palette_register
from .palette.updates import UpdateChecker
from .auth import Auth, AuthConfig
from .auth.middleware import LOOPBACK, AuthGate, identify, host_only
from .auth.roles import visible as visible_to_dashboard
from .auth.routes import register as auth_register
from .palette.startup import ensure_deps, swap_pending, waiting_packs
from .project import ID_PATTERN, Project
from .maketest import make_test
from .recorder import RecordError, Recorder, decode
from .registry import Registry, default_registry
from .history import DeployHistory
from .push import service as push_service
from .runtime import ENV_SLOT, FlowDef, GroupDef, NodeDef, Runtime
from .servers import migrate_defs
from .settings import UPDATE_EVERY
from .settings import merge as merge_settings
from .settings import read as read_settings
from .studio import templates as studio_templates
from .studio.service import Studio, StudioError
from .subflows import PREFIX as SUBFLOW_PREFIX
from .subflows import SubflowDef, SubflowParam, check_param, find_cycle, sync_types
from .watchdog import LoopWatchdog
from .widgets import WidgetError, WidgetNotFound, WidgetStore, owner_of

log = logging.getLogger("wirefly.server")


# ---------------------------------------------------------------- API models
# The editor's view of a flow: nodes with a position, and edges between ports.


class BackupIn(BaseModel):
    passphrase: str = Field(default="", max_length=1000)


class RestoreIn(BackupIn):
    without_private: bool = False


# Ids end up in file names (flows/<tab>.yaml, flows/<tab>/<node>.py): no dots, no slashes.
ID = Annotated[str, Field(pattern=ID_PATTERN, max_length=80)]
MAX_OUTPUTS = 64
LIVE_RECHECK = 5.0  # seconds: the live connection checks its account at least this often (see ws())


class ApiNode(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    id: ID
    type: str = Field(min_length=1, max_length=100)
    x: float = Field(default=0, ge=-1e7, le=1e7)
    y: float = Field(default=0, ge=-1e7, le=1e7)
    config: dict[str, FiniteJson] = Field(default_factory=dict)
    disabled: bool = False  # kept in the flow, not started


class ApiEdge(BaseModel):
    source: ID
    output: int = Field(default=0, ge=0, lt=MAX_OUTPUTS)
    target: ID
    # a service wire: from a server node to the target's service port `service` (e.g. "broker")
    service: str | None = Field(default=None, min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]*$")
    disabled: bool = False  # a message wire kept but cut: nothing is sent on it

    @model_serializer(mode="wrap")
    def _drop_empty_service(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        if data.get("service") is None:
            data.pop("service", None)  # message wires keep their usual shape
        if not data.get("disabled"):
            data.pop("disabled", None)
        return data


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class PushSubscription(BaseModel):
    """What a browser's PushManager.subscribe() gives, and a name for the device."""

    endpoint: str = Field(max_length=2000)
    keys: PushKeys
    name: str = Field(default="", max_length=80)


class PushAnswer(BaseModel):
    """A tap on a notification's button: the notification, its token, the button, the device."""

    id: str = Field(max_length=40)
    token: str = Field(max_length=100)
    action: int = Field(ge=0, le=10)
    endpoint: str = Field(default="", max_length=2000)


class ApiGroup(BaseModel):
    """A titled frame around some nodes of a tab (for the eye: the runtime ignores it)."""

    id: ID
    label: str = Field(default="", max_length=200)
    color: str = Field(default="", pattern=r"^(#[0-9a-fA-F]{6})?$")
    nodes: list[ID] = Field(default_factory=list, max_length=5000)


class ApiTab(BaseModel):
    id: ID
    label: str = Field(max_length=200)
    owner: Literal["", "ai"] = ""  # "ai": a tab an AI client made through /mcp
    disabled: bool = False  # none of its nodes start (a subflow ignores it)
    nodes: list[ApiNode] = Field(default_factory=list, max_length=5000)
    edges: list[ApiEdge] = Field(default_factory=list, max_length=20000)
    groups: list[ApiGroup] = Field(default_factory=list, max_length=1000)


class ApiParam(BaseModel):
    name: str = Field(max_length=60)
    label: str = Field(default="", max_length=200)
    type: Literal["str", "num", "bool"] = "str"
    default: str | float | bool = ""

    @model_validator(mode="after")
    def _valid(self) -> ApiParam:
        check_param(SubflowParam(self.name, self.label, self.type, self.default))
        return self


class ApiSubflow(ApiTab):
    model_config = ConfigDict(allow_inf_nan=False)
    description: str = Field(default="", max_length=20000)
    icon: str = Field(default="boxes", max_length=60)
    params: list[ApiParam] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _unique_params(self) -> ApiSubflow:
        names = [p.name for p in self.params]
        if len(names) != len(set(names)):
            raise ValueError(f"subflow {self.id!r}: two parameters have the same name")
        return self


class ApiFlows(BaseModel):
    tabs: list[ApiTab] = Field(max_length=500)
    subflows: list[ApiSubflow] = Field(default_factory=list, max_length=500)
    rev: int | None = None  # in GET: the deploy these flows come from (ignored in PUT: see `base`)

    @model_validator(mode="after")
    def _unique_ids(self) -> ApiFlows:
        graphs = [t.id for t in self.tabs] + [s.id for s in self.subflows]
        if len(graphs) != len(set(graphs)):
            raise ValueError("two flow tabs or subflows have the same id")
        seen: set[str] = set()
        for t in [*self.tabs, *self.subflows]:
            for n in t.nodes:
                if n.id in seen:
                    raise ValueError(f"node id {n.id!r} is used twice")
                seen.add(n.id)
        cycle = find_cycle([SubflowDef(id=s.id, label=s.label, nodes=_graph_defs(s, None)) for s in self.subflows])
        if cycle:
            raise ValueError(f"a subflow cannot contain itself: {' → '.join(cycle)}")
        return self


class Placement(BaseModel):
    id: ID
    x: int = Field(ge=0, le=1000)
    y: int = Field(ge=0, le=10000)
    w: int = Field(ge=1, le=64)
    h: int = Field(ge=1, le=100)


class DashboardData(BaseModel):
    pages: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(max_length=100)
    layouts: dict[Annotated[str, Field(max_length=60)], list[Placement]] = Field(default_factory=dict)


def event_json(event: Any) -> str:
    """An event as JSON text, whatever it holds.

    Events are sanitized where they are produced, but one value JSON cannot write (an object in a
    status, NaN…) must not close the socket — every reconnection would fail on the same snapshot.
    """
    try:
        return json.dumps(event, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        pass
    try:  # objects as their repr, everything else untouched
        return json.dumps(event, allow_nan=False, default=lambda o: sanitize(o))
    except (TypeError, ValueError, RecursionError):
        return json.dumps(sanitize(event), allow_nan=False)  # last resort: may truncate


MAX_JSON_DEPTH = 100


def finite_json(value: Any, _depth: int = 0) -> Any:
    """Reject NaN/Infinity (Python's parser accepts them, but they are not JSON)."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("NaN and Infinity are not valid JSON values")
    if isinstance(value, dict | list):
        if _depth >= MAX_JSON_DEPTH:  # past it, nothing would be checked: refuse instead
            raise ValueError(f"value nested more than {MAX_JSON_DEPTH} levels deep")
        for v in value.values() if isinstance(value, dict) else value:
            finite_json(v, _depth + 1)
    return value


FiniteJson = Annotated[Any, AfterValidator(finite_json)]


class ConfigCheck(BaseModel):
    config: dict[str, FiniteJson] = Field(default_factory=dict)


class WidgetInput(BaseModel):
    value: FiniteJson = None


class WidgetState(BaseModel):
    topic: StrictStr | None = None
    value: FiniteJson = None


class WidgetBody(BaseModel):
    html: str


class WidgetNew(BaseModel):
    name: str
    template: str = "blank"


class WidgetRename(BaseModel):
    to: str


class StudioCode(BaseModel):
    code: str


class NodeRedImport(BaseModel):
    flows: Any  # the Node-RED export, as pasted
    taken: list[str] = Field(default_factory=list, max_length=100000)  # ids already in the editor


class WireflyImport(BaseModel):
    text: str = Field(min_length=1, max_length=5_000_000)  # a flow file (flows/<tab>.yaml), as pasted


class WireflyExport(BaseModel):
    """The editor's tab, or one of its subflows (`subflow`), with all the editor's subflows to pick from."""

    tab: ApiTab | None = None
    subflows: list[ApiSubflow] = Field(default_factory=list, max_length=500)
    subflow: str = Field(default="", max_length=200)


def _clip(groups: list[GroupDef], defs: list[NodeDef]) -> dict[str, Any]:
    """A graph as the editor pastes it (ClipboardData)."""
    nodes, edges = _graph_api(defs)
    return {
        "wirefly": 1,
        "nodes": [n.model_dump() for n in nodes],
        "edges": [e.model_dump() for e in edges],
        "groups": [ApiGroup(id=g.id, label=g.label, color=g.color, nodes=g.nodes).model_dump() for g in groups],
    }


def flow_template(
    flow: FlowDef | None, subflows: list[SubflowDef], registry: Registry, tid: str, tags: list[str]
) -> dict[str, Any]:
    """A flow file as a flow template (see flowtemplates): the editor copies its subflows, then its tab (none in
    a file holding only a subflow)."""
    every = [*(flow.nodes if flow else []), *(n for sf in subflows for n in sf.nodes)]
    about = next((n.config for n in every if n.type == "comment"), {})
    brought = {SUBFLOW_PREFIX + sf.id for sf in subflows}
    return {
        "id": tid,
        "title": flow.label if flow else subflows[0].label,
        "description": str(about.get("text") or about.get("name") or (subflows[0].description if subflows else "")),
        "icon": "package",
        "tags": tags,
        "nodes": len(every),
        "missing": sorted({n.type for n in every if registry.get(n.type) is None and n.type not in brought}),
        "tab": _clip(flow.groups, flow.nodes) if flow else None,
        "subflows": [
            {
                "id": sf.id,
                "label": sf.label,
                "description": sf.description,
                "icon": sf.icon,
                "params": [{"name": p.name, "label": p.label, "type": p.type, "default": p.default} for p in sf.params],
                "graph": _clip(sf.groups, sf.nodes),
            }
            for sf in subflows
        ],
    }


def read_flow_file(project: Project, data: Any, default_id: str, base: Path) -> tuple[FlowDef | None, list[SubflowDef]]:
    """A flow file from elsewhere: a tab with the subflows it uses, or only subflows (an exported subflow)."""
    if not isinstance(data, dict) or not isinstance(data.get("nodes", []), list):
        raise ValueError("not a Wirefly flow file: it has no nodes list")  # noqa: TRY004 - a 422, not a bug
    subs = data.get("subflows") or []
    if not isinstance(subs, list) or not all(isinstance(sf, dict) for sf in subs):
        raise ValueError("not a Wirefly flow file: its subflows are not a list")
    if "nodes" not in data and not subs:
        raise ValueError("not a Wirefly flow file: it has no nodes list")
    flow = project.parse_flow(data, default_id, base, secrets=False) if "nodes" in data else None
    return flow, [project.parse_subflow(sf, f"{default_id}-{i}", base, secrets=False) for i, sf in enumerate(subs)]


class StudioRun(BaseModel):
    code: str
    type: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    timeout: float = Field(default=10, gt=0, le=60)


class StudioNew(BaseModel):
    name: str
    template: str = "transform"


class StudioCases(BaseModel):
    cases: list[dict[str, Any]]


def _graph_api(defs: list[NodeDef]) -> tuple[list[ApiNode], list[ApiEdge]]:
    nodes = [
        ApiNode(id=n.id, type=n.type, x=n.position[0], y=n.position[1], config=n.config, disabled=n.disabled)
        for n in defs
    ]
    edges = [
        ApiEdge(source=n.id, output=i, target=t, disabled=i < len(n.wires_off) and t in n.wires_off[i])
        for n in defs
        for i, targets in enumerate(n.wires)
        for t in targets
    ]
    edges += [ApiEdge(source=sid, target=n.id, service=slot) for n in defs for slot, sid in n.uses.items()]
    edges += [ApiEdge(source=eid, target=n.id, service=ENV_SLOT) for n in defs for eid in n.env_from]
    return nodes, edges


def flows_to_api(flows: list[FlowDef], subflows: list[SubflowDef] | None = None) -> ApiFlows:
    tabs = []
    for f in flows:
        nodes, edges = _graph_api(f.nodes)
        groups = [ApiGroup(id=g.id, label=g.label, color=g.color, nodes=g.nodes) for g in f.groups]
        tabs.append(
            ApiTab(id=f.id, label=f.label, owner=f.owner, disabled=f.disabled, nodes=nodes, edges=edges, groups=groups)
        )
    subs = []
    for sf in subflows or []:
        nodes, edges = _graph_api(sf.nodes)
        subs.append(
            ApiSubflow(
                id=sf.id,
                label=sf.label,
                description=sf.description,
                icon=sf.icon,
                params=[ApiParam(name=p.name, label=p.label, type=p.type, default=p.default) for p in sf.params],
                nodes=nodes,
                edges=edges,
                groups=[ApiGroup(id=g.id, label=g.label, color=g.color, nodes=g.nodes) for g in sf.groups],
            )
        )
    return ApiFlows(tabs=tabs, subflows=subs)


def _graph_defs(tab: ApiTab, registry: Registry | None) -> list[NodeDef]:
    ids = {n.id for n in tab.nodes}
    defs = []
    for n in tab.nodes:
        cls = registry.get(n.type) if registry else None
        n_out = int(n.config.get("outputs", 0)) if cls and "outputs" in cls.Config.model_fields else 0
        n_out = max(n_out, cls.outputs if cls else 0)
        wires: list[list[str]] = [[] for _ in range(n_out)]
        off: list[list[str]] = []
        mine = [e for e in tab.edges if e.service and e.target == n.id and e.source in ids]
        uses = {e.service: e.source for e in mine if e.service != ENV_SLOT}
        env_from = list(dict.fromkeys(e.source for e in mine if e.service == ENV_SLOT))
        for e in tab.edges:
            if e.service:
                continue
            if e.source == n.id and e.target in ids:
                while len(wires) <= e.output:
                    wires.append([])
                if e.target not in wires[e.output]:
                    wires[e.output].append(e.target)
                if e.disabled:
                    while len(off) <= e.output:
                        off.append([])
                    if e.target not in off[e.output]:
                        off[e.output].append(e.target)
        defs.append(
            NodeDef(
                id=n.id, type=n.type, flow_id=tab.id, config=n.config, position=(n.x, n.y), wires=wires, uses=uses,
                env_from=env_from, disabled=n.disabled, wires_off=off,
            )
        )
    return defs


def api_to_flows(data: ApiFlows, registry: Registry) -> list[FlowDef]:
    return [
        FlowDef(
            id=tab.id,
            label=tab.label,
            nodes=_graph_defs(tab, registry),
            owner=tab.owner,
            disabled=tab.disabled,
            groups=[GroupDef(id=g.id, label=g.label, color=g.color, nodes=list(g.nodes)) for g in tab.groups],
        )
        for tab in data.tabs
    ]


def api_to_subflows(data: ApiFlows, registry: Registry) -> list[SubflowDef]:
    return [
        SubflowDef(
            id=s.id,
            label=s.label,
            description=s.description,
            icon=s.icon,
            params=[SubflowParam(p.name, p.label, p.type, p.default) for p in s.params],
            nodes=_graph_defs(s, registry),
            groups=[GroupDef(id=g.id, label=g.label, color=g.color, nodes=list(g.nodes)) for g in s.groups],
        )
        for s in data.subflows
    ]


# ------------------------------------------------------------- same origin
# The API has no login: any page the user visits could otherwise talk to a Wirefly on
# localhost (a WebSocket is not bound by the browser's same-origin policy, and a plain
# POST needs no preflight). Requests carrying an Origin must come from Wirefly's own page.

def same_origin(headers: Any) -> bool:
    """True when the request does not come from another website.

    No Origin header (curl, scripts, same-origin GET) → allowed. Otherwise the Origin must be the
    host the request was sent to, a loopback page talking to a loopback Wirefly (the UI dev
    server), or listed in WIREFLY_ALLOWED_ORIGINS (comma-separated, for reverse proxies).
    """
    origin = headers.get("origin")
    if not origin:
        return True
    netloc = origin.split("://", 1)[-1].split("/", 1)[0].lower()
    host = (headers.get("host") or "").lower()
    if netloc == host:
        return True
    if host_only(netloc) in LOOPBACK and host_only(host) in LOOPBACK:
        return True
    allowed = {o.strip().lower().rstrip("/") for o in os.environ.get("WIREFLY_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    return origin.lower().rstrip("/") in allowed


# ----------------------------------------------------------------- the app


class _McpEndpoint:
    """ASGI wrapper of the MCP app: one endpoint at /mcp (with or without the trailing slash), and the
    optional bearer token (a signed-in account, or an access token, gets in as well)."""

    def __init__(self, inner: Any, token: str | None) -> None:
        self.inner = inner
        self.token = token

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            if self.token is not None and not (scope.get("wirefly.who") or {}).get("user"):
                auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
                if not secrets.compare_digest(auth, f"Bearer {self.token}"):
                    body = b'{"detail": "missing or wrong MCP token"}'
                    await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": body})
                    return
            scope = {**scope, "path": "/", "raw_path": b"/", "root_path": ""}
        await self.inner(scope, receive, send)


MAX_CONTEXT_KEY = 200


class GitCommit(BaseModel):
    message: str = Field(max_length=vcs.MAX_MESSAGE)


class GitRemote(BaseModel):
    url: str = Field(max_length=2000)


class Breakpoint(BaseModel):
    on: bool


class ContinueHeld(BaseModel):
    """A held message goes on: as it was, or as `msg` (changed in the editor); `step`: hold what comes out next."""

    msg: dict[str, Any] | None = None
    step: bool = False


class StartRecording(BaseModel):
    nodes: list[str]


class StartReplay(BaseModel):
    """One message (`index`) or all of them. `hold`: in a copy of the flows, where nothing really acts."""

    index: int | None = None
    pace: Literal["fast", "recorded"] = "fast"
    hold: bool = True


class MakeTest(BaseModel):
    index: int


class RunTests(BaseModel):
    """What POST /api/tests/run runs: one flow tab, or every tab."""

    tab: str | None = None
    # start the nodes of the tabs under test again first (node context emptied): as after a deploy
    fresh: bool = False


def create_app(project_dir: Path, ui_dir: Path | None = None, registry: Registry | None = None, auth: AuthConfig | None = None) -> FastAPI:
    """The Wirefly app of a project. `auth`: how sign-in works (None: no sign-in, as for tests and embedding;
    `wirefly run` asks for it)."""
    backup.apply_staged(project_dir)  # before anything reads the project
    registry = registry or default_registry()
    runtime = Runtime(registry)
    runtime.project_root = project_dir
    runtime.contexts.open(project_dir)  # what the nodes kept before the last stop
    project = Project(project_dir, registry)
    history = DeployHistory(project_dir)
    studio = Studio(project_dir, registry, runtime.bus)
    widgets = WidgetStore(project_dir, studio.packs_dir)
    runtime.widget_exists = widgets.exists
    watchdog = LoopWatchdog(runtime)
    updates = UpdateChecker(studio, runtime.bus.emit, lambda: UPDATE_EVERY[read_settings(project.settings()).pack_updates])
    nightly = backup.NightlyBackup(project_dir, lambda: read_settings(project.settings()).nightly_backup, runtime.bus.emit)
    auth_file = Path(os.environ["WIREFLY_AUTH_FILE"]) if os.environ.get("WIREFLY_AUTH_FILE") else project_dir / "auth.yaml"
    auth_service = Auth(auth_file, auth or AuthConfig(enabled=False))

    async def remind_setup() -> None:
        """Until the first account exists, say again now and then where to create it."""
        # the desktop app: its window needs no account (one is made in Settings › Users, for other devices)
        while auth_service.needs_setup() and auth_service.setup_code and not auth_service.config.trust_loopback:
            log.warning("No account yet: create the first one at /#/setup?code=%s (this code changes at each start)", auth_service.setup_code)
            await asyncio.sleep(600)

    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        swap_pending(studio)  # dependencies an update installed while the old ones were in use
        studio.load_all()  # project nodes must exist before the flows that use them start
        subflows = project.load_subflows()
        flows = project.load_flows()
        if migrate_defs(flows, subflows):  # flows written before server nodes existed
            project.save_flows(flows, subflows)
            log.info("flows migrated to MQTT broker nodes and saved")
        sync_types(registry, subflows)
        await runtime.deploy(flows, subflows)
        await keep_in_history("", "as Wirefly started")  # the files may have been changed by hand meanwhile
        await watchdog.start()
        # packs whose dependencies are not installed for this machine: install them, then start their nodes
        installing = asyncio.create_task(install_waiting(waiting_packs(studio)))
        updates.start()
        reminding = asyncio.create_task(remind_setup())
        backing_up = asyncio.create_task(nightly.run())
        async with app.state.mcp.session_manager.run():
            yield
        reminding.cancel()
        backing_up.cancel()
        await updates.stop()
        installing.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):  # logged where it happened
            await installing
        await watchdog.stop()
        try:
            await runtime.recorder.close()
        except (OSError, RecordError):
            log.exception("the recording in progress could not be kept")
        await runtime.stop()

    app = FastAPI(title="Wirefly", version=__version__, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI echoes the invalid input back; it may hold NaN, bytes… → make it JSON-safe
        try:
            detail = jsonable(exc.errors())
        except ValueError:  # the rejected input is nested too deeply to be echoed in full
            detail = sanitize(exc.errors())
        return JSONResponse(status_code=422, content={"detail": detail})
    app.state.runtime = runtime
    app.state.project = project
    app.state.studio = studio
    app.state.widgets = widgets
    app.state.watchdog = watchdog

    # ---- user endpoints created by "HTTP in" nodes -------------------------
    @app.middleware("http")
    async def http_in_nodes(request: Request, call_next):  # noqa: ANN001, ANN202
        table = runtime.services.get("http")
        path = request.url.path
        ours = path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/")  # not HTTP-in endpoints
        if ours and not same_origin(request.headers):
            return JSONResponse({"detail": "cross-site request refused"}, 403)
        if ours and request.headers.get("sec-fetch-dest") == "iframe":
            # nothing of the API is ever shown in a frame: a widget navigating its own frame gets nothing
            return JSONResponse({"detail": "not for frames"}, 403)
        node = table.match(request.method, path) if table and not ours else None
        if node is None:
            return await call_next(request)
        if table.busy >= max_pending():
            return JSONResponse({"error": "too many requests waiting for an answer"}, 503, {"Retry-After": "5"})
        table.busy += 1
        try:
            return await answer_http_in(request, node, path)
        finally:
            table.busy -= 1

    async def answer_http_in(request: Request, node: Any, path: str) -> Response:
        try:
            body = await read_body(request, max_body())
        except BodyTooLarge:
            return JSONResponse({"error": f"request body larger than {max_body()} bytes"}, 413)
        ctype = request.headers.get("content-type", "")
        payload: Any
        if request.method == "GET":
            payload = dict(request.query_params)
        elif "json" in ctype:
            try:
                payload = json.loads(body or b"null")
            except ValueError:
                payload = body.decode(errors="replace")
        elif ctype.startswith("text/") or "form" in ctype:
            payload = body.decode(errors="replace")
        else:
            payload = body
        req = {
            "method": request.method,
            "path": path,
            "query": dict(request.query_params),
            "headers": dict(request.headers),
        }
        reply = await node.handle(req, payload)
        if isinstance(reply.body, bytes):
            return Response(reply.body, reply.status, reply.headers)
        if isinstance(reply.body, str):
            return Response(reply.body, reply.status, reply.headers, media_type="text/plain")
        return JSONResponse(sanitize(reply.body), reply.status, reply.headers)

    # ---- editor API --------------------------------------------------------
    @app.get("/api/info")
    async def info() -> dict[str, Any]:
        return {"name": project.name, "version": __version__, "rev": runtime.rev}

    @app.get("/api/metrics")
    async def metrics() -> Response:
        """Wirefly's numbers and the Metric nodes' values, in Prometheus' text format."""
        from .nodes.metric import exposition

        return Response(exposition(runtime, __version__), media_type="text/plain; version=0.0.4; charset=utf-8")

    @app.get("/api/node-types")
    async def node_types() -> list[dict[str, Any]]:
        out = registry.describe()
        for t in out:  # a pack node's "html:<name>" means its own pack's widget first: say which
            w = t.get("widget")
            if isinstance(w, str) and w.startswith("html:"):
                full = widgets.resolve(w[5:], registry.pack(t["type"]))
                if full:
                    t["widget"] = f"html:{full}"
        return out

    @app.post("/api/node-types/{type}/validate")
    async def validate_node_config(type: str, body: ConfigCheck) -> dict[str, list[FieldError]]:
        cls = registry.get(type)
        if cls is None:
            raise HTTPException(404, f"unknown node type {type!r}")
        return {"errors": validate_config(cls, body.config, skip_placeholders=True)}

    def role(conn: Request | WebSocket) -> str:
        return (conn.scope.get("wirefly.who") or {}).get("role") or "admin"

    def is_widget(type_: str) -> bool:
        cls = registry.get(type_)
        return cls is not None and getattr(cls, "widget", None) is not None

    def widget_ids() -> set[str]:
        """The running nodes that have a dashboard widget: what a dashboard account may see and use."""
        return {node_id for node_id, node in runtime.nodes.items() if getattr(node, "widget", None) is not None}

    @app.get("/api/flows")
    async def get_flows(request: Request) -> ApiFlows:
        data = flows_to_api(runtime.flows, runtime.subflows)
        data.rev = runtime.rev
        if role(request) != "admin":
            # a dashboard account sees the widget nodes only: no wires, no other node, no subflow
            for tab in data.tabs:
                tab.nodes = [n for n in tab.nodes if is_widget(n.type)]
                tab.edges = []
            data.subflows = []
        return data

    deploying = asyncio.Lock()  # two editors deploying at once: what runs and what is saved must match

    async def redeploy() -> None:
        """Start the deployed nodes that could not start (their type just appeared: a pack finished loading)."""
        async with deploying:
            await runtime.deploy(runtime.flows, runtime.subflows)

    async def install_waiting(packs: list[str]) -> None:
        for pack in packs:
            try:
                if await ensure_deps(studio, pack):
                    await redeploy()
            except Exception:  # one pack must not keep the others from installing
                log.exception("pack %s: dependencies or redeploy failed", pack)

    async def deploy_locked(data: ApiFlows, by: str = "", note: str = "") -> dict[str, Any]:
        """Deploy, save, and keep in the history. The caller holds `deploying`."""
        subflows = api_to_subflows(data, registry)
        # instance node types follow their subflow (palette, outputs, parameter form)
        if sync_types(registry, subflows):
            runtime.bus.emit({"t": "catalog"})
        flows = api_to_flows(data, registry)
        res = await runtime.deploy(flows, subflows)
        await asyncio.to_thread(project.save_flows, flows, subflows)
        await keep_in_history(by, note)
        await autocommit(by, note)
        return {
            "rev": runtime.rev,
            "started": res.started,
            "stopped": res.stopped,
            "errors": res.errors,
            "field_errors": res.field_errors,
        }

    # the AI's changes to its own tabs (imported here: the workspace module imports this one)
    from .ai.workspace import AiConflict, AiWorkspace

    def current_flows() -> ApiFlows:
        return flows_to_api(runtime.flows, runtime.subflows)

    async def autocommit(by: str, note: str) -> None:
        """Settings › Commit at every deploy: the deploy becomes a commit (when the project is in a repository)."""
        if not read_settings(project.settings()).git_autocommit:
            return
        message = f"Deploy{f' by {by}' if by else ''}{f': {note}' if note else ''}"
        try:
            await asyncio.to_thread(vcs.commit, project_dir, message, by)
        except vcs.GitError as exc:
            if not str(exc).startswith("nothing to commit"):
                log.warning("deploy not committed: %s", exc)
                runtime.toast(f"Deploy not committed: {exc}", "warning", admins=True)

    async def reload_from_disk(by: str, note: str) -> dict[str, Any]:
        """The project's files changed under Wirefly (a git pull): run them, and tell every editor."""
        async with deploying:
            subflows = await asyncio.to_thread(project.load_subflows)
            flows = await asyncio.to_thread(project.load_flows)
            if sync_types(registry, subflows):
                runtime.bus.emit({"t": "catalog"})
            res = await runtime.deploy(flows, subflows)
            await keep_in_history(by, note)
            dashboard = await asyncio.to_thread(project.load_dashboard)
            runtime.bus.emit({"t": "dashboard", "data": dashboard})
            return {"rev": runtime.rev, "errors": res.errors}

    async def keep_in_history(by: str, note: str = "") -> None:
        try:
            await asyncio.to_thread(history.record, current_flows().model_dump(mode="json"), by, runtime.rev, note)
        except OSError as exc:  # the deploy is done: a full disk must not turn it into an error
            log.warning("deploy history not kept: %s", exc)

    # the same lock as the editor's deploy: an AI change reads what is deployed and applies it in one go
    ai = AiWorkspace(current=current_flows, apply=lambda data: deploy_locked(data, "AI"), bus=runtime.bus, lock=deploying)
    app.state.ai = ai

    # the MCP server, at /mcp: an AI client builds and runs flows in its own tabs through the workspace
    from mcp.server.transport_security import TransportSecuritySettings

    from .ai.mcp_server import build_mcp

    mcp = build_mcp(ai, runtime, registry, current_flows, widgets)
    app.state.mcp = mcp
    mcp_http = mcp.streamable_http_app(
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        # like the REST API, any host may call it (a LAN server, a desktop app); WIREFLY_MCP_TOKEN guards it
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    mcp_endpoint = _McpEndpoint(mcp_http, os.environ.get("WIREFLY_MCP_TOKEN") or None)
    app.add_route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE"])  # exact: no redirect to /mcp/
    app.mount("/mcp", mcp_endpoint)

    @app.put("/api/flows")
    async def deploy(data: ApiFlows, request: Request, base: int | None = None) -> dict[str, Any]:
        """Deploy. `base`: the deploy the editor started from — refused (409) if another editor deployed since."""
        async with deploying:
            if base is not None and base != runtime.rev:
                raise HTTPException(409, f"the flows were deployed from another editor (rev {runtime.rev}, yours {base})")
            return await deploy_locked(data, (request.scope.get("wirefly.who") or {}).get("user") or "")

    # ---- Deploy history: the last deploys, to compare or deploy again -------------
    @app.get("/api/history")
    async def history_list() -> dict[str, Any]:
        return {"entries": await asyncio.to_thread(history.entries)}

    @app.get("/api/history/{entry_id}")
    async def history_get(entry_id: str) -> dict[str, Any]:
        found = await asyncio.to_thread(history.get, entry_id)
        if found is None:
            raise HTTPException(404, "no such deploy in the history")
        return found

    @app.post("/api/history/{entry_id}/restore")
    async def history_restore(entry_id: str, request: Request) -> dict[str, Any]:
        found = await asyncio.to_thread(history.get, entry_id)
        if found is None:
            raise HTTPException(404, "no such deploy in the history")
        try:
            data = ApiFlows.model_validate(found["flows"])
        except ValidationError as exc:
            raise HTTPException(422, f"this deploy can no longer be read: {exc.error_count()} problem(s)") from exc
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(found["meta"]["time"]))
        async with deploying:
            return await deploy_locked(data, (request.scope.get("wirefly.who") or {}).get("user") or "", f"restored the deploy of {when}")

    @app.post("/api/ai/undo/{change_id}")
    async def ai_undo(change_id: str) -> dict[str, int]:
        try:
            rev = await ai.undo(change_id)
        except KeyError as exc:
            raise HTTPException(404, f"no AI change {change_id!r} to undo (only the last 50 are kept)") from exc
        except AiConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"rev": rev}

    @app.post("/api/import/node-red")
    async def import_node_red(body: NodeRedImport) -> dict[str, Any]:
        """Convert a Node-RED export; the editor adds the result to the project (nothing is deployed)."""
        try:
            # in a thread: a big export takes a while, and the runtime must keep running meanwhile
            result = await asyncio.to_thread(convert_node_red, body.flows, set(body.taken))
            # what we return must be deployable as is
            ApiFlows.model_validate({"tabs": result["tabs"], "subflows": result["subflows"]})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return result

    @app.get("/api/dashboard")
    async def get_dashboard() -> dict[str, Any]:
        return project.load_dashboard()

    @app.put("/api/dashboard")
    async def put_dashboard(body: DashboardData) -> dict[str, Any]:
        data = body.model_dump()
        await asyncio.to_thread(project.save_dashboard, data)
        runtime.bus.emit({"t": "dashboard", "data": data})
        return {"ok": True}

    @app.post("/api/nodes/{node_id}/inject")
    async def inject(node_id: str) -> dict[str, Any]:
        if not runtime.inject(node_id):
            raise HTTPException(404, "node not running")
        return {"ok": True}

    def dashboard_may_use(request: Request, node_id: str) -> None:
        if role(request) != "admin" and node_id not in widget_ids():
            raise HTTPException(403, "this account has access to the dashboard only")

    @app.post("/api/widgets/{node_id}/state")
    async def widget_state(node_id: str, data: WidgetState, request: Request) -> dict[str, Any]:
        dashboard_may_use(request, node_id)
        if not await runtime.widget_set(node_id, data.topic, data.value):
            raise HTTPException(404, "node not running")
        return {"ok": True}

    @app.get("/api/widgets/{node_id}/image")
    async def widget_image(node_id: str, request: Request) -> Response:
        """The newest image of an Image node (ui-image): the widget's <img> reads it here."""
        dashboard_may_use(request, node_id)
        image = getattr(runtime.nodes.get(node_id), "image", None)
        if not (isinstance(image, tuple) and len(image) == 2 and isinstance(image[0], bytes)):
            raise HTTPException(404, "no image yet")
        # an SVG opened at this address must not run its scripts on Wirefly's origin
        headers = {"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"}
        return Response(image[0], media_type=image[1], headers=headers)

    @app.post("/api/widgets/{node_id}/file")
    async def widget_file(node_id: str, request: Request) -> dict[str, Any]:
        """A file for a File node (ui-file): the body is its content, X-Filename its name (percent-encoded)."""
        dashboard_may_use(request, node_id)
        node = runtime.nodes.get(node_id)
        if not isinstance(node, UiFile):
            raise HTTPException(404, "no File node running here")
        name = file_name(unquote(request.headers.get("x-filename", "")))
        media_type = request.headers.get("content-type", "") or "application/octet-stream"
        if not node.takes(name, media_type):
            raise HTTPException(415, f"not an accepted file ({node.config.accept})")
        try:
            content = await read_body(request, node.max_bytes)
        except BodyTooLarge:
            raise HTTPException(413, f"larger than {node.config.max_mb} MB") from None
        if runtime.nodes.get(node_id) is not node:
            raise HTTPException(409, "the flow was deployed meanwhile: send the file again")
        try:
            await node.on_file(name, media_type, content)
        except Exception as exc:
            runtime.report_error(node, exc, None)
            raise HTTPException(500, "the flow could not take the file") from exc
        return {"ok": True}

    @app.post("/api/widgets/{node_id}")
    async def widget(node_id: str, data: WidgetInput, request: Request) -> dict[str, Any]:
        dashboard_may_use(request, node_id)
        if not await runtime.widget_input(node_id, data.value):
            raise HTTPException(404, "node not running")
        return {"ok": True}

    @app.websocket("/api/ws")
    async def ws(socket: WebSocket) -> None:
        if not same_origin(socket.headers):
            await socket.close(code=4403)
            return
        await socket.accept()
        queue = runtime.bus.subscribe()
        admin = role(socket) == "admin"
        who = socket.scope.get("wirefly.who") or {}

        def revoked() -> int | None:
            """The close code once the account behind this connection lost it (4401) or changed role (4403).

            Checked before each frame and every LIVE_RECHECK seconds: a removed or demoted account, an ended
            session or a password changed elsewhere stop the stream at once, not at the next reconnect.
            """
            if not auth_service.enabled or who.get("local") or who.get("user") is None:
                return None
            now = identify(auth_service, socket.scope)
            if now["user"] != who["user"] or auth_service.store.users.get(now["user"], {}).get("must_change"):
                return 4401
            return 4403 if now["role"] != who["role"] else None

        def shown(event: dict[str, Any]) -> dict[str, Any] | None:
            return event if admin else visible_to_dashboard(event, widget_ids())

        try:
            first = shown(runtime.snapshot())
            if first is not None:
                await socket.send_text(event_json(first))
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), LIVE_RECHECK)
                except TimeoutError:
                    event = None
                code = revoked()
                if code is not None:
                    await socket.close(code=code)
                    return
                if event is None:
                    continue
                batch = [event]
                # coalesce bursts into one frame
                while not queue.empty() and len(batch) < 200:
                    batch.append(queue.get_nowait())
                frame = shown({"t": "batch", "events": batch})
                if frame is not None:
                    await socket.send_text(event_json(frame))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            runtime.bus.unsubscribe(queue)

    # ---- Node Studio -------------------------------------------------------
    def studio_call(fn, *args):  # noqa: ANN001, ANN202
        try:
            return fn(*args)
        except StudioError as exc:
            raise HTTPException(400, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, f"no node file {exc}") from exc

    # ---- HTML widgets ------------------------------------------------------
    def widget_call(fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(*args)
        except WidgetNotFound as exc:
            raise HTTPException(404, f"no widget {exc.args[0]!r}") from exc
        except WidgetError as exc:
            raise HTTPException(400, str(exc)) from exc

    def widget_changed(*names: str) -> None:
        for name in names:
            runtime.bus.emit({"t": "widget-file", "name": name})

    @app.get("/api/html-widgets")
    async def html_widgets() -> list[dict[str, Any]]:
        return [asdict(i) for i in widgets.list()]

    @app.get("/api/html-widgets/{name:path}")
    async def html_widget(name: str) -> dict[str, Any]:
        html = widget_call(widgets.read, name)
        return {"name": name, "html": html, "owner": owner_of(html), "pack": name.rpartition("/")[0] or None}

    @app.put("/api/html-widgets/{name}")
    async def html_widget_save(name: str, data: WidgetBody) -> dict[str, Any]:
        info = await asyncio.to_thread(widget_call, widgets.write, name, data.html)
        widget_changed(name)
        return asdict(info)

    @app.delete("/api/html-widgets/{name}")
    async def html_widget_delete(name: str) -> dict[str, Any]:
        widget_call(widgets.delete, name)
        widget_changed(name)
        return {"ok": True}

    @app.post("/api/html-widgets/{name}/rename")
    async def html_widget_rename(name: str, data: WidgetRename) -> dict[str, Any]:
        info = widget_call(widgets.rename, name, data.to)
        widget_changed(name, data.to)
        return asdict(info)

    @app.get("/api/studio/widget-templates")
    async def studio_widget_templates() -> list[dict[str, str]]:
        return [{k: t[k] for k in ("id", "label", "description")} for t in studio_templates.WIDGET_TEMPLATES]

    @app.post("/api/studio/widgets")
    async def studio_widget_create(data: WidgetNew) -> dict[str, Any]:
        try:
            html = studio_templates.render_widget(data.template)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if widget_call(widgets.exists, data.name):
            raise HTTPException(409, f"widgets/{data.name}.html already exists")
        info = await asyncio.to_thread(widget_call, widgets.write, data.name, html)
        widget_changed(data.name)
        return asdict(info)

    @app.get("/api/studio/templates")
    async def studio_list_templates() -> list[dict[str, str]]:
        return [{k: t[k] for k in ("id", "label", "description")} for t in studio_templates.TEMPLATES]

    @app.get("/api/studio/nodes")
    async def studio_list() -> list[dict[str, Any]]:
        return studio.list()

    @app.post("/api/studio/nodes")
    async def studio_create(data: StudioNew) -> dict[str, Any]:
        path = studio_call(studio.path, data.name)
        if path.exists():
            raise HTTPException(409, f"nodes/{data.name}.py already exists")
        code = studio_templates.render(data.template, data.name)
        report = await studio.save(data.name, code)
        return {"name": data.name, "code": code, "report": report}

    @app.get("/api/studio/nodes/{name}")
    async def studio_get(name: str) -> dict[str, Any]:
        code = studio_call(studio.read, name)
        return {"name": name, "code": code, "cases": studio.load_cases(name)}

    @app.put("/api/studio/nodes/{name}")
    async def studio_save(name: str, data: StudioCode) -> dict[str, Any]:
        studio_call(studio.path, name)
        return await studio.save(name, data.code)

    @app.delete("/api/studio/nodes/{name}")
    async def studio_delete(name: str) -> dict[str, Any]:
        studio_call(studio.path, name)
        studio.delete(name)
        return {"ok": True}

    @app.post("/api/studio/nodes/{name}/validate")
    async def studio_validate(name: str, data: StudioCode) -> dict[str, Any]:
        studio_call(studio.path, name)
        return await studio.validate(name, data.code)

    @app.post("/api/studio/nodes/{name}/run")
    async def studio_run(name: str, data: StudioRun) -> dict[str, Any]:
        studio_call(studio.path, name)
        return await studio.run(name, data.code, data.type, data.config, data.steps, data.timeout)

    @app.put("/api/studio/nodes/{name}/cases")
    async def studio_save_cases(name: str, data: StudioCases) -> dict[str, Any]:
        target = studio_call(studio.save_cases, name, data.cases)
        return {"ok": True, "pytest": str(target.relative_to(project_dir)) if target else None}

    @app.post("/api/studio/nodes/{name}/cases/run")
    async def studio_run_cases(name: str, data: StudioCode) -> list[dict[str, Any]]:
        studio_call(studio.path, name)
        return await studio.run_cases(name, data.code)

    @app.get("/api/studio/nodes/{name}/export")
    async def studio_export(name: str) -> Response:
        blob = studio_call(studio.export_plugin, name)
        return Response(
            blob,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="wirefly-{name.replace("_", "-")}.zip"'},
        )

    # ---- Manage palette: install nodes from a file or git, packs ----------
    class TestImports:
        """The running project for the palette's import of a pack's test flows (palette/tests.py)."""

        def flows(self) -> list[FlowDef]:
            return runtime.flows

        async def apply(self, change: Any) -> tuple[dict[str, Any], Any]:
            async with deploying:  # the editor's deploy lock: nobody deploys in between
                dashboard = await asyncio.to_thread(project.load_dashboard)
                flows, dashboard, result = change(runtime.flows, dashboard)
                res = await runtime.deploy(flows, runtime.subflows)
                await asyncio.to_thread(project.save_flows, flows, runtime.subflows)
                await asyncio.to_thread(project.save_dashboard, dashboard)
            runtime.bus.emit({"t": "dashboard", "data": dashboard})
            return {"rev": runtime.rev, "errors": res.errors}, result

    palette_register(app, studio, registry, redeploy, TestImports(), updates)

    # ---- Notifications: the devices subscribed to push --------------------------
    # under /api/account: every account, a dashboard one too, subscribes its own phone
    def _who(request: Request) -> tuple[str | None, bool]:
        who = request.scope.get("wirefly.who") or {}
        return who.get("user"), (who.get("role") or "admin") == "admin"

    def _mine(request: Request, device_id: str) -> Any:
        user, admin = _who(request)
        d = push_service(runtime).find(device_id)
        if d is None or not (admin or d.user == user):
            raise HTTPException(404, "no such device")
        return d

    @app.get("/api/account/push")
    async def push_devices(request: Request) -> dict[str, Any]:
        user, admin = _who(request)
        return {"devices": [d.public() for d in push_service(runtime).devices if admin or d.user == user]}

    @app.get("/api/account/push/sent")
    async def push_sent(request: Request) -> dict[str, Any]:
        """The notifications sent to this account's devices (an admin, or no sign-in: all of them)."""
        user, admin = _who(request)
        return {"notifications": push_service(runtime).sent_to(user, admin)}

    @app.post("/api/account/push/answer")
    async def push_answer(body: PushAnswer, request: Request) -> dict[str, Any]:
        """A tap on a notification's button, sent by the service worker with the notification's token."""
        user, _ = _who(request)
        try:
            record, answer = push_service(runtime).answer(body.id, body.token, body.action, user, body.endpoint)
        except (KeyError, IndexError) as exc:
            raise HTTPException(404, "no such notification or button") from exc
        node = runtime.nodes.get(record.get("node", ""))
        handler = getattr(node, "on_answer", None)
        if handler is not None:
            await handler(record, answer)
        runtime.bus.emit({"t": "notified", "id": record["id"]})
        return {"ok": True, "delivered": handler is not None}

    @app.post("/api/account/push/key")
    async def push_key() -> dict[str, Any]:
        """The project's public key, for a browser to subscribe with (made the first time)."""
        return {"key": push_service(runtime).public_key()}

    @app.post("/api/account/push")
    async def push_subscribe(sub: PushSubscription, request: Request) -> dict[str, Any]:
        user, _ = _who(request)
        try:
            d = push_service(runtime).subscribe(sub.endpoint, sub.keys.p256dh, sub.keys.auth, sub.name, user)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return d.public()

    @app.delete("/api/account/push/{device_id}")
    async def push_unsubscribe(device_id: str, request: Request) -> dict[str, Any]:
        push_service(runtime).remove(_mine(request, device_id).id)
        return {"ok": True}

    @app.post("/api/account/push/{device_id}/test")
    async def push_test(device_id: str, request: Request) -> dict[str, Any]:
        d = _mine(request, device_id)
        sent = await push_service(runtime).send(
            {"title": "Wirefly", "body": "Notifications work on this device.", "url": "/", "tag": "wirefly-test"}, [d]
        )
        if not sent.sent:
            raise HTTPException(502, "the device's push service did not take it" + (": it has unsubscribed" if sent.removed else ""))
        return {"ok": True}

    # ---- Settings: the project's (wirefly.yaml) ------------------------------
    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return read_settings(project.settings()).model_dump()

    @app.put("/api/settings")
    async def put_settings(change: dict[str, Any] = Body(...)) -> dict[str, Any]:
        try:
            settings, stored = merge_settings(project.settings(), change)
        except ValidationError as exc:
            raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
        await asyncio.to_thread(project.save_settings, stored)
        updates.reschedule()
        data = settings.model_dump()
        runtime.bus.emit({"t": "settings", "data": data})
        return data

    # ---- Backup: the whole project in a zip, and its restoration at the next start ----
    @app.get("/api/backup")
    async def backup_state() -> dict[str, Any]:
        newest = next(iter(backup.automatic(project_dir)), None)
        waiting = backup.staged(project_dir)
        return {
            "last": {"name": newest.name, "time": newest.stat().st_mtime, "size": newest.stat().st_size} if newest else None,
            "passphrase": bool(os.environ.get(backup.PASSPHRASE_ENV)),
            "waiting": waiting and {"created": waiting["created"], "private": waiting["private"]},
        }

    @app.post("/api/backup")
    async def backup_download(body: BackupIn) -> FileResponse:
        target = backup.temporary()
        try:
            runtime.contexts.flush()  # what the nodes keep, as it is now
            await asyncio.to_thread(backup.create, project_dir, target, body.passphrase)
        except (ValueError, OSError) as exc:
            target.unlink(missing_ok=True)
            raise HTTPException(422 if isinstance(exc, ValueError) else 500, str(exc)) from exc
        return FileResponse(target, media_type="application/zip", filename=backup.file_name(), background=BackgroundTask(target.unlink, missing_ok=True))

    restoring = asyncio.Lock()

    @app.post("/api/backup/restore")
    async def backup_restore(request: Request) -> dict[str, Any]:
        """Check a backup and keep it for the next start. The body: a line of JSON (RestoreIn), then the zip. Not a
        header nor the URL for the passphrase: reverse proxies write them in their logs."""
        target = backup.temporary()
        try:
            size, head, asked = 0, b"", None
            with target.open("wb") as f:
                async for chunk in request.stream():
                    if asked is None:
                        head += chunk
                        line, found, chunk = head.partition(b"\n")
                        if len(line) > 10_000 or not found:
                            if len(head) > 10_000:
                                break
                            continue
                        asked = RestoreIn.model_validate_json(line)
                    size += len(chunk)
                    if size > backup.MAX_SIZE:
                        raise HTTPException(413, "the backup is too large")
                    await asyncio.to_thread(f.write, chunk)
            if asked is None:
                raise backup.BackupError("a line of JSON is expected before the zip")
            async with restoring:
                plan = await asyncio.to_thread(backup.stage, project_dir, target, asked.passphrase, asked.without_private)
        except ValidationError:  # its text would repeat the passphrase
            raise HTTPException(422, "the line of JSON before the zip is not the expected one") from None
        except (ValueError, OSError) as exc:
            raise HTTPException(422 if isinstance(exc, ValueError) else 500, str(exc)) from exc
        finally:
            target.unlink(missing_ok=True)
        return {"created": plan["created"], "private": plan["private"]}

    @app.delete("/api/backup/restore")
    async def backup_restore_cancel() -> dict[str, bool]:
        async with restoring:
            await asyncio.to_thread(backup.cancel, project_dir)
        return {"ok": True}

    # ---- Context: what the nodes keep (global, per flow, per node) ----------
    def context_of(scope: str, id: str, *, read: bool = False) -> Context:
        """The context of a deployed flow or node; `read`: an empty stand-in when it has none yet (a read
        creates nothing)."""
        stores = runtime.contexts
        if scope == "global":
            return stores.global_
        if scope == "flow" and id in runtime.scope_tabs:
            return stores.flows.get(id) or Context() if read else stores.flow(id)
        if scope == "node" and id in runtime.defs:
            return stores.nodes.get(id) or Context() if read else stores.node(id)
        if scope not in SCOPES:
            raise HTTPException(404, f"no context scope {scope!r}: {', '.join(SCOPES)}")
        raise HTTPException(404, f"no deployed {scope} {id!r}")

    def check_key(key: str) -> str:
        if not key or len(key) > MAX_CONTEXT_KEY:
            raise HTTPException(422, f"a context key is 1 to {MAX_CONTEXT_KEY} characters")
        return key

    @app.get("/api/context/{scope}")
    async def get_context(scope: str, id: str = "") -> dict[str, Any]:
        return {"scope": scope, "id": id, "values": context_rows(context_of(scope, id, read=True))}

    @app.put("/api/context/{scope}")
    async def put_context(scope: str, key: str, id: str = "", body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        ctx = context_of(scope, id)
        if "value" not in body:
            raise HTTPException(422, 'the body is {"value": ...}')
        if not storable(body["value"]):
            raise HTTPException(422, "the value must be JSON (no NaN or Infinity)")
        ctx.set(check_key(key), body["value"])
        return {"scope": scope, "id": id, "values": context_rows(ctx)}

    @app.delete("/api/context/{scope}")
    async def delete_context(scope: str, id: str = "", key: str | None = None) -> dict[str, Any]:
        """One key, or (no key) every key of the context."""
        ctx = context_of(scope, id)
        if key is None:
            ctx.clear()
        else:
            ctx.delete(key)
        return {"scope": scope, "id": id, "values": context_rows(ctx)}

    # ---- Tests: Assert nodes, started by the Injects marked Test input ------
    def tests_tab(tab: str | None) -> str | None:
        if tab is not None and tab not in {f.id for f in runtime.flows}:
            raise HTTPException(404, f"no flow tab {tab!r}")
        return tab

    def tests_out(report: dict[str, Any]) -> dict[str, Any]:
        # row by row: sanitize() would cut the list of results at its item limit (a big test project has more)
        return {**sanitize({k: v for k, v in report.items() if k != "results"}), "results": [sanitize(r) for r in report["results"]]}

    @app.get("/api/tests")
    async def get_tests(tab: str | None = None) -> dict[str, Any]:
        return tests_out(tests_of(runtime).report(tests_tab(tab)))

    @app.post("/api/tests/run")
    async def run_tests(body: RunTests | None = Body(None)) -> dict[str, Any]:
        return tests_out(await tests_of(runtime).run(tests_tab(body.tab if body else None), fresh=bool(body and body.fresh)))

    # ---- Version control: the project in git ---------------------------------
    def git_call(fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return fn(project_dir, *args)
        except vcs.GitError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    def who(request: Request) -> str:
        return (request.scope.get("wirefly.who") or {}).get("user") or ""

    @app.get("/api/git")
    async def git_status() -> dict[str, Any]:
        st = await asyncio.to_thread(git_call, vcs.status)
        st["log"] = await asyncio.to_thread(git_call, vcs.log) if st.get("repository") else []
        return st

    @app.post("/api/git/init")
    async def git_init() -> dict[str, Any]:
        return await asyncio.to_thread(git_call, vcs.init)

    @app.post("/api/git/commit")
    async def git_commit(request: Request, body: GitCommit) -> dict[str, Any]:
        return await asyncio.to_thread(git_call, vcs.commit, body.message, who(request))

    @app.put("/api/git/remote")
    async def git_remote(body: GitRemote) -> dict[str, Any]:
        return await asyncio.to_thread(git_call, vcs.set_remote, body.url)

    @app.post("/api/git/ssh-key")
    async def git_ssh_key() -> dict[str, Any]:
        return await asyncio.to_thread(git_call, vcs.ssh_key)

    @app.post("/api/git/push")
    async def git_push() -> dict[str, Any]:
        return await asyncio.to_thread(git_call, vcs.push)

    def read_flows(folder: Path) -> ApiFlows:
        """The flows in a folder's files, without the secrets, which git never holds."""
        p = Project(folder, registry)
        try:
            return flows_to_api(p.load_flows(secrets=False), p.load_subflows(secrets=False))
        except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError, OSError) as exc:
            raise vcs.GitError(f"the flow files cannot be read: {exc}", 422) from exc

    def flows_at(root: Path, rev: str) -> ApiFlows:
        with tempfile.TemporaryDirectory() as tmp:
            vcs.export(root, rev, Path(tmp))
            return read_flows(Path(tmp))

    @app.get("/api/git/diff")
    async def git_diff() -> dict[str, Any]:
        """What a commit would hold: the flows of the last commit, and those of the files now."""

        def compare(root: Path) -> dict[str, Any]:
            st = vcs.status(root)
            if not st["repository"]:
                raise vcs.GitError("the project is not in a git repository yet")
            before = flows_at(root, "HEAD") if st["commits"] else ApiFlows(tabs=[])
            return {"from": before, "to": read_flows(root), "files": st["changes"]}

        return await asyncio.to_thread(git_call, compare)

    @app.post("/api/git/incoming")
    async def git_incoming() -> dict[str, Any]:
        """What a pull would bring: the remote's commits are fetched, and nothing of the project changes."""

        def compare(root: Path) -> dict[str, Any]:
            st, base, theirs = vcs.fetch(root)
            return {
                "from": flows_at(root, base),
                "to": flows_at(root, theirs),
                "files": vcs.files_between(root, base, theirs),
                "ahead": st["ahead"],
                "behind": st["behind"],
            }

        return await asyncio.to_thread(git_call, compare)

    @app.post("/api/git/pull")
    async def git_pull(request: Request) -> dict[str, Any]:
        before = await asyncio.to_thread(git_call, vcs.log, 1)
        st = await asyncio.to_thread(git_call, vcs.pull)
        after = await asyncio.to_thread(git_call, vcs.log, 1)
        if before != after:  # new commits: run what they hold
            st["deploy"] = await reload_from_disk(who(request), f"pulled {after[0]['short']} from git")
        return st

    # ---- Record and replay ---------------------------------------------------
    recorder = runtime.recorder = Recorder(runtime)

    @contextlib.contextmanager
    def recording_errors() -> Iterator[None]:
        try:
            yield
        except KeyError as exc:
            raise HTTPException(404, "no such recording or message") from exc
        except RecordError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/recordings")
    async def get_recordings() -> dict[str, Any]:
        return {**recorder.state(), "recordings": await asyncio.to_thread(recorder.list)}

    @app.post("/api/recordings")
    async def start_recording(body: StartRecording) -> dict[str, Any]:
        with recording_errors():
            recorder.start(body.nodes)
        return recorder.state()

    @app.post("/api/recordings/stop")
    async def stop_recording() -> dict[str, Any]:
        """`id`: the recording kept, null when no message came."""
        with recording_errors():
            return {"id": await recorder.stop()}

    @app.get("/api/recordings/{rid}")
    async def get_recording(rid: str) -> dict[str, Any]:
        with recording_errors():
            about, messages = await asyncio.to_thread(recorder.load, rid)
            return {**about, "messages": [{**m, "msg": sanitize(decode(m["msg"]))} for m in messages]}

    @app.delete("/api/recordings/{rid}")
    async def delete_recording(rid: str) -> dict[str, Any]:
        with recording_errors():
            recorder.delete(rid)
        return {"ok": True}

    @app.post("/api/recordings/{rid}/replay")
    async def start_replay(rid: str, body: StartReplay) -> dict[str, Any]:
        with recording_errors():
            return recorder.start_replay(rid, body.index, body.pace, body.hold).report()

    @app.post("/api/recordings/{rid}/test")
    async def test_from_recording(rid: str, body: MakeTest) -> dict[str, Any]:
        """A tab for the editor: nothing is deployed."""
        with recording_errors():
            _, messages = await asyncio.to_thread(recorder.load, rid)
            if not 0 <= body.index < len(messages):
                raise KeyError(body.index)
            return await make_test(runtime, messages[body.index]["node"], messages[body.index])

    @app.get("/api/replay")
    async def get_replay() -> dict[str, Any] | None:
        return recorder.replay.report() if recorder.replay else None

    @app.post("/api/replay/stop")
    async def stop_replay() -> dict[str, Any] | None:
        if recorder.replay:
            await recorder.replay.stop()
        return await get_replay()

    # ---- Health: errors and last message of each node -------------------------
    @app.get("/api/node-health")
    async def node_health() -> dict[str, Any]:
        return runtime.health.report()

    @app.post("/api/node-health/clear")
    async def clear_errors() -> dict[str, Any]:
        """Forget the errors listed; what fails again comes back."""
        runtime.health.errors.clear()
        return runtime.health.report()

    # ---- Profiling: how long each node takes ----------------------------------
    @app.get("/api/profile")
    async def get_profile() -> dict[str, Any]:
        return runtime.profiler.report()

    @app.post("/api/profile/{action}")
    async def set_profile(action: Literal["start", "stop"]) -> dict[str, Any]:
        """`start` begins again from zero."""
        (runtime.profiler.start if action == "start" else runtime.profiler.stop)()
        return runtime.profiler.report()

    # ---- Debugger: breakpoints and the messages they hold --------------------
    @app.get("/api/debugger")
    async def debugger_state() -> dict[str, Any]:
        return runtime.debugger.report()

    @app.put("/api/debugger/breakpoints/{node_id}")
    async def set_breakpoint(node_id: str, body: Breakpoint) -> dict[str, Any]:
        if body.on and node_id not in runtime.defs:
            raise HTTPException(404, f"no deployed node {node_id!r}: deploy it first")
        runtime.debugger.set_breakpoint(node_id, body.on)
        return runtime.debugger.report()

    @app.delete("/api/debugger/breakpoints")
    async def clear_breakpoints() -> dict[str, Any]:
        """Every breakpoint removed; what they held goes on."""
        runtime.debugger.clear()
        return runtime.debugger.report()

    @app.post("/api/debugger/held/{held_id}/continue")
    async def continue_held(held_id: int, body: ContinueHeld | None = Body(None)) -> dict[str, Any]:
        try:
            runtime.debugger.release(held_id, body.msg if body else None, step=bool(body and body.step))
        except KeyError as exc:
            raise HTTPException(404, "this message is no longer held") from exc
        return runtime.debugger.report()

    @app.post("/api/debugger/held/{held_id}/drop")
    async def drop_held(held_id: int) -> dict[str, Any]:
        try:
            runtime.debugger.drop(held_id)
        except KeyError as exc:
            raise HTTPException(404, "this message is no longer held") from exc
        return runtime.debugger.report()

    @app.post("/api/debugger/continue")
    async def continue_all() -> dict[str, Any]:
        runtime.debugger.release_all()
        return runtime.debugger.report()

    # ---- Flow templates: ready-made tabs to start from, and the example flows of the installed packs ----
    def pack_examples() -> dict[str, tuple[str, Path]]:
        """`<pack>.<file stem>` → (pack, example file), for every installed pack's `[examples] flows`."""
        found = {}
        for pack in studio.pack_names():
            try:
                examples = studio.pack_manifest(pack).examples
            except ValueError:
                continue
            for rel in examples.flows if examples else []:
                found[f"{pack}.{Path(rel).stem}"] = (pack, studio.pack_path(pack) / rel)
        return found

    def pack_example(tid: str, pack: str, path: Path) -> dict[str, Any] | None:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            flow, subflows = read_flow_file(project, data, path.stem, path.parent)
        except (OSError, yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError) as exc:
            log.warning("example flow %s of pack %s unreadable: %s", path.name, pack, exc)
            return None
        return flow_template(flow, subflows, registry, tid, [pack, "example"])

    def list_templates() -> list[dict[str, Any]]:
        rows = flowtemplates.listing(registry)
        for tid, (pack, path) in pack_examples().items():
            if (t := pack_example(tid, pack, path)) is not None:
                rows.append({k: v for k, v in t.items() if k not in ("tab", "subflows")})
        return sorted(rows, key=lambda r: (bool(r["missing"]), r["title"].lower()))

    def get_template(tid: str) -> dict[str, Any] | None:
        if (found := pack_examples().get(tid)) is not None:
            return pack_example(tid, *found)
        return flowtemplates.get(tid, registry)

    @app.get("/api/flow-templates")
    async def list_flow_templates() -> dict[str, Any]:
        return {"templates": await asyncio.to_thread(list_templates)}

    @app.get("/api/flow-templates/{tid}")
    async def get_flow_template(tid: str) -> dict[str, Any]:
        found = await asyncio.to_thread(get_template, tid)
        if found is None:
            raise HTTPException(404, f"no flow template {tid!r}")
        return found

    @app.post("/api/export/wirefly")
    async def export_wirefly(body: WireflyExport) -> dict[str, Any]:
        """A tab (deployed or not) or a subflow as a Wirefly flow file, with every subflow it uses: code inline,
        passwords left out."""
        data = ApiFlows(tabs=[body.tab] if body.tab else [], subflows=body.subflows)
        subflows = api_to_subflows(data, registry)
        if body.subflow:
            name = next((sf.label for sf in subflows if sf.id == body.subflow), None)
            if name is None:
                raise HTTPException(404, f"no subflow {body.subflow!r}")
            flow = None
        elif body.tab:
            flow, name = api_to_flows(data, registry)[0], body.tab.label
        else:
            raise HTTPException(422, "nothing to export: give a tab or a subflow")
        text = await asyncio.to_thread(project.export_flow, flow, subflows, body.subflow)
        return {"filename": f"{re.sub(r'[^A-Za-z0-9_-]+', '-', name).strip('-').lower() or 'flow'}.yaml", "text": text}

    @app.post("/api/import/wirefly")
    async def import_wirefly(body: WireflyImport) -> dict[str, Any]:
        """A Wirefly flow file (a tab's YAML, as in a project's flows/ or a pack's examples/), as a template."""
        try:
            data = yaml.safe_load(body.text)
            # `$file` references cannot be read from a paste: they come in empty
            flow, subflows = read_flow_file(project, data, "imported", Path("/nonexistent"))
            found = flow_template(flow, subflows, registry, flow.id if flow else "imported", [])
            if found["tab"]:
                ApiTab.model_validate({"id": "imported", "label": found["title"], **found["tab"]})
            for sf in found["subflows"]:
                ApiSubflow.model_validate({**sf, **sf["graph"]})
        except yaml.YAMLError as exc:
            raise HTTPException(422, f"not YAML or JSON: {exc}") from exc
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise HTTPException(422, f"not a Wirefly flow file: {exc}") from exc
        return found

    # ---- endpoints created by "WebSocket" nodes in server mode --------------
    @app.websocket("/{path:path}")
    async def ws_nodes(socket: WebSocket, path: str) -> None:
        table = runtime.services.get("ws")
        node = table.match(path) if table else None
        if node is None:
            await socket.close(code=4404)
            return
        await node.handle(socket)

    # ---- the editor/dashboard UI -------------------------------------------
    # ---- sign-in: its routes come before the UI's mount at "/", which would catch them; the gate is the
    # outermost layer (before HTTP-in endpoints and WebSocket routes)
    auth_register(app, auth_service)

    if ui_dir and (ui_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=ui_dir, html=True), name="ui")

    app.add_middleware(AuthGate, auth=auth_service, mcp_token=os.environ.get("WIREFLY_MCP_TOKEN") or None)
    app.state.auth = auth_service
    return app
