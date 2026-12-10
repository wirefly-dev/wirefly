"""Tests for the Node Studio worker (src/wirefly/studio/worker.py).

Two levels, as in production:
- `describe()` is called in-process for the static checks (fast, no subprocess);
- `run` and the JSON-over-stdout contract go through `call_worker`, i.e. a real
  `python -m wirefly.studio.worker` subprocess, exactly as the server uses it.

The templates (src/wirefly/studio/templates.py) are checked here too, since the
worker is what validates them.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from wirefly.studio import templates
from wirefly.studio.service import call_worker
from wirefly.studio.worker import describe


def src(code: str) -> str:
    """Write node code indented inside a test, without the indentation."""
    return textwrap.dedent(code).lstrip("\n")


def line_of(code: str, needle: str) -> int:
    """1-based line number of the one line containing `needle` (keeps asserts free of magic numbers)."""
    hits = [i for i, line in enumerate(code.splitlines(), 1) if needle in line]
    assert len(hits) == 1, f"{needle!r} must appear exactly once"
    return hits[0]


async def run_node(
    code: str,
    steps: list[dict[str, Any]] | None = None,
    *,
    type_: str | None = None,
    config: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    return await call_worker(
        {
            "action": "run",
            "code": code,
            "filename": "my_node.py",
            "type": type_,
            "config": config or {},
            "steps": steps or [],
        },
        timeout=timeout,
    )


def kinds(events: list[dict[str, Any]]) -> list[str]:
    return [e["kind"] for e in events]


def outputs(events: list[dict[str, Any]]) -> list[tuple[int, Any]]:
    """(output index, payload) of every output event, in order."""
    return [(e["output"], e["msg"].get("payload")) for e in events if e["kind"] == "output"]


# ----------------------------------------------------------------- describe


VALID = src(
    '''
    from pydantic import Field

    from wirefly.node import Node


    class Doubler(Node):
        """Doubles the payload."""

        type = "doubler"
        label = "Doubler"
        category = "function"
        icon = "zap"
        outputs = 2
        output_labels = ["even", "odd"]

        class Config(Node.Config):
            factor: float = Field(default=2.0, title="Factor", gt=0)

        async def on_message(self, msg, send):
            await send(msg)
    '''
)


def test_valid_file_describes_its_node() -> None:
    report = describe(VALID, "doubler.py")
    assert report["ok"] is True
    assert report["problems"] == []
    [node] = report["nodes"]
    assert node["type"] == "doubler"
    assert node["label"] == "Doubler"
    assert node["category"] == "function"
    assert node["icon"] == "zap"
    assert node["description"] == "Doubles the payload."
    assert (node["inputs"], node["outputs"], node["outputLabels"]) == (1, 2, ["even", "odd"])
    props = node["config"]["properties"]
    assert props["factor"]["default"] == 2.0
    assert props["factor"]["title"] == "Factor"
    assert "name" in props  # the common `name` field every node has


def test_syntax_error_reports_line_and_column() -> None:
    code = src(
        '''
        from wirefly.node import Node

        class Broken(Node):
            type = "broken"

            async def on_message(self, msg, send)
                await send(msg)
        '''
    )
    report = describe(code, "broken.py")
    assert report["ok"] is False
    assert report["nodes"] == []
    [problem] = report["problems"]
    assert problem["kind"] == "error"
    assert problem["message"].startswith("SyntaxError")
    assert problem["line"] == line_of(code, "async def on_message")
    assert isinstance(problem["column"], int) and problem["column"] >= 1


def test_exception_at_import_points_at_the_deepest_user_line() -> None:
    code = src(
        '''
        from wirefly.node import Node

        def helper(x):
            return 10 / x

        FACTOR = helper(0)

        class Late(Node):
            type = "late"
        '''
    )
    report = describe(code, "late.py")
    assert report["ok"] is False
    assert report["nodes"] == []
    [problem] = report["problems"]
    assert problem["message"] == "ZeroDivisionError: division by zero"
    # the traceback goes through the call site too; the reported line is the one inside the user's code
    assert problem["line"] == line_of(code, "return 10 / x")


def test_file_without_node_subclass_is_an_error() -> None:
    report = describe("VALUE = 1\n", "plain.py")
    assert report["ok"] is False
    [problem] = report["problems"]
    assert problem["kind"] == "error"
    assert "no Node subclass found" in problem["message"]


def test_NODES_list_decides_what_is_described() -> None:
    code = src(
        '''
        from wirefly.node import Node

        class Listed(Node):
            type = "listed"
            label = "Listed"

        class Hidden(Node):
            type = "hidden"
            label = "Hidden"

        NODES = [Listed, 42, str]  # entries that are not Node subclasses are ignored
        '''
    )
    report = describe(code, "listed.py")
    assert report["ok"] is True
    assert [n["type"] for n in report["nodes"]] == ["listed"]


def test_several_classes_are_all_described_but_imported_nodes_are_not() -> None:
    code = src(
        '''
        from wirefly.node import Node
        from wirefly.nodes.common import Debug  # imported, not defined in this file

        class First(Node):
            type = "first"
            label = "First"

        class Second(Node):
            type = "second"
            label = "Second"
        '''
    )
    report = describe(code, "two.py")
    assert report["ok"] is True
    assert [n["type"] for n in report["nodes"]] == ["first", "second"]


def test_class_without_type_is_an_error() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Node

            class Untyped(Node):
                label = "Untyped"
            '''
        ),
        "untyped.py",
    )
    assert report["ok"] is False
    errors = [p for p in report["problems"] if p["kind"] == "error"]
    assert len(errors) == 1
    assert "Untyped: set a `type`" in errors[0]["message"]


def test_missing_docstring_is_only_a_warning() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Node

            class NoHelp(Node):
                type = "no-help"
                label = "No help"
            '''
        ),
        "no_help.py",
    )
    assert report["ok"] is True
    [problem] = report["problems"]
    assert problem["kind"] == "warning"
    assert "add a docstring" in problem["message"]


def test_missing_label_is_only_a_warning() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Node

            class NoLabel(Node):
                """Has a help but no label."""
                type = "no-label"
            '''
        ),
        "no_label.py",
    )
    assert report["ok"] is True
    [problem] = report["problems"]
    assert problem["kind"] == "warning"
    assert "NoLabel: no `label`" in problem["message"]


def test_config_field_without_default_is_an_error() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Node

            class Mqtt(Node):
                type = "mqtt-x"
                label = "MQTT x"

                class Config(Node.Config):
                    host: str
                    port: int = 1883
            '''
        ),
        "mqtt_x.py",
    )
    assert report["ok"] is False
    [problem] = [p for p in report["problems"] if p["kind"] == "error"]
    assert "Mqtt.Config" in problem["message"]
    assert "host" in problem["message"]
    assert "port" not in problem["message"]


def test_unknown_check_reported_with_line() -> None:
    code = src(
        '''
        from wirefly.node import Field, Node

        class Odd(Node):
            type = "odd"
            label = "Odd"

            class Config(Node.Config):
                name: str = Field("", check="nope")
        '''
    )
    report = describe(code, "odd.py")
    assert report["ok"] is False
    [problem] = report["problems"]
    assert problem["kind"] == "error"
    assert problem["line"] == line_of(code, "check=")
    assert "lowercase" in problem["message"]


def test_non_portable_regex_reported() -> None:
    code = src(
        '''
        from wirefly.node import Field, Node

        class Odd(Node):
            type = "odd"
            label = "Odd"

            class Config(Node.Config):
                name: str = Field("", regex=r"(?P<a>x)")
        '''
    )
    report = describe(code, "odd.py")
    assert report["ok"] is False
    [problem] = report["problems"]
    assert problem["line"] == line_of(code, "regex=")
    assert "named groups" in problem["message"]


def test_default_breaking_rule_reported() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Field, Node

            class Odd(Node):
                """Odd."""

                type = "odd"
                label = "Odd"

                class Config(Node.Config):
                    name: str = Field("ABC", check="lowercase")
            '''
        ),
        "odd.py",
    )
    assert report["ok"] is False
    [problem] = report["problems"]
    assert problem["kind"] == "error"
    assert problem["message"] == "Odd.Config: default of 'name' breaks its own rule — lowercase letters only"


def test_exception_in_the_describe_hook_is_reported_with_its_line() -> None:
    code = src(
        '''
        from wirefly.node import Node

        class Meta(Node):
            """Broken metadata."""
            type = "meta"
            label = "Meta"

            @classmethod
            def describe(cls):
                raise RuntimeError("bad metadata")
        '''
    )
    report = describe(code, "meta.py")
    assert report["ok"] is False
    assert report["nodes"] == []
    [problem] = report["problems"]
    assert problem["message"] == "Meta.describe(): RuntimeError: bad metadata"
    assert problem["line"] == line_of(code, 'raise RuntimeError("bad metadata")')


async def test_print_at_import_does_not_corrupt_the_json_report() -> None:
    code = src(
        '''
        import sys

        from wirefly.node import Node

        print("hello from the top level")
        sys.stdout.write("and some noise\\n")
        print("x" * 50_000)  # bigger than a pipe buffer: must not deadlock either

        class Chatty(Node):
            """Prints a lot at import time."""
            type = "chatty"
            label = "Chatty"
        '''
    )
    report = await call_worker({"action": "describe", "code": code, "filename": "chatty.py"})
    assert report["ok"] is True
    assert report["problems"] == []
    assert [n["type"] for n in report["nodes"]] == ["chatty"]


async def test_raw_fd_writes_do_not_corrupt_the_report() -> None:
    code = src(
        '''
        import os

        from wirefly.node import Node

        os.write(1, b"raw noise\\n")

        class Raw(Node):
            type = "raw"
            label = "Raw"
        '''
    )
    report = await call_worker({"action": "describe", "code": code, "filename": "raw.py"})
    assert report["ok"] is True


def test_duplicate_type_inside_one_file_is_an_error() -> None:
    report = describe(
        src(
            '''
            from wirefly.node import Node

            class A(Node):
                type = "same"
                label = "A"

            class B(Node):
                type = "same"
                label = "B"
            '''
        ),
        "dup.py",
    )
    assert report["ok"] is False
    assert any(p["kind"] == "error" and "same" in p["message"] for p in report["problems"])


# ----------------------------------------------------------- call_worker


async def test_timeout_kills_an_infinite_loop_quickly() -> None:
    started = time.perf_counter()
    report = await call_worker({"action": "describe", "code": "while True:\n    pass\n", "filename": "loop.py"}, timeout=1)
    elapsed = time.perf_counter() - started
    assert elapsed < 5, "the worker must be killed at the timeout, not left running"
    assert report["ok"] is False
    assert report["timeout"] is True
    assert "stopped after 1s" in report["problems"][0]["message"]


async def test_crashing_worker_returns_a_problem_instead_of_raising() -> None:
    report = await call_worker({"action": "describe", "code": "import os\nos._exit(3)\n", "filename": "crash.py"})
    assert report["ok"] is False
    assert report["problems"][0]["message"] == "worker crashed: 3"


# ------------------------------------------------------------------- run


DOUBLER = src(
    '''
    from wirefly.node import Node

    class Doubler(Node):
        type = "doubler"
        label = "Doubler"

        async def on_message(self, msg, send):
            msg["payload"] = msg["payload"] * 2
            await send(msg)
    '''
)


async def test_run_reports_outputs_step_markers_and_timestamps() -> None:
    report = await run_node(DOUBLER, [{"input": {"payload": 2}}, {"input": 5}])  # a bare value becomes the payload
    assert report["ok"] is True
    events = report["events"]
    assert kinds(events) == ["step", "output", "step", "output"]
    assert [e["index"] for e in events if e["kind"] == "step"] == [0, 1]
    assert outputs(events) == [(0, 4), (0, 10)]
    outs = [e for e in events if e["kind"] == "output"]
    assert [e["msg"]["_msgid"] for e in outs] == ["test0", "test1"]
    times = [e["t"] for e in events]
    assert times == sorted(times) and all(isinstance(t, int) for t in times)
    assert report["duration_ms"] >= times[-1]
    assert report["logs"] == []


SPLITTER = src(
    '''
    from wirefly.node import Node

    class Splitter(Node):
        type = "splitter"
        label = "Splitter"
        outputs = 3

        async def on_message(self, msg, send):
            if msg["payload"] == "none":
                await send(None)  # nothing at all
            elif msg["payload"] == "list":
                await send([{"payload": "a"}, None, {"payload": "c"}])  # one per output, None skipped
            else:
                await send({"payload": "x"}, 2)
    '''
)


async def test_send_list_routes_one_message_per_output_and_none_sends_nothing() -> None:
    report = await run_node(
        SPLITTER,
        [{"input": {"payload": "none"}}, {"input": {"payload": "list"}}, {"input": {"payload": "single"}}],
    )
    assert report["ok"] is True
    assert outputs(report["events"]) == [(0, "a"), (2, "c"), (2, "x")]


STRICT = src(
    '''
    from wirefly.node import Node

    class Strict(Node):
        type = "strict"
        label = "Strict"

        async def on_message(self, msg, send):
            if msg["payload"] == "bad":
                raise ValueError("bad input")  # the error line
            await send(msg)
    '''
)


async def test_error_in_a_step_is_reported_with_user_line_and_run_continues() -> None:
    report = await run_node(STRICT, [{"input": {"payload": "bad"}}, {"input": {"payload": "good"}}])
    assert report["ok"] is True  # the run itself worked; the error is an event
    events = report["events"]
    assert kinds(events) == ["step", "error", "step", "output"]
    err = events[1]
    assert err["message"] == "ValueError: bad input"
    assert err["step"] == 0
    assert err["line"] == line_of(STRICT, "the error line")
    assert "ValueError: bad input" in err["traceback"]
    assert outputs(events) == [(0, "good")]


async def test_invalid_config_is_reported_as_config_problems_without_running() -> None:
    code = src(
        '''
        from pydantic import Field

        from wirefly.node import Node

        class Scaled(Node):
            type = "scaled"
            label = "Scaled"

            class Config(Node.Config):
                factor: float = Field(default=2.0, gt=0)

            async def on_message(self, msg, send):
                await send(msg)
        '''
    )
    report = await run_node(code, [{"input": {"payload": 1}}], config={"factor": "abc"})
    assert report["ok"] is False
    assert "events" not in report
    [problem] = report["problems"]
    assert problem["kind"] == "config"
    assert problem["message"].startswith("config.factor:")


async def test_run_reports_every_config_error() -> None:
    code = src(
        '''
        from wirefly.node import Field, Node

        class Scaled(Node):
            type = "scaled"
            label = "Scaled"

            class Config(Node.Config):
                factor: float = Field(default=2.0, gt=0)
                name: str = Field("", check="lowercase")

            async def on_message(self, msg, send):
                await send(msg)
        '''
    )
    report = await run_node(code, [{"input": {"payload": 1}}], config={"factor": "abc", "name": "ABC"})
    assert report["ok"] is False
    assert "events" not in report
    assert sorted((p["kind"], p["message"]) for p in report["problems"]) == [
        ("config", "config.factor: must be a number"),
        ("config", "config.name: lowercase letters only"),
    ]


async def test_on_start_failure_stops_the_run_before_any_step() -> None:
    code = src(
        '''
        from wirefly.node import Node

        class Broken(Node):
            type = "broken-start"
            label = "Broken start"

            async def on_start(self):
                raise ConnectionError("broker unreachable")  # the start line

            async def on_message(self, msg, send):
                await send(msg)
        '''
    )
    report = await run_node(code, [{"input": {"payload": 1}}])
    assert report["ok"] is False
    assert kinds(report["events"]) == ["error"]
    err = report["events"][0]
    assert err["phase"] == "on_start"
    assert err["message"] == "ConnectionError: broker unreachable"
    assert err["line"] == line_of(code, "the start line")


async def test_on_stop_error_and_background_task_error_are_reported() -> None:
    code = src(
        '''
        import asyncio

        from wirefly.node import Node

        class Messy(Node):
            type = "messy"
            label = "Messy"
            inputs = 0

            async def on_start(self):
                self.create_task(self.fail_later())

            async def fail_later(self):
                await asyncio.sleep(0.01)
                raise RuntimeError("background failure")  # the background line

            async def on_stop(self):
                raise OSError("cannot close")  # the stop line
        '''
    )
    report = await run_node(code, [{"wait": 0.1}])
    errors = [e for e in report["events"] if e["kind"] == "error"]
    assert [e["message"] for e in errors] == ["RuntimeError: background failure", "OSError: cannot close"]
    background, on_stop = errors
    assert "step" not in background  # happened outside any step
    assert background["line"] == line_of(code, "the background line")
    assert on_stop["phase"] == "on_stop"
    assert on_stop["line"] == line_of(code, "the stop line")


TICKER = src(
    '''
    import asyncio

    from wirefly.node import Node

    class Ticker(Node):
        type = "ticker"
        label = "Ticker"
        inputs = 0

        async def on_start(self):
            self.create_task(self.loop())

        async def loop(self):
            n = 0
            while True:
                n += 1
                self.status("green", f"tick {n}")
                await self.send(self.new_message(n))
                await asyncio.sleep(0.05)
    '''
)


async def test_timer_node_emits_during_a_wait_step_and_small_waits_are_honoured() -> None:
    report = await run_node(TICKER, [{"wait": 0.3}])
    assert report["ok"] is True
    events = report["events"]
    outs = [e for e in events if e["kind"] == "output"]
    assert len(outs) >= 2  # 0.3 s at 50 ms per tick; >= 2 keeps this robust on a loaded machine
    assert [e["msg"]["payload"] for e in outs] == list(range(1, len(outs) + 1))
    step_t = next(e["t"] for e in events if e["kind"] == "step")
    assert all(e["t"] >= step_t for e in outs)
    # the wait really waited (MAX_WAIT is applied in the worker process and cannot be patched from here)
    assert report["duration_ms"] >= 290


WIDGET_KNOB = src(
    '''
    from wirefly.node import Node

    class Knob(Node):
        type = "knob"
        label = "Knob"
        widget = "gauge"

        async def on_widget(self, value, send):
            self.ui.set(value * 2)
            self.ui.toast("got it", "success")
            await send({"payload": value})
    '''
)


async def test_widget_steps_record_values_toasts_and_outputs() -> None:
    report = await run_node(WIDGET_KNOB, [{"widget": 4}, {"widget": "ab"}])
    assert report["ok"] is True
    events = report["events"]
    assert kinds(events) == ["step", "widget", "toast", "output", "step", "widget", "toast", "output"]
    widgets = [e["value"] for e in events if e["kind"] == "widget"]
    assert widgets == [8, "abab"]
    toasts = [(e["text"], e["level"]) for e in events if e["kind"] == "toast"]
    assert toasts == [("got it", "success"), ("got it", "success")]
    assert outputs(events) == [(0, 4), (0, "ab")]


async def test_widget_value_read_back_matches_the_runtime() -> None:
    code = src(
        '''
        from wirefly.node import Node

        class Echo(Node):
            type = "echo"
            label = "Echo"

            async def on_widget(self, value, send):
                self.ui.set(value)
                await send({"payload": self.ui.value})
        '''
    )
    report = await run_node(code, [{"widget": 7}])
    assert outputs(report["events"]) == [(0, 7)]


BUSY = src(
    '''
    from wirefly.node import Node

    class Busy(Node):
        type = "busy"
        label = "Busy"

        async def on_message(self, msg, send):
            self.status("blue", "working")
            await send(msg)
            self.status("green", "done")
            self.clear_status()
    '''
)


async def test_status_timeline_includes_the_clear() -> None:
    report = await run_node(BUSY, [{"input": {"payload": 1}}])
    timeline = []
    for e in report["events"]:
        if e["kind"] == "status":
            timeline.append(e["status"])
        elif e["kind"] == "output":
            timeline.append("output")
    assert timeline == [{"color": "blue", "text": "working"}, "output", {"color": "green", "text": "done"}, None]


CHATTY = src(
    '''
    from wirefly.node import Node

    class Chatty(Node):
        type = "chatty"
        label = "Chatty"

        async def on_message(self, msg, send):
            self.log.info("hello %s", msg["payload"])
            self.log.warning("careful")
            print("printed line")
            await send(msg)
    '''
)


async def test_node_logs_and_print_output_are_captured() -> None:
    report = await run_node(CHATTY, [{"input": {"payload": 1}}])
    assert report["ok"] is True
    assert [(entry["level"], entry["text"]) for entry in report["logs"]] == [
        ("info", "hello 1"),
        ("warning", "careful"),
        ("print", "printed line"),
    ]
    assert all(isinstance(entry["t"], int) for entry in report["logs"])


TWO_CLASSES = src(
    '''
    from wirefly.node import Node

    class First(Node):
        type = "first"
        label = "First"

        async def on_message(self, msg, send):
            await send({"payload": "from first"})

    class Second(Node):
        type = "second"
        label = "Second"

        async def on_message(self, msg, send):
            await send({"payload": "from second"})
    '''
)


async def test_type_selects_the_class_to_run_when_the_file_has_several() -> None:
    chosen = await run_node(TWO_CLASSES, [{"input": {}}], type_="second")
    assert outputs(chosen["events"]) == [(0, "from second")]

    default = await run_node(TWO_CLASSES, [{"input": {}}])  # no type: the first class
    assert outputs(default["events"]) == [(0, "from first")]


async def test_unknown_type_and_broken_file_return_problems() -> None:
    unknown = await run_node(TWO_CLASSES, [], type_="nope")
    assert unknown["ok"] is False
    assert unknown["problems"][0]["message"] == "node type 'nope' not found in the file"

    broken = await run_node("def oops(:\n", [])
    assert broken["ok"] is False
    assert broken["problems"][0]["message"].startswith("SyntaxError")
    assert broken["problems"][0]["line"] == 1


# ------------------------------------------------------------- templates


@pytest.mark.parametrize("template_id", [t["id"] for t in templates.TEMPLATES])
def test_every_template_describes_without_any_problem(template_id: str) -> None:
    code = templates.render(template_id, "my_test_node")
    report = describe(code, "my_test_node.py")
    assert report["problems"] == []
    assert report["ok"] is True
    [node] = report["nodes"]
    assert node["type"] == "my-test-node"
    assert node["label"] == "My test node"


def test_render_fills_type_label_and_class_name() -> None:
    code = templates.render("transform", "my_test_node")
    assert 'type = "my-test-node"' in code
    assert 'label = "My test node"' in code
    assert "class MyTestNode(Node):" in code


async def test_transform_template_multiplies_and_rejects_non_numbers() -> None:
    code = templates.render("transform", "my_test_node")
    report = await run_node(
        code,
        [{"input": {"payload": 3}}, {"input": {"payload": "abc"}}],
        type_="my-test-node",
        config={"factor": 10},
    )
    assert outputs(report["events"]) == [(0, 30.0)]
    [out] = [e for e in report["events"] if e["kind"] == "output"]
    assert out["msg"]["topic"] == "result"  # the default topic, set on every output
    [err] = [e for e in report["events"] if e["kind"] == "error"]
    assert err["message"] == "ValueError: payload must be a number, got 'abc'"
    assert err["step"] == 1


async def test_transform_template_sets_the_configured_topic() -> None:
    code = templates.render("transform", "my_test_node")
    report = await run_node(code, [{"input": {"payload": 3}}], type_="my-test-node", config={"topic": "temp-1"})
    [out] = [e for e in report["events"] if e["kind"] == "output"]
    assert out["msg"]["topic"] == "temp-1"


async def test_transform_template_rejects_a_topic_that_is_not_a_slug() -> None:
    code = templates.render("transform", "my_test_node")
    report = await run_node(code, [{"input": {"payload": 3}}], type_="my-test-node", config={"topic": "Not A Slug"})
    assert report["ok"] is False
    [problem] = report["problems"]
    assert problem["kind"] == "config"
    assert problem["message"] == "config.topic: lowercase letters, digits and dashes (my-name-2)"


async def test_router_template_splits_on_the_threshold_boundary() -> None:
    code = templates.render("router", "my_test_node")
    report = await run_node(
        code,
        [{"input": {"payload": 60}}, {"input": {"payload": 10}}, {"input": {"payload": 50}}],
        type_="my-test-node",
    )
    # above the threshold -> output 0; "above" is strictly greater, so 50 goes to output 1
    assert outputs(report["events"]) == [(0, 60), (1, 10), (1, 50)]


async def test_blank_template_passes_messages_through_unchanged() -> None:
    code = templates.render("blank", "my_test_node")
    msg = {"payload": {"nested": [1, 2]}, "topic": "t", "extra": "keep"}
    report = await run_node(code, [{"input": dict(msg)}], type_="my-test-node")
    [out] = [e for e in report["events"] if e["kind"] == "output"]
    assert out["output"] == 0
    assert out["msg"] == {**msg, "_msgid": "test0"}


async def test_source_template_emits_on_its_own_timer() -> None:
    code = templates.render("source", "my_test_node")
    report = await run_node(
        code,
        [{"wait": 0.25}],
        type_="my-test-node",
        config={"every": 0.05, "low": 7, "high": 7},  # fixed range: deterministic values
    )
    assert report["ok"] is True
    outs = [e["msg"] for e in report["events"] if e["kind"] == "output"]
    assert len(outs) >= 2
    assert {m["payload"] for m in outs} == {7.0}
    assert {m["topic"] for m in outs} == {"random"}
    assert {"color": "green", "text": "last: 7.0"} in [e.get("status") for e in report["events"]]


async def test_non_ascii_code_with_an_ascii_default_encoding(monkeypatch) -> None:
    """The worker reads its request as UTF-8, whatever the locale (cp1252 on Windows)."""
    for name, value in {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}.items():
        monkeypatch.setenv(name, value)
    code = DOUBLER.replace('msg["payload"] = msg["payload"] * 2', 'msg["payload"] = "Température °C — salon"')
    report = await run_node(code, [{"input": {"payload": 1}}, {"input": {"payload": "déjà"}}])
    assert report["ok"] is True, report["problems"]
    assert [e["msg"]["payload"] for e in report["events"] if e["kind"] == "output"] == ["Température °C — salon"] * 2


# ------------------------------------------- children of the worker (audit)

SPAWN_CHILD = '''
import subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
open({pidfile!r}, "w").write(str(child.pid))
'''


def gone(pid: int) -> bool:
    """True once `pid` no longer runs (exited, or a zombie waiting to be reaped)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] == "Z"
    except OSError:
        return False


async def wait_gone(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if gone(pid):
            return True
        await asyncio.sleep(0.05)
    return gone(pid)


@pytest.mark.skipif(os.name != "posix", reason="process groups")
async def test_timeout_also_kills_the_processes_the_worker_started(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    code = SPAWN_CHILD.format(pidfile=str(pidfile)) + "while True:\n    pass\n"
    report = await call_worker({"action": "describe", "code": code, "filename": "spawner.py"}, timeout=2)
    assert report["timeout"] is True
    child = int(pidfile.read_text())
    try:
        assert await wait_gone(child), "a process started by node code outlived the worker"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


@pytest.mark.skipif(os.name != "posix", reason="process groups")
async def test_background_processes_left_by_a_finished_worker_are_stopped(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    code = SPAWN_CHILD.format(pidfile=str(pidfile))
    await call_worker({"action": "describe", "code": code, "filename": "spawner.py"})
    child = int(pidfile.read_text())
    try:
        assert await wait_gone(child), "a process started by node code outlived the worker"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal.SIGKILL)


async def test_a_cancelled_call_stops_the_worker() -> None:
    task = asyncio.create_task(
        call_worker({"action": "describe", "code": "while True:\n    pass\n", "filename": "loop.py"}, timeout=30)
    )
    await asyncio.sleep(0.5)
    task.cancel()
    started = time.perf_counter()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.perf_counter() - started < 5
