"""Tests for the Node Studio service (src/wirefly/studio/service.py).

Covers project files, validation and registration in a real default registry,
the event bus, test cases (YAML + generated pytest), plugin export and the
interaction with a real Runtime. Worker-backed calls run real subprocesses.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import keyword
import subprocess
import sys
import textwrap
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest

from wirefly.events import EventBus
from wirefly.node import Node
from wirefly.registry import Registry, default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.studio.service import MODULE_PREFIX, Studio, StudioError, check_name
from wirefly.testing import NodeHarness


def doubler(type_: str = "my-doubler", factor: int = 2, label: str = "My doubler") -> str:
    return textwrap.dedent(
        f'''
        from wirefly.node import Node

        class MyDoubler(Node):
            """Doubles the payload."""
            type = {type_!r}
            label = {label!r}

            async def on_message(self, msg, send):
                msg["payload"] = msg["payload"] * {factor}
                await send(msg)
        '''
    ).lstrip("\n")


CHECKED = textwrap.dedent(
    '''
    from wirefly.node import Node

    class Checked(Node):
        type = "checked"
        label = "Checked"

        async def on_message(self, msg, send):
            if msg["payload"] == "bad":
                raise ValueError("bad input")
            msg["payload"] = msg["payload"] * 2
            await send(msg)
    '''
).lstrip("\n")

ON_START_FAILS = textwrap.dedent(
    '''
    from wirefly.node import Node

    class Fragile(Node):
        type = "fragile"
        label = "Fragile"

        async def on_start(self):
            raise RuntimeError("nope")

        async def on_message(self, msg, send):
            await send(msg)
    '''
).lstrip("\n")

BROKEN = "def oops(:\n"


def debug_payloads(rt: Runtime) -> list[Any]:
    return [e["value"].get("payload") for e in rt.debug_log if e["kind"] == "debug"]


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def drain(queue) -> list[dict[str, Any]]:  # noqa: ANN001 - asyncio.Queue of events
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def registry() -> Registry:
    return default_registry()


@pytest.fixture
def studio(tmp_path: Path, registry: Registry, bus: EventBus) -> Studio:
    return Studio(tmp_path, registry, bus)


@pytest.fixture
def cleanup_modules():
    """Project nodes and exported plugin packages are imported under `wirefly_*` names; drop them after the test."""
    yield
    for key in [k for k in sys.modules if k.startswith("wirefly_") and not k.startswith("wirefly.")]:
        del sys.modules[key]


CASE = {
    "name": "doubles",
    "type": None,
    "config": {},
    "steps": [{"input": {"payload": 2}}],
    "expect": {"outputs": [{"output": 0, "msg": {"payload": 4}}], "errors": []},
}


# ------------------------------------------------------------ names


@pytest.mark.parametrize("name", ["Bad-Name", "1x", "", "_hidden", "has space", "../escape", "a/b", "UPPER", "x" * 42])
def test_invalid_names_are_refused(name: str) -> None:
    with pytest.raises(StudioError):
        check_name(name)


@pytest.mark.parametrize("name", ["a", "my_node", "node2", "x" * 41])
def test_valid_names_are_accepted(name: str) -> None:
    assert check_name(name) == name


def test_path_refuses_bad_names_before_touching_the_disk(studio: Studio, tmp_path: Path) -> None:
    with pytest.raises(StudioError):
        studio.path("Bad-Name")
    assert not (tmp_path / "nodes").exists()


async def test_save_refuses_bad_names_without_running_the_worker(studio: Studio, tmp_path: Path) -> None:
    with pytest.raises(StudioError):
        await studio.save("Bad-Name", doubler())
    assert not (tmp_path / "nodes").exists()


# ------------------------------------------------------- save & register


async def test_save_valid_node_writes_registers_and_notifies(
    studio: Studio, registry: Registry, bus: EventBus, tmp_path: Path
) -> None:
    events = bus.subscribe()
    code = doubler()
    report = await studio.save("my_doubler", code)

    assert report["ok"] is True
    assert report["problems"] == []
    assert (tmp_path / "nodes" / "my_doubler.py").read_text() == code
    assert registry.source("my-doubler") == "project"
    assert registry.get("my-doubler") is not None
    assert drain(events) == [{"t": "catalog"}]
    assert studio.list() == [
        {"name": "my_doubler", "types": ["my-doubler"], "ok": True, "problems": [], "cases": 0}
    ]


async def test_save_invalid_keeps_the_file_but_unregisters_the_previous_version(
    studio: Studio, registry: Registry, bus: EventBus, tmp_path: Path
) -> None:
    assert (await studio.save("my_doubler", doubler()))["ok"] is True
    events = bus.subscribe()

    report = await studio.save("my_doubler", BROKEN)

    assert report["ok"] is False
    assert report["problems"][0]["kind"] == "error"
    assert report["problems"][0]["line"] == 1
    assert (tmp_path / "nodes" / "my_doubler.py").read_text() == BROKEN  # work is never lost
    assert registry.get("my-doubler") is None
    assert registry.source("my-doubler") is None
    assert drain(events) == [{"t": "catalog"}]
    [row] = studio.list()
    assert row["ok"] is False and row["types"] == []


async def test_type_clash_with_a_builtin_is_refused_but_the_file_is_kept(
    studio: Studio, registry: Registry, tmp_path: Path
) -> None:
    builtin_inject = registry.get("inject")
    report = await studio.save("shadow", doubler(type_="inject"))

    assert report["ok"] is False
    assert any("already used by a builtin node" in p["message"] for p in report["problems"])
    assert (tmp_path / "nodes" / "shadow.py").exists()
    assert registry.get("inject") is builtin_inject
    assert registry.source("inject") == "builtin"


async def test_type_clash_with_a_plugin_is_refused(studio: Studio, registry: Registry) -> None:
    class PluginThing(Node):
        type = "plugin-thing"
        label = "Plugin thing"

    registry.register(PluginThing, "plugin")
    report = await studio.save("thing", doubler(type_="plugin-thing"))

    assert report["ok"] is False
    assert any("already used by a plugin node" in p["message"] for p in report["problems"])
    assert registry.source("plugin-thing") == "plugin"


async def test_type_clash_with_another_project_file_is_refused(studio: Studio, registry: Registry) -> None:
    assert (await studio.save("a", doubler(type_="shared-type")))["ok"] is True
    report = await studio.save("b", doubler(type_="shared-type"))

    assert report["ok"] is False
    assert any("already defined in nodes/a.py" in p["message"] for p in report["problems"])
    assert registry.get("shared-type").__module__ == f"{MODULE_PREFIX}.a"  # a keeps its type
    rows = {r["name"]: r["ok"] for r in studio.list()}
    assert rows == {"a": True, "b": False}


async def test_hot_reload_replaces_the_registered_class(studio: Studio, registry: Registry) -> None:
    assert (await studio.save("my_doubler", doubler(factor=2, label="v1")))["ok"] is True
    old = registry.get("my-doubler")

    report = await studio.save("my_doubler", doubler(factor=3, label="v2"))

    new = registry.get("my-doubler")
    assert report["ok"] is True
    assert new is not None and new is not old
    assert new.label == "v2"
    assert registry.source("my-doubler") == "project"
    # the new class is the one that behaves: its code multiplies by 3 now
    h = NodeHarness(new, {})
    await h.input({"payload": 2})
    assert [msg for _, msg in h.sent] == [{"payload": 6}]


async def test_hot_reload_with_a_new_type_moves_the_registration(studio: Studio, registry: Registry) -> None:
    assert (await studio.save("my_doubler", doubler(type_="old-name")))["ok"] is True
    assert (await studio.save("my_doubler", doubler(type_="new-name")))["ok"] is True

    assert registry.get("old-name") is None
    assert registry.get("new-name") is not None
    assert studio.list()[0]["types"] == ["new-name"]


async def test_saving_the_same_file_again_is_not_a_clash(studio: Studio) -> None:
    assert (await studio.save("my_doubler", doubler()))["ok"] is True
    assert (await studio.save("my_doubler", doubler(factor=5)))["ok"] is True


async def test_delete_removes_files_cases_generated_pytest_and_registration(
    studio: Studio, registry: Registry, bus: EventBus, tmp_path: Path, cleanup_modules
) -> None:
    assert (await studio.save("my_doubler", doubler()))["ok"] is True
    studio.save_cases("my_doubler", [CASE])
    paths = [
        tmp_path / "nodes" / "my_doubler.py",
        tmp_path / "nodes" / "my_doubler.tests.yaml",
        tmp_path / "nodes" / "tests" / "test_my_doubler.py",
    ]
    assert all(p.exists() for p in paths)
    events = bus.subscribe()

    studio.delete("my_doubler")

    assert not any(p.exists() for p in paths)
    assert registry.get("my-doubler") is None
    assert studio.list() == []
    assert f"{MODULE_PREFIX}.my_doubler" not in sys.modules
    assert drain(events) == [{"t": "catalog"}]


def test_delete_of_an_unknown_node_is_a_no_op(studio: Studio) -> None:
    studio.delete("ghost")  # must not raise


async def test_load_all_registers_valid_nodes_and_reports_broken_ones(
    tmp_path: Path, bus: EventBus, cleanup_modules
) -> None:
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    (nodes / "good.py").write_text(doubler("good-node"))
    (nodes / "broken.py").write_text(BROKEN)
    (nodes / "noclass.py").write_text("VALUE = 1\n")
    (nodes / "clash.py").write_text(doubler("inject"))  # built-in type
    (nodes / "Bad-Name.py").write_text(doubler("ignored"))  # not a valid node name: not listed at all
    registry = default_registry()
    studio = Studio(tmp_path, registry, bus)

    studio.load_all()  # must not raise

    assert registry.source("good-node") == "project"
    assert registry.get("ignored") is None
    rows = {r["name"]: r for r in studio.list()}
    assert set(rows) == {"good", "broken", "noclass", "clash"}
    assert rows["good"]["ok"] is True
    assert rows["broken"]["ok"] is False
    assert rows["broken"]["problems"][0]["message"].startswith("SyntaxError")
    assert rows["noclass"]["ok"] is False
    assert "no Node subclass found" in rows["noclass"]["problems"][0]["message"]
    assert rows["clash"]["ok"] is False
    assert "built-in" in rows["clash"]["problems"][0]["message"]
    assert registry.source("inject") == "builtin"


async def test_duplicate_types_across_files_survive_deleting_one_of_them(
    tmp_path: Path, bus: EventBus, cleanup_modules
) -> None:
    nodes = tmp_path / "nodes"
    nodes.mkdir()
    (nodes / "a.py").write_text(doubler("dup-type"))
    (nodes / "b.py").write_text(doubler("dup-type"))
    registry = default_registry()
    studio = Studio(tmp_path, registry, bus)
    studio.load_all()

    studio.delete("a")

    assert registry.get("dup-type") is not None


# ------------------------------------------------------- test cases


def test_save_cases_writes_yaml_and_generated_pytest(studio: Studio, tmp_path: Path) -> None:
    (tmp_path / "nodes").mkdir(exist_ok=True)
    (tmp_path / "nodes" / "my_doubler.py").write_text(doubler())  # cases belong to an existing node
    cases = [{**CASE, "name": "émoji ✓ doubles"}]
    target = studio.save_cases("my_doubler", cases)

    assert target == tmp_path / "nodes" / "tests" / "test_my_doubler.py"
    assert target.exists()
    assert "my_doubler" in target.read_text()  # the generated file names the node it tests
    assert (tmp_path / "nodes" / "my_doubler.tests.yaml").exists()
    assert studio.load_cases("my_doubler") == cases  # YAML round trip keeps unicode


async def test_save_cases_counts_in_the_node_list(studio: Studio) -> None:
    assert (await studio.save("my_doubler", doubler()))["ok"] is True
    studio.save_cases("my_doubler", [CASE, {**CASE, "name": "second"}])
    assert studio.list()[0]["cases"] == 2


async def test_empty_case_list_removes_yaml_and_generated_pytest(studio: Studio, tmp_path: Path) -> None:
    (tmp_path / "nodes").mkdir(exist_ok=True)
    (tmp_path / "nodes" / "my_doubler.py").write_text(doubler())  # cases belong to an existing node
    studio.save_cases("my_doubler", [CASE])
    assert studio.save_cases("my_doubler", []) is None
    assert not (tmp_path / "nodes" / "my_doubler.tests.yaml").exists()
    assert not (tmp_path / "nodes" / "tests" / "test_my_doubler.py").exists()
    assert studio.load_cases("my_doubler") == []


def test_saving_cases_for_an_unknown_node_is_refused(studio: Studio, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        studio.save_cases("ghost", [CASE])
    assert not (tmp_path / "nodes" / "ghost.tests.yaml").exists()


async def test_list_survives_a_malformed_cases_file(studio: Studio, tmp_path: Path) -> None:
    (tmp_path / "nodes").mkdir()
    (tmp_path / "nodes" / "x.py").write_text(doubler("x-type"))
    (tmp_path / "nodes" / "x.tests.yaml").write_text("- just a list\n")
    rows = studio.list()
    assert [r["name"] for r in rows] == ["x"]


async def test_run_cases_compares_outputs_and_errors_and_ignores_msgid(studio: Studio) -> None:
    assert (await studio.save("checked", CHECKED))["ok"] is True
    studio.save_cases(
        "checked",
        [
            {"name": "ok", "steps": [{"input": {"payload": 2}}], "expect": {"outputs": [{"output": 0, "msg": {"payload": 4}}]}},
            {"name": "msgid", "steps": [{"input": {"payload": 3}}], "expect": {"outputs": [{"output": 0, "msg": {"payload": 6, "_msgid": "anything"}}]}},
            {"name": "wrong", "steps": [{"input": {"payload": 2}}], "expect": {"outputs": [{"output": 0, "msg": {"payload": 5}}]}},
            {"name": "error expected", "steps": [{"input": {"payload": "bad"}}], "expect": {"errors": ["ValueError: bad input"]}},
            {"name": "error missing", "steps": [{"input": {"payload": "bad"}}], "expect": {"outputs": [], "errors": []}},
        ],
    )

    results = {r["name"]: r for r in await studio.run_cases("checked")}

    assert results["ok"]["passed"] is True
    assert results["msgid"]["passed"] is True
    assert results["error expected"]["passed"] is True

    wrong = results["wrong"]
    assert wrong["passed"] is False
    assert wrong["expected"] == {"outputs": [{"output": 0, "msg": {"payload": 5}}], "errors": []}
    assert wrong["actual"] == {"outputs": [{"output": 0, "msg": {"payload": 4}}], "errors": []}

    missing = results["error missing"]
    assert missing["passed"] is False
    assert missing["actual"]["errors"] == ["ValueError: bad input"]


async def test_run_cases_records_an_on_start_failure_as_an_error(studio: Studio) -> None:
    assert (await studio.save("fragile", ON_START_FAILS))["ok"] is True
    studio.save_cases(
        "fragile",
        [{"name": "start", "steps": [], "expect": {"outputs": [], "errors": ["RuntimeError: nope"]}}],
    )
    [result] = await studio.run_cases("fragile")
    assert result["passed"] is True
    assert result["actual"] == {"outputs": [], "errors": ["RuntimeError: nope"]}


def run_pytest(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", str(path)], capture_output=True, text=True)


async def test_generated_pytest_passes_for_correct_cases_and_fails_for_a_wrong_one(studio: Studio) -> None:
    assert (await studio.save("checked", CHECKED))["ok"] is True
    good = [
        {"name": "doubles", "steps": [{"input": {"payload": 2}}], "expect": {"outputs": [{"output": 0, "msg": {"payload": 4}}]}},
        {"name": "bad input", "steps": [{"input": {"payload": "bad"}}], "expect": {"errors": ["ValueError: bad input"]}},
    ]
    pytest_file = studio.save_cases("checked", good)
    ok = run_pytest(pytest_file)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "2 passed" in ok.stdout

    wrong = [{**good[0], "expect": {"outputs": [{"output": 0, "msg": {"payload": 5}}]}}, good[1]]
    studio.save_cases("checked", wrong)  # regenerates the YAML and the pytest file
    bad = run_pytest(pytest_file)
    assert bad.returncode == 1
    assert "1 failed, 1 passed" in bad.stdout


async def test_generated_pytest_handles_an_on_start_failure_like_the_studio(studio: Studio) -> None:
    assert (await studio.save("fragile", ON_START_FAILS))["ok"] is True
    pytest_file = studio.save_cases(
        "fragile",
        [{"name": "start", "steps": [], "expect": {"outputs": [], "errors": ["RuntimeError: nope"]}}],
    )
    result = run_pytest(pytest_file)
    assert result.returncode == 0, result.stdout


# --------------------------------------------------------------- export


async def test_export_is_a_pip_package_with_the_entry_point(studio: Studio) -> None:
    code = doubler()
    assert (await studio.save("my_doubler", code))["ok"] is True
    blob = studio.export_plugin("my_doubler")

    root = "wirefly-my-doubler/"
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert set(z.namelist()) == {
            root + "pyproject.toml",
            root + "src/wirefly_my_doubler/__init__.py",
            root + "src/wirefly_my_doubler/my_doubler.py",
            root + "README.md",
        }  # no tests: no cases saved
        pyproject = tomllib.loads(z.read(root + "pyproject.toml").decode())
        assert pyproject["project"]["name"] == "wirefly-my-doubler"
        assert pyproject["project"]["dependencies"] == ["wirefly"]
        assert pyproject["project"]["entry-points"]["wirefly.nodes"] == {"my_doubler": "wirefly_my_doubler"}
        assert z.read(root + "src/wirefly_my_doubler/my_doubler.py").decode() == code


async def test_export_with_cases_ships_the_tests_and_they_pass(studio: Studio, tmp_path: Path) -> None:
    assert (await studio.save("checked", CHECKED))["ok"] is True
    studio.save_cases(
        "checked",
        [{"name": "doubles", "steps": [{"input": {"payload": 2}}], "expect": {"outputs": [{"output": 0, "msg": {"payload": 4}}]}}],
    )
    blob = studio.export_plugin("checked")
    out = tmp_path / "exported"
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = set(z.namelist())
        assert "wirefly-checked/tests/test_checked.py" in names
        assert "wirefly-checked/src/wirefly_checked/checked.tests.yaml" in names
        z.extractall(out)

    result = run_pytest(out / "wirefly-checked" / "tests" / "test_checked.py")
    assert result.returncode == 0, result.stdout + result.stderr


async def test_exported_package_exposes_NODES_as_a_plugin(studio: Studio, tmp_path: Path, monkeypatch, cleanup_modules) -> None:
    assert (await studio.save("exp_doubler", doubler("exported-type")))["ok"] is True
    blob = studio.export_plugin("exp_doubler")
    out = tmp_path / "pkg"
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        z.extractall(out)

    monkeypatch.syspath_prepend(str(out / "wirefly-exp-doubler" / "src"))
    module = importlib.import_module("wirefly_exp_doubler")
    assert [c.type for c in module.NODES] == ["exported-type"]

    plugin_registry = Registry()
    plugin_registry.register_all(module.NODES, "plugin")
    assert plugin_registry.source("exported-type") == "plugin"


@pytest.mark.parametrize("name", ["class", "import", "def", "none_", "lambda"])
def test_python_keywords_are_refused_as_node_file_names(studio: Studio, name: str) -> None:
    # a keyword can't be imported (`from . import class`), so it could never become a plugin
    if keyword.iskeyword(name):
        with pytest.raises(StudioError, match="keyword"):
            studio.export_plugin(name)
    else:
        assert check_name(name) == name


def test_export_of_an_unknown_node_is_file_not_found(studio: Studio) -> None:
    with pytest.raises(FileNotFoundError):
        studio.export_plugin("ghost")


# ------------------------------------------------------- runtime integration


async def test_redeploying_a_reloaded_project_node_restarts_it_with_the_new_behaviour(
    studio: Studio, registry: Registry, bus: EventBus, cleanup_modules
) -> None:
    assert (await studio.save("my_doubler", doubler(factor=2)))["ok"] is True
    rt = Runtime(registry, bus)
    flow = [
        FlowDef(
            id="f1",
            label="F1",
            nodes=[
                NodeDef(id="inj", type="inject", flow_id="f1", config={"payload": "5"}, wires=[["dbl"]]),
                NodeDef(id="dbl", type="my-doubler", flow_id="f1", wires=[["dbg"]]),
                NodeDef(id="dbg", type="debug", flow_id="f1"),
            ],
        )
    ]
    res = await rt.deploy(flow)
    assert res.errors == {}
    rt.inject("inj")
    await settle()
    assert debug_payloads(rt) == [10]
    old = rt.nodes["dbl"]

    assert (await studio.save("my_doubler", doubler(factor=3)))["ok"] is True  # the user edits the node
    res = await rt.deploy(flow)  # the editor redeploys the very same flow

    assert (res.stopped, res.started) == (1, 1)  # only the reloaded node restarts
    new = rt.nodes["dbl"]
    assert new is not old
    assert type(new) is registry.get("my-doubler")
    rt.inject("inj")
    await settle()
    assert debug_payloads(rt)[-1] == 15
    await rt.stop()


async def test_deleting_a_project_node_makes_flows_that_use_it_fail_to_deploy(
    studio: Studio, registry: Registry, bus: EventBus, cleanup_modules
) -> None:
    assert (await studio.save("my_doubler", doubler()))["ok"] is True
    rt = Runtime(registry, bus)
    flow = [FlowDef(id="f1", label="F1", nodes=[NodeDef(id="dbl", type="my-doubler", flow_id="f1")])]
    assert (await rt.deploy(flow)).errors == {}

    studio.delete("my_doubler")
    res = await rt.deploy(flow)

    assert "unknown node type" in res.errors["dbl"]
    assert "dbl" not in rt.nodes
    await rt.stop()
