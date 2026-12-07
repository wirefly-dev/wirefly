"""Tests for the Function node: user Python code run on every message.

Checklist items that do not apply:
- 9 (timing): Function has no timers. Sequential processing order is still checked
  in test_messages_are_processed_one_at_a_time_in_order (item 9 spirit).
- 8 (lifecycle, emission): covered by the runtime tests at the bottom (removal, rt.stop()).
"""

from __future__ import annotations

import asyncio
import textwrap

import pytest
from pydantic import ValidationError

from wirefly.nodes.function import DEFAULT_CODE, Function
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()


def code(src: str) -> str:
    return textwrap.dedent(src).lstrip("\n")


def flow(*nodes: NodeDef, fid: str = "f1") -> list[FlowDef]:
    return [FlowDef(id=fid, label=fid, nodes=list(nodes))]


def nd(
    id: str,
    type: str,
    wires: list[list[str]] | None = None,
    flow_id: str = "f1",
    **config,
) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id=flow_id, config=config, wires=wires or [])


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def debug_values(rt: Runtime) -> list[dict]:
    return [e["value"] for e in rt.debug_log if e["kind"] == "debug"]


def error_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "error"]


def payloads(h: NodeHarness) -> list:
    return [msg["payload"] for _, msg in h.sent]


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


# ============================================================ 1. metadata & schema


def test_describe_reports_type_category_label_ports_and_icon():
    d = Function.describe()
    assert d["type"] == "function"
    assert d["label"] == "Function"
    assert d["category"] == "function"
    assert (d["inputs"], d["outputs"]) == (1, 1)
    assert d["icon"] == "code"


def test_config_schema_has_title_and_default_for_every_field():
    props = Function.describe()["config"]["properties"]
    assert set(props) == {"name", "code", "outputs"}
    for field, prop in props.items():
        assert prop.get("title"), field
        assert "default" in prop, field
    assert props["code"]["format"] == "code"
    assert props["code"]["default"] == DEFAULT_CODE
    assert props["outputs"]["default"] == 1
    assert (props["outputs"]["minimum"], props["outputs"]["maximum"]) == (1, 10)


def test_default_config_is_valid_and_default_code_defines_on_message():
    assert Function.Config().code == DEFAULT_CODE
    assert "async def on_message" in DEFAULT_CODE


async def test_default_code_passes_messages_through():
    h = NodeHarness(Function)
    await h.start()
    msg = {"_msgid": "abc12345", "topic": "t", "payload": 1}
    await h.input(msg)
    assert h.sent == [(0, {"_msgid": "abc12345", "topic": "t", "payload": 1})]


# ============================================================ 2. config validation


@pytest.mark.parametrize("outputs", [0, -1, 11, "two", 1.5])
def test_outputs_out_of_bounds_or_wrong_type_is_rejected(outputs):
    with pytest.raises(ValidationError, match="outputs"):
        Function.Config.model_validate({"outputs": outputs})


@pytest.mark.parametrize("outputs", [1, 10])
def test_outputs_at_bounds_are_accepted(outputs):
    assert Function.Config.model_validate({"outputs": outputs}).outputs == outputs


@pytest.mark.parametrize("bad_code", [123, None, ["def on_message(msg, send): pass"]])
def test_code_must_be_a_string(bad_code):
    with pytest.raises(ValidationError, match="code"):
        Function.Config.model_validate({"code": bad_code})


# ============================================================ 3. happy path, every mode


async def test_async_on_message_sends_with_await_send():
    h = NodeHarness(Function, {"code": code("""
        async def on_message(msg, send):
            msg["payload"] = msg["payload"] + 1
            await send(msg)
    """)})
    await h.start()
    await h.input({"payload": 1})
    assert payloads(h) == [2]


async def test_sync_on_message_sends_by_returning_the_message():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            msg["payload"] = msg["payload"] * 3
            return msg
    """)})
    await h.start()
    await h.input({"payload": 2})
    assert h.sent == [(0, {"payload": 6})]


async def test_async_on_message_can_return_a_new_message():
    h = NodeHarness(Function, {"code": code("""
        async def on_message(msg, send):
            return {"payload": "new", "topic": "replaced"}
    """)})
    await h.start()
    await h.input({"payload": 1})
    assert h.sent == [(0, {"payload": "new", "topic": "replaced"})]


@pytest.mark.parametrize("keyword", ["def", "async def"])
async def test_returning_none_sends_nothing(keyword):
    h = NodeHarness(Function, {"code": code(f"""
        {keyword} on_message(msg, send):
            msg["seen"] = True
    """)})
    await h.start()
    await h.input({"payload": 1})
    assert h.sent == []


async def test_multiple_outputs_via_list_async():
    h = NodeHarness(Function, {"outputs": 3, "code": code("""
        async def on_message(msg, send):
            a = dict(msg, payload="a")
            b = dict(msg, payload="b")
            await send([a, None, b])
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert [(out, m["payload"]) for out, m in h.sent] == [(0, "a"), (2, "b")]


async def test_multiple_outputs_via_returned_list_sync():
    h = NodeHarness(Function, {"outputs": 3, "code": code("""
        def on_message(msg, send):
            return [dict(msg, payload="a"), None, dict(msg, payload="b")]
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert [(out, m["payload"]) for out, m in h.sent] == [(0, "a"), (2, "b")]


async def test_send_with_output_index_targets_that_output():
    h = NodeHarness(Function, {"outputs": 2, "code": code("""
        async def on_message(msg, send):
            await send(msg, 1)
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert [out for out, _ in h.sent] == [1]


async def test_list_with_only_none_entries_sends_nothing():
    h = NodeHarness(Function, {"outputs": 2, "code": code("""
        async def on_message(msg, send):
            await send([None, None])
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert h.sent == []


async def test_send_none_sends_nothing():
    h = NodeHarness(Function, {"code": code("""
        async def on_message(msg, send):
            await send(None)
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert h.sent == []


async def test_several_sends_in_one_call_keep_their_order():
    h = NodeHarness(Function, {"outputs": 2, "code": code("""
        async def on_message(msg, send):
            await send(dict(msg, payload=1))
            await send(dict(msg, payload=2), 1)
            await send(dict(msg, payload=3))
    """)})
    await h.start()
    await h.input({"payload": "x"})
    assert [(out, m["payload"]) for out, m in h.sent] == [(0, 1), (1, 2), (0, 3)]


async def test_sync_on_message_with_custom_helper_function():
    h = NodeHarness(Function, {"code": code("""
        def double(v):
            return v * 2

        def on_message(msg, send):
            msg["payload"] = double(msg["payload"])
            return msg
    """)})
    await h.start()
    await h.input({"payload": 4})
    assert payloads(h) == [8]


# ============================================================ 4. input edge cases


async def test_missing_payload_can_be_handled_by_user_code():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            msg["payload"] = msg.get("payload", "fallback")
            return msg
    """)})
    await h.start()
    await h.input({"topic": "t"})
    assert h.sent == [(0, {"topic": "t", "payload": "fallback"})]


async def test_missing_payload_raises_key_error_when_user_code_indexes_it():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            return msg["payload"]
    """)})
    await h.start()
    with pytest.raises(KeyError, match="payload"):
        await h.input({"topic": "t"})


@pytest.mark.parametrize(
    "value",
    [None, "", "héllo ✓ 日本", b"\x00\x01\xff", {"a": [1, {"b": None}]}, [1, "two", 3.0]],
)
async def test_payload_types_pass_through_unchanged(value):
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            return msg
    """)})
    await h.start()
    await h.input({"payload": value})
    assert h.sent[0][1]["payload"] == value
    assert type(h.sent[0][1]["payload"]) is type(value)


async def test_bytes_payload_identity_is_preserved():
    data = b"\x00binary"
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            return msg
    """)})
    await h.start()
    await h.input({"payload": data})
    assert h.sent[0][1]["payload"] is data


async def test_nested_structures_can_be_mutated_in_place_and_returned():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            msg["payload"]["items"].append({"added": True})
            msg["payload"]["count"] = len(msg["payload"]["items"])
            return msg
    """)})
    await h.start()
    await h.input({"payload": {"items": [1], "count": 0}})
    assert payloads(h) == [{"items": [1, {"added": True}], "count": 2}]


async def test_unicode_in_user_code_strings_is_preserved():
    h = NodeHarness(Function, {"code": code("""
        async def on_message(msg, send):
            await send({"payload": "ça marche ✓ " + msg["payload"]})
    """)})
    await h.start()
    await h.input({"payload": "日本"})
    assert payloads(h) == ["ça marche ✓ 日本"]


# ============================================================ 5. message preservation


async def test_msgid_topic_and_extra_keys_survive_when_returned_as_is():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            return msg
    """)})
    await h.start()
    await h.input({"_msgid": "abc12345", "topic": "a/b", "payload": 1, "custom": {"k": "v"}})
    assert h.sent == [(0, {"_msgid": "abc12345", "topic": "a/b", "payload": 1, "custom": {"k": "v"}})]


async def test_changing_payload_keeps_other_keys():
    h = NodeHarness(Function, {"code": code("""
        async def on_message(msg, send):
            msg["payload"] = "changed"
            await send(msg)
    """)})
    await h.start()
    await h.input({"_msgid": "abc12345", "topic": "t", "payload": 1, "extra": 2})
    assert h.sent == [(0, {"_msgid": "abc12345", "topic": "t", "payload": "changed", "extra": 2})]


async def test_message_that_is_neither_returned_nor_sent_is_dropped():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            if msg["payload"] < 0:
                return msg  # only negatives pass the filter
    """)})
    await h.start()
    await h.input({"payload": 5})
    await h.input({"payload": -1})
    assert payloads(h) == [-1]


# ============================================================ 6. errors


async def test_syntax_error_fails_start_and_reports_the_line():
    h = NodeHarness(Function, {"code": "x = 1\ndef on_message(msg, send)\n    pass\n"})
    with pytest.raises(SyntaxError):
        await h.start()
    assert h.status is not None
    assert h.status["color"] == "red"
    assert h.status["text"].startswith("syntax error line 2")


async def test_missing_on_message_fails_start_with_clear_message():
    h = NodeHarness(Function, {"code": "def helper():\n    pass\n"})
    with pytest.raises(RuntimeError, match=r"on_message\(msg, send\)"):
        await h.start()
    assert h.status == {"color": "red", "text": "on_message(msg, send) is not defined"}


async def test_on_message_that_is_not_callable_is_treated_as_missing():
    h = NodeHarness(Function, {"code": "on_message = 5\n"})
    with pytest.raises(RuntimeError, match="must define on_message"):
        await h.start()


async def test_missing_module_import_fails_start():
    h = NodeHarness(Function, {"code": "import definitely_not_a_module_xyz\ndef on_message(msg, send):\n    pass\n"})
    with pytest.raises(ModuleNotFoundError):
        await h.start()


async def test_user_exception_propagates_from_handler_in_harness():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            raise ValueError("boom")
    """)})
    await h.start()
    with pytest.raises(ValueError, match="boom"):
        await h.input({"payload": 1})


async def test_user_exception_becomes_runtime_error_entry_with_source(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=code("""
                def on_message(msg, send):
                    raise ValueError("boom")
            """), name="Boom"),
        )
    )
    rt.inject("inj")
    await settle()
    (err,) = error_entries(rt)
    assert err["value"]["error"]["message"] == "ValueError: boom"
    assert err["value"]["error"]["source"] == {"id": "fn", "type": "function", "name": "Boom"}
    assert err["nodeId"] == "fn"


async def test_user_exception_is_caught_by_catch_node_in_same_flow(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=code("""
                async def on_message(msg, send):
                    raise RuntimeError("bad input")
            """)),
            nd("c", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [v["error"]["message"] for v in debug_values(rt)] == ["RuntimeError: bad input"]


async def test_worker_survives_an_exception_and_processes_next_message(rt):
    await rt.deploy(
        flow(
            nd("fn", "function", [["dbg"]], code=code("""
                async def on_message(msg, send):
                    if msg["payload"] == "bad":
                        raise ValueError("bad")
                    await send(msg)
            """)),
            nd("dbg", "debug"),
        )
    )
    rt.inject("fn", {"_msgid": "aaaa1111", "topic": "", "payload": "bad"})
    rt.inject("fn", {"_msgid": "bbbb2222", "topic": "", "payload": "good"})
    await settle()
    assert len(error_entries(rt)) == 1
    assert [v["payload"] for v in debug_values(rt)] == ["good"]


async def test_exception_in_on_start_is_reported_at_deploy(rt):
    res = await rt.deploy(
        flow(
            nd("fn", "function", code=code("""
                def on_start():
                    raise RuntimeError("no database")

                def on_message(msg, send):
                    pass
            """)),
        )
    )
    assert "no database" in res.errors["fn"]
    assert [e["value"]["error"]["message"] for e in error_entries(rt)] == ["RuntimeError: no database"]


async def test_syntax_error_at_deploy_reports_line_in_status(rt):
    src = "x = 1\ndef on_message(msg, send)\n    pass\n"
    res = await rt.deploy(flow(nd("fn", "function", code=src)))
    assert "fn" in res.errors
    assert rt.statuses["fn"]["text"].startswith("syntax error line 2")


async def test_returning_a_non_dict_reports_a_clear_error(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [[]], code=code("""
                def on_message(msg, send):
                    return "hello"
            """)),
        )
    )
    rt.inject("inj")
    await settle()
    (err,) = error_entries(rt)
    assert "dict" in err["value"]["error"]["message"]


@pytest.mark.filterwarnings("ignore:coroutine 'Node.send' was never awaited")
async def test_sync_on_message_can_call_send_without_await():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            send(msg)
    """)})
    await h.start()
    await h.input({"payload": 1})
    await h.wait(0.01)
    assert payloads(h) == [1]


# ============================================================ 7. status


async def test_user_code_can_set_status_with_text():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            node.status("blue", "working")
            return msg
    """)})
    await h.start()
    await h.input({"payload": 1})
    assert h.status == {"color": "blue", "text": "working"}


async def test_status_text_defaults_to_empty():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            node.status("green")
    """)})
    await h.start()
    await h.input({"payload": 1})
    assert h.status == {"color": "green", "text": ""}


async def test_user_code_can_clear_its_status():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            if msg["payload"]:
                node.status("red", "failing")
            else:
                node.clear_status()
    """)})
    await h.start()
    await h.input({"payload": True})
    assert h.status == {"color": "red", "text": "failing"}
    await h.input({"payload": False})
    assert h.status is None


async def test_status_can_be_set_from_on_start():
    h = NodeHarness(Function, {"code": code("""
        def on_start():
            node.status("grey", "ready")

        def on_message(msg, send):
            pass
    """)})
    await h.start()
    assert h.status == {"color": "grey", "text": "ready"}


async def test_status_set_by_user_code_is_cleared_when_node_stops(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", code=code("""
                def on_message(msg, send):
                    node.status("blue", "busy")
            """)),
        )
    )
    rt.inject("inj")
    await settle()
    assert rt.statuses["fn"] == {"color": "blue", "text": "busy"}
    await rt.stop()
    assert "fn" not in rt.statuses


# ============================================================ 8. lifecycle


async def test_on_start_hook_in_user_code_runs_on_start():
    h = NodeHarness(Function, {"code": code("""
        def on_start():
            global_.set("sync_started", True)

        async def on_message(msg, send):
            await send(msg)
    """)})
    assert h.rt.global_context.get("sync_started") is None
    await h.start()
    assert h.rt.global_context.get("sync_started") is True


async def test_async_on_start_hook_is_awaited():
    h = NodeHarness(Function, {"code": code("""
        import asyncio

        async def on_start():
            await asyncio.sleep(0)
            global_.set("async_started", True)

        def on_message(msg, send):
            return msg
    """)})
    await h.start()
    assert h.rt.global_context.get("async_started") is True


async def test_on_stop_hook_in_user_code_runs_on_stop():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            return msg

        def on_stop():
            global_.set("stopped", True)
    """)})
    await h.start()
    assert h.rt.global_context.get("stopped") is None
    await h.stop()
    assert h.rt.global_context.get("stopped") is True


async def test_async_on_stop_hook_is_awaited():
    h = NodeHarness(Function, {"code": code("""
        import asyncio

        def on_message(msg, send):
            return msg

        async def on_stop():
            await asyncio.sleep(0)
            global_.set("async_stopped", True)
    """)})
    await h.start()
    await h.stop()
    assert h.rt.global_context.get("async_stopped") is True


async def test_stop_without_start_is_harmless():
    h = NodeHarness(Function)
    await h.stop()


async def test_start_stop_start_reruns_hooks_and_keeps_handling_messages():
    h = NodeHarness(Function, {"code": code("""
        def on_start():
            global_.set("starts", global_.get("starts", 0) + 1)

        async def on_message(msg, send):
            await send(msg)
    """)})
    await h.start()
    await h.input({"payload": 1})
    await h.stop()
    await h.start()
    await h.input({"payload": 2})
    assert h.rt.global_context.get("starts") == 2
    assert payloads(h) == [1, 2]


async def test_runtime_stop_calls_on_stop_and_nothing_is_emitted_after(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]], payload='"x"'),
            nd("fn", "function", [["dbg"]], code=code("""
                async def on_message(msg, send):
                    await send(msg)

                def on_stop():
                    global_.set("fn_stopped", True)
            """)),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert len(debug_values(rt)) == 1
    await rt.stop()
    assert rt.global_context.get("fn_stopped") is True
    assert rt.inject("inj") is False
    before = len(rt.debug_log)
    await settle()
    assert len(rt.debug_log) == before


async def test_redeploy_removing_function_calls_its_on_stop(rt):
    fn_code = code("""
        async def on_message(msg, send):
            await send(msg)

        def on_stop():
            global_.set("removed", True)
    """)
    await rt.deploy(flow(nd("fn", "function", [["dbg"]], code=fn_code), nd("dbg", "debug")))
    await rt.deploy(flow(nd("dbg", "debug")))
    assert rt.global_context.get("removed") is True
    assert "fn" not in rt.nodes


# ============================================================ 9. ordering (timing-adjacent)


async def test_messages_are_processed_one_at_a_time_in_order(rt):
    await rt.deploy(
        flow(
            nd("fn", "function", [["dbg"]], code=code("""
                import asyncio

                async def on_message(msg, send):
                    # the first message is slow: later ones must still wait their turn
                    await asyncio.sleep(0.05 if msg["payload"] == 1 else 0)
                    await send(msg)
            """)),
            nd("dbg", "debug"),
        )
    )
    for i in (1, 2, 3):
        rt.inject("fn", {"_msgid": f"0000000{i}", "topic": "", "payload": i})
    await asyncio.sleep(0.15)
    assert [v["payload"] for v in debug_values(rt)] == [1, 2, 3]


# ============================================================ 10. persistence & sharing


async def test_context_persists_across_messages_on_one_node():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            context.set("count", context.get("count", 0) + 1)
            msg["count"] = context.get("count")
            return msg
    """)})
    await h.start()
    for _ in range(3):
        await h.input({"payload": None})
    assert [m["count"] for _, m in h.sent] == [1, 2, 3]
    assert h.node.context.keys() == ["count"]


async def test_flow_context_is_visible_through_both_names():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            flow.set("via_name", 1)
            msg["same"] = node.flow.get("via_name") == 1
            return msg
    """)})
    await h.start()
    await h.input({"payload": None})
    assert h.sent[0][1]["same"] is True
    assert h.rt.flow_context("flow1").get("via_name") == 1


async def test_context_is_not_shared_between_two_function_nodes(rt):
    counter = code("""
        def on_message(msg, send):
            context.set("n", context.get("n", 0) + 1)
            msg["n"] = context.get("n")
            return msg
    """)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["a", "b"]]),
            nd("a", "function", [["da"]], code=counter),
            nd("b", "function", [["db"]], code=counter),
            nd("da", "debug"),
            nd("db", "debug"),
        )
    )
    rt.inject("a", {"_msgid": "aaaa1111", "topic": "", "payload": 1})
    rt.inject("a", {"_msgid": "aaaa2222", "topic": "", "payload": 1})
    rt.inject("b", {"_msgid": "bbbb1111", "topic": "", "payload": 1})
    await settle()
    by_node = [(e["nodeId"], e["value"]["n"]) for e in rt.debug_log if e["kind"] == "debug"]
    assert by_node == [("da", 1), ("da", 2), ("db", 1)]


async def test_flow_context_is_shared_by_function_nodes_of_the_same_flow(rt):
    bump = code("""
        def on_message(msg, send):
            flow.set("hits", flow.get("hits", 0) + 1)
            msg["hits"] = flow.get("hits")
            return msg
    """)
    await rt.deploy(
        flow(
            nd("a", "function", [["da"]], code=bump),
            nd("b", "function", [["db"]], code=bump),
            nd("da", "debug"),
            nd("db", "debug"),
        )
    )
    rt.inject("a", {"_msgid": "aaaa1111", "topic": "", "payload": 1})
    rt.inject("b", {"_msgid": "bbbb1111", "topic": "", "payload": 1})
    await settle()
    assert [v["hits"] for v in debug_values(rt)] == [1, 2]


async def test_flow_context_is_not_shared_across_flows(rt):
    bump = code("""
        def on_message(msg, send):
            flow.set("hits", flow.get("hits", 0) + 1)
            msg["hits"] = flow.get("hits")
            return msg
    """)
    await rt.deploy(
        [
            FlowDef(
                id="f1",
                label="one",
                nodes=[nd("a", "function", [["da"]], flow_id="f1", code=bump), nd("da", "debug", flow_id="f1")],
            ),
            FlowDef(
                id="f2",
                label="two",
                nodes=[nd("b", "function", [["db"]], flow_id="f2", code=bump), nd("db", "debug", flow_id="f2")],
            ),
        ]
    )
    rt.inject("a", {"_msgid": "aaaa1111", "topic": "", "payload": 1})
    rt.inject("b", {"_msgid": "bbbb1111", "topic": "", "payload": 1})
    await settle()
    assert [v["hits"] for v in debug_values(rt)] == [1, 1]


async def test_global_context_is_shared_across_flows(rt):
    writer = code("""
        def on_message(msg, send):
            global_.set("last", msg["payload"])
    """)
    reader = code("""
        def on_message(msg, send):
            msg["payload"] = global_.get("last")
            return msg
    """)
    await rt.deploy(
        [
            FlowDef(id="f1", label="one", nodes=[nd("w", "function", flow_id="f1", code=writer)]),
            FlowDef(
                id="f2",
                label="two",
                nodes=[nd("r", "function", [["dbg"]], flow_id="f2", code=reader), nd("dbg", "debug", flow_id="f2")],
            ),
        ]
    )
    rt.inject("w", {"_msgid": "aaaa1111", "topic": "", "payload": "shared"})
    await settle()
    rt.inject("r", {"_msgid": "bbbb1111", "topic": "", "payload": None})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["shared"]


async def test_global_context_is_writable_from_user_code_in_harness():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            global_.set("k", msg["payload"])
            return msg
    """)})
    await h.start()
    await h.input({"payload": "v"})
    assert h.rt.global_context.get("k") == "v"


async def test_user_code_can_list_context_keys():
    h = NodeHarness(Function, {"code": code("""
        def on_message(msg, send):
            context.set("a", 1)
            context.set("b", 2)
            context.delete("a")
            msg["keys"] = context.keys()
            return msg
    """)})
    await h.start()
    await h.input({"payload": None})
    assert h.sent[0][1]["keys"] == ["b"]


# ============================================================ 11. imports in user code


async def test_stdlib_imports_work_in_user_code():
    h = NodeHarness(Function, {"code": code("""
        import json
        import math

        def on_message(msg, send):
            msg["payload"] = {"root": math.sqrt(16), "json": json.dumps({"ok": True})}
            return msg
    """)})
    await h.start()
    await h.input({"payload": None})
    assert payloads(h) == [{"root": 4.0, "json": '{"ok": true}'}]


async def test_from_imports_work_in_user_code():
    h = NodeHarness(Function, {"code": code("""
        from collections import Counter

        def on_message(msg, send):
            msg["payload"] = dict(Counter(msg["payload"]))
            return msg
    """)})
    await h.start()
    await h.input({"payload": "aab"})
    assert payloads(h) == [{"a": 2, "b": 1}]


# ============================================================ 12. integration (real Runtime)


async def test_messages_flow_from_inject_through_function_to_debug(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]], payload="21"),
            nd("fn", "function", [["dbg"]], code=code("""
                async def on_message(msg, send):
                    msg["payload"] = msg["payload"] * 2
                    await send(msg)
            """)),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == [42]


async def test_fan_out_to_second_output_only_reaches_its_branch(rt):
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fn"]]),
            nd("fn", "function", [["a"], ["b"]], outputs=2, code=code("""
                async def on_message(msg, send):
                    await send(msg, 1)
            """)),
            nd("a", "debug"),
            nd("b", "debug"),
        )
    )
    rt.inject("inj")
    await settle()
    assert [e["nodeId"] for e in rt.debug_log if e["kind"] == "debug"] == ["b"]


async def test_redeploy_with_changed_code_restarts_the_function(rt):
    old = code("""
        async def on_message(msg, send):
            msg["v"] = "old"
            await send(msg)
    """)
    new = code("""
        async def on_message(msg, send):
            msg["v"] = "new"
            await send(msg)
    """)
    await rt.deploy(flow(nd("fn", "function", [["dbg"]], code=old), nd("dbg", "debug")))
    rt.inject("fn", {"_msgid": "aaaa1111", "topic": "", "payload": 1})
    await settle()
    await rt.deploy(flow(nd("fn", "function", [["dbg"]], code=new), nd("dbg", "debug")))
    rt.inject("fn", {"_msgid": "bbbb2222", "topic": "", "payload": 1})
    await settle()
    assert [v["v"] for v in debug_values(rt)] == ["old", "new"]


async def test_syntax_error_in_deployed_function_is_reported_and_others_still_run(rt):
    res = await rt.deploy(
        flow(
            nd("bad", "function", code="def on_message(msg, send)\n    pass\n"),
            nd("good", "function", [["dbg"]], code=code("""
                def on_message(msg, send):
                    return msg
            """)),
            nd("dbg", "debug"),
        )
    )
    assert set(res.errors) == {"bad"}
    rt.inject("good", {"_msgid": "aaaa1111", "topic": "", "payload": "still here"})
    await settle()
    assert [v["payload"] for v in debug_values(rt)] == ["still here"]
