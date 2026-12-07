"""Fuzzing the HTTP API: whatever a client sends, the server answers 2xx or 4xx — never 500 —
and never writes outside the project folder."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from wirefly.registry import default_registry
from wirefly.server import create_app

EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "20")) * 3
# node types that are safe to start with random configs (no files, no user code, no network)
SAFE_TYPES = ["inject", "debug", "comment", "switch", "change", "range", "delay", "filter", "template",
              "ui-text", "ui-gauge", "ui-switch", "catch", "status", "no-such-type"]

ids = st.text(min_size=0, max_size=12) | st.sampled_from(["n1", "n2", "../x", "a/b", "..", "", "x.y", "ok_1", "é"])
json_any = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20),
    lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=6), c, max_size=3),
    max_leaves=8,
)
nodes = st.fixed_dictionaries(
    {"id": ids, "type": st.sampled_from(SAFE_TYPES)},
    optional={"x": st.floats() | st.integers(), "y": st.floats(), "config": st.dictionaries(st.text(max_size=10), json_any, max_size=4)},
)
edges = st.fixed_dictionaries(
    {"source": ids, "target": ids},
    optional={"output": st.integers(min_value=-5, max_value=10**12)},
)
tabs = st.fixed_dictionaries(
    {"id": ids, "label": st.text(max_size=20)},
    optional={"nodes": st.lists(nodes, max_size=4), "edges": st.lists(edges, max_size=4)},
)
bodies = st.fixed_dictionaries({"tabs": st.lists(tabs, max_size=3)}) | json_any


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("fuzzproj")
    project = root / "project"
    with TestClient(create_app(project, registry=default_registry())) as client:
        yield client, root, project


def raw(body) -> dict:
    """Send the body as-is, NaN/Infinity included: a hostile client can, and Python's parser accepts them."""
    return {"content": json.dumps(body), "headers": {"content-type": "application/json"}}


def files_outside(root: Path, project: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file() and project not in p.parents]


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(body=bodies)
def test_deploying_random_flows_never_crashes_the_server(env, body) -> None:
    client, root, project = env
    r = client.put("/api/flows", **raw(body))
    assert r.status_code < 500, r.text
    assert client.get("/api/flows").status_code == 200
    assert files_outside(root, project) == []


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(body=json_any | st.fixed_dictionaries({"pages": st.lists(st.text(max_size=70)), "layouts": json_any}))
def test_random_dashboard_layouts_never_crash(env, body) -> None:
    client, _, _ = env
    assert client.put("/api/dashboard", **raw(body)).status_code < 500
    assert client.get("/api/dashboard").status_code == 200


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(node=ids, value=json_any)
def test_random_widget_and_inject_calls_never_crash(env, node, value) -> None:
    client, _, _ = env
    assert client.post(f"/api/widgets/{quote(node, safe='')}", **raw({"value": value})).status_code < 500
    assert client.post(f"/api/nodes/{quote(node, safe='')}/inject").status_code < 500


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(name=ids, body=json_any)
def test_random_studio_calls_never_crash(env, name, body) -> None:
    client, root, project = env
    name = quote(name, safe="")  # a real client percent-encodes the path
    for method, path in [("get", f"/api/studio/nodes/{name}"), ("post", f"/api/studio/nodes/{name}/validate"),
                         ("put", f"/api/studio/nodes/{name}/cases"), ("delete", f"/api/studio/nodes/{name}")]:
        kwargs = {} if method in ("get", "delete") else raw(body)
        r = getattr(client, method)(path, **kwargs)
        assert r.status_code < 500, (method, path, r.text)
    assert files_outside(root, project) == []
