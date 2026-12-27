"""A recorded message made into a test: the tab made really passes, and fails once the node changes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_recorder import DOUBLE, SAME, Lamp, flow, nd, record, rt  # noqa: F401

from wirefly import maketest as mk
from wirefly.flowtests import tests_of as runner
from wirefly.nodes.assertion import Assert
from wirefly.recorder import RecordError
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.server import create_app


def deployable(made: dict[str, Any]) -> FlowDef:
    nodes = {n["id"]: NodeDef(id=n["id"], type=n["type"], flow_id="t", config=n["config"], wires=[[], [], []]) for n in made["tab"]["nodes"]}
    for e in made["tab"]["edges"]:
        nodes[e["source"]].wires[e["output"]].append(e["target"])
    return FlowDef(id="t", label=made["title"], nodes=list(nodes.values()))


async def make(rt: Runtime, msg: dict[str, Any], *nodes: NodeDef) -> dict[str, Any]:  # noqa: F811
    await rt.deploy(flow(*nodes))
    rt.recorder.start(["a"])
    rt.nodes["a"]._deliver({"_msgid": "x", **msg})
    rid = await rt.recorder.stop()
    return await mk.make_test(rt, "a", rt.recorder.load(rid)[1][0])


async def run(rt: Runtime, made: dict[str, Any], **change: Any) -> list[tuple[str, str]]:  # noqa: F811
    tab = deployable(made)
    for n in tab.nodes:
        if n.id == "node":
            n.config = {**n.config, **change}
    await rt.deploy([*[f for f in rt.flows if f.id != "t"], tab])
    return [(r["name"], r["state"]) for r in (await runner(rt).run("t"))["results"]]


def checks(made: dict[str, Any]) -> dict[str, tuple[Any, ...]]:
    return {n["config"]["name"]: (n["config"]["check"], n["config"].get("expected"), n["config"]["count"]) for n in made["tab"]["nodes"] if n["type"] == "assert"}


async def test_a_test_that_passes_then_fails_once_the_node_changes(rt) -> None:  # noqa: F811
    made = await make(rt, {"payload": 21, "topic": "t"}, nd("a", "function", [["l"]], code=DOUBLE, name="Twice"), nd("l", "lamp"))
    assert made["title"] == "Test Twice" and made["loose"] == []
    assert [n["type"] for n in made["tab"]["nodes"]] == ["inject", "function", "assert"]
    assert checks(made) == {"payload": ("equals", "42", 1)}
    lit = list(Lamp.lit)
    assert await run(rt, made) == [("payload", "pass")]
    assert await run(rt, made, code=DOUBLE.replace("* 2", "* 3")) == [("payload", "fail")]
    assert Lamp.lit == lit  # neither making it nor running it reached the lamp


@pytest.mark.parametrize(
    "payload", ["42", "timestamp", "true", "", "cost: ${HOME}", {"a": ["${HOME}", None, 1.5, True]}, [], None, "é\n\"'\\", 1e300, 0, False]
)
async def test_values_come_back_as_they_were(rt, payload) -> None:  # noqa: F811
    made = await make(rt, {"payload": payload, "topic": ""}, nd("a", "function", code=SAME))
    assert made["loose"] == [] and await run(rt, made) == [("payload", "pass")]


@pytest.mark.parametrize("extra", [{"topic": "${HOME}"}, {"topic": "t", "retain": True, "deep": {"a": 1}}, {"topic": None}, {}])
async def test_a_message_with_more_than_a_payload(rt, extra) -> None:  # noqa: F811
    code = "def on_message(msg, send):\n    msg['payload'] = sorted(k for k in msg if k[0] != '_') + [msg.get('topic'), msg.get('deep')]\n    return msg\n"
    made = await make(rt, {"payload": 1, **extra}, nd("a", "function", code=code))
    assert "whole" in {n["id"] for n in made["tab"]["nodes"]}
    [(kind, expected, _)] = checks(made).values()
    assert kind == "equals" and json.loads(expected) == [*sorted(["payload", *extra]), extra.get("topic"), extra.get("deep")]
    assert await run(rt, made) == [("payload", "pass")]


async def test_what_changes_each_time_is_checked_by_its_type(rt) -> None:  # noqa: F811
    code = "import random\ndef on_message(msg, send):\n    msg['at'] = random.random()\n    msg['unit'] = 'C'\n    return msg\n"
    made = await make(rt, {"payload": 1, "topic": ""}, nd("a", "function", code=code))
    assert made["loose"] == ["at"]
    assert checks(made) == {"payload": ("equals", "1", 1), "at": ("type is", "number", 1), "unit": ("equals", '"C"', 1)}
    assert {s for _, s in await run(rt, made)} == {"pass"}


async def test_several_messages_and_outputs(rt) -> None:  # noqa: F811
    made = await make(rt, {"payload": [1, 2, 3], "topic": ""}, nd("a", "split"))
    assert checks(made)["payload"] == ("type is", "number", 3) and "payload" in made["loose"]
    assert {s for _, s in await run(rt, made)} == {"pass"}
    made = await make(rt, {"payload": "x", "topic": ""}, nd("a", "switch", property="msg.payload", operator="==", value="y"))
    edges = [e for e in made["tab"]["edges"] if e["source"] == "node"]
    assert {e["output"] for e in edges} == {1}
    assert {s for _, s in await run(rt, made)} == {"pass"}


async def test_bytes_from_the_node(rt) -> None:  # noqa: F811
    code = "def on_message(msg, send):\n    msg['payload'] = b'ab'\n    return msg\n"
    made = await make(rt, {"payload": 1, "topic": ""}, nd("a", "function", code=code))
    assert checks(made)["payload"][0] == "exists" and await run(rt, made) == [("payload", "pass")]


async def test_a_short_delay(rt) -> None:  # noqa: F811
    made = await make(rt, {"payload": 1, "topic": ""}, nd("a", "delay", mode="delay", seconds=0.3))
    assert await run(rt, made) == [("payload", "pass")]


async def test_the_variables_of_its_tab_come_along_never_a_secret(rt) -> None:  # noqa: F811
    def env(secret: bool) -> NodeDef:
        rows = [{"name": "WHO", "value": "Ada", "secret": secret}, {"name": "OTHER", "value": "x", "secret": True}]
        return nd("e", "env", vars=rows, scope="page")

    hello = nd("a", "template", template="hello ${WHO}")
    code = "def on_message(msg, send):\n    msg['payload'] = env['WHO']\n    return msg\n"
    for node, expected in ((hello, '"hello Ada"'), (nd("a", "function", code=code), '"Ada"')):
        made = await make(rt, {"payload": 1, "topic": ""}, env(False), node)
        [e] = [n for n in made["tab"]["nodes"] if n["type"] == "env"]
        assert [v["name"] for v in e["config"]["vars"]] == ["WHO"]
        assert checks(made)["payload"][1] == expected and await run(rt, made) == [("payload", "pass")]
        with pytest.raises(RecordError, match="uses the secret WHO"):
            await make(rt, {"payload": 1, "topic": ""}, env(True), node)


async def test_refusals(rt, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(mk, "SETTLE", 0.3)
    one = {"payload": 1, "topic": ""}
    boom = "def on_message(msg, send):\n    raise ValueError('no')\n"
    for msg, node, text in (
        (one, nd("a", "lamp"), "cannot be tested alone"),
        (one, nd("a", "debug"), "cannot be tested alone"),
        (one, nd("a", "metric"), "cannot be tested alone"),
        (one, nd("a", "function", code=boom), "ValueError: no"),
        (one, nd("a", "function", code="def on_message(msg, send):\n    return None\n"), "sends nothing"),
        (one, nd("a", "delay", mode="delay", seconds=600), "still waiting"),
        ({"payload": b"x", "topic": ""}, nd("a", "function", code=SAME), "bytes"),
        ({"payload": "x" * 200_000, "topic": ""}, nd("a", "function", code=SAME), "too big"),
    ):
        with pytest.raises(RecordError, match=text):
            await make(rt, msg, node)
    rid = await record(rt, "a", 1)
    message = rt.recorder.load(rid)[1][0]
    await rt.deploy(flow(nd("b", "debug")))
    with pytest.raises(RecordError, match="not in the deployed flow"):
        await mk.make_test(rt, "a", message)


async def test_the_real_flows_and_values_do_not_move(rt) -> None:  # noqa: F811
    code = "def on_message(msg, send):\n    n = flow.get('n', 0) + 1\n    flow.set('n', n)\n    msg['payload'] = n\n    return msg\n"
    made = await make(rt, {"payload": 0, "topic": ""}, nd("a", "function", code=code))
    assert rt.contexts.flow("f1").get("n") == 1 and [f.id for f in rt.flows] == ["f1"]
    assert checks(made)["payload"][1] == "1"  # a new tab begins without the values of this one
    assert not any(isinstance(n, Assert) for n in rt.nodes.values())


def test_the_api(tmp_path: Path) -> None:
    (tmp_path / "flows").mkdir()
    node = lambda id, type, config, wires: {"id": id, "type": type, "x": 0, "y": 0, "config": config, "wires": wires}
    nodes = [node("go", "inject", {"payload": "21"}, [["a"]]), node("a", "function", {"code": DOUBLE}, [])]
    (tmp_path / "flows" / "f1.yaml").write_text(json.dumps({"id": "f1", "label": "F", "nodes": nodes}))
    with TestClient(create_app(tmp_path)) as c:
        c.post("/api/recordings", json={"nodes": ["a"]})
        c.post("/api/nodes/go/inject")
        rid = c.post("/api/recordings/stop").json()["id"]
        before = c.get("/api/flows").json()
        made = c.post(f"/api/recordings/{rid}/test", json={"index": 0}).json()
        assert checks(made) == {"payload": ("equals", "42", 1)} and made["tab"]["wirefly"] == 1
        assert c.get("/api/flows").json() == before  # nothing is deployed
        assert c.post(f"/api/recordings/{rid}/test", json={"index": 5}).status_code == 404
