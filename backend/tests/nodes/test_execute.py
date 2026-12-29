"""Tests for the Exec node: runs a command and sends its output and exit code.

Organised by the checklist of tests/README.md (1 metadata … 10 integration).
Checklist items that do not apply to a node are explained in a comment.

Commands are harmless: printf, pwd, sleep, sh -c with echo/exit, and this interpreter
running small `-c` snippets. Everything runs in real processes; files live under tmp_path.
POSIX only: the node uses process groups and signals.
"""

import asyncio
import json
import os
import shlex
import signal
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from wirefly.nodes.execute import NODES, Exec
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX commands, process groups and signals")

REG = default_registry()


# ----------------------------------------------------------------- helpers


def py(code: str) -> str:
    """A shell-ready command running `code` with this interpreter (no PATH lookup)."""
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


ARGV = py("import json, sys; print(json.dumps(sys.argv[1:]))")  # prints the arguments it received


def outputs(h: NodeHarness) -> list[int]:
    return [out for out, _ in h.sent]


def on(h: NodeHarness, output: int) -> list:
    """The payloads sent on one output, in order."""
    return [msg["payload"] for out, msg in h.sent if out == output]


def assert_schema_complete(cls) -> None:
    """Every config field has a title and a default (the editor form relies on both)."""
    props = cls.describe()["config"]["properties"]
    assert props, f"{cls.type} has no config fields"
    for name, prop in props.items():
        assert prop.get("title"), f"{cls.type}.{name} has no title"
        assert "default" in prop, f"{cls.type}.{name} has no default"


async def until(pred, timeout: float = 3.0) -> None:
    """Poll until pred() is true; returns as soon as it is, so the happy path stays fast."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def finished(h: NodeHarness) -> None:
    """Wait until the exit code is sent: it is always the last message of a run."""
    await until(lambda: 2 in outputs(h))


async def settle(seconds: float = 0.05) -> None:
    """Give the loop time to run anything that should happen, before asserting that nothing did."""
    await asyncio.sleep(seconds)


def alive(pid: int) -> bool:
    """True while the process exists and is not a zombie (zombies are read from /proc on Linux)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"


@pytest.fixture
async def harness():
    """Builds Exec harnesses; any still running when the test ends are stopped (no stray sleeps)."""
    made: list[NodeHarness] = []

    def build(config: dict | None = None) -> NodeHarness:
        h = NodeHarness(Exec, config)
        made.append(h)
        return h

    yield build
    for h in made:
        await h.stop()


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


# ----------------------------------------------------------- 1. metadata & schema


def test_exec_metadata():
    d = Exec.describe()
    assert d["type"] == "exec"
    assert d["category"] == "function"
    assert (d["inputs"], d["outputs"]) == (1, 3)
    assert d["outputLabels"] == ["stdout", "stderr", "exit code"]
    assert d["label"] and d["description"]


def test_exec_schema_and_defaults():
    assert_schema_complete(Exec)
    cfg = Exec.Config()
    assert (cfg.command, cfg.append_payload, cfg.shell, cfg.mode, cfg.timeout) == ("echo", True, False, "wait", 0)


def test_exec_module_registers_the_node():
    assert NODES == [Exec]
    assert REG.get("exec") is Exec


async def test_default_configuration_runs_echo_with_the_payload(harness):
    h = harness()
    await h.input({"payload": "hi"})
    await finished(h)
    assert on(h, 0) == ["hi\n"]
    assert h.sent[-1] == (2, {"payload": 0, "signal": None, "timeout": False})


# ----------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("command", ["", "   ", "\t\n"], ids=["empty", "spaces", "whitespace"])
def test_blank_command_is_rejected(command):
    with pytest.raises(ValidationError, match="a command is required"):
        Exec.Config.model_validate({"command": command})


@pytest.mark.parametrize("command", ['echo "unclosed', "echo 'x", 'sh -c "echo'])
def test_unbalanced_quotes_are_rejected(command):
    with pytest.raises(ValidationError, match="cannot read the command"):
        Exec.Config.model_validate({"command": command})


def test_command_length_bound_is_10000_characters():
    assert Exec.Config.model_validate({"command": "x" * 10000}).command == "x" * 10000
    with pytest.raises(ValidationError):
        Exec.Config.model_validate({"command": "x" * 10001})


@pytest.mark.parametrize("timeout", [0, 0.5, 86400])
def test_timeout_accepts_both_bounds(timeout):
    assert Exec.Config.model_validate({"timeout": timeout}).timeout == timeout


@pytest.mark.parametrize("timeout", [-0.1, 86400.5, "soon"])
def test_timeout_rejects_out_of_range_and_non_numeric(timeout):
    with pytest.raises(ValidationError):
        Exec.Config.model_validate({"timeout": timeout})


@pytest.mark.parametrize("mode", ["wait", "stream"])
def test_mode_accepts_both_outputs(mode):
    assert Exec.Config.model_validate({"mode": mode}).mode == mode


@pytest.mark.parametrize("mode", ["batch", "Stream", "", "lines"])
def test_mode_rejects_unknown_values(mode):
    with pytest.raises(ValidationError):
        Exec.Config.model_validate({"mode": mode})


@pytest.mark.parametrize("field", ["append_payload", "shell"])
def test_flags_must_be_booleans(field):
    with pytest.raises(ValidationError):
        Exec.Config.model_validate({field: "maybe"})


# ----------------------------------------------------------- 3. happy path, every mode


async def test_wait_mode_sends_the_whole_stdout_on_output_0(harness):
    h = harness({"command": py("print('a'); print('b')"), "append_payload": False})
    await h.input({"topic": "t"})
    await finished(h)
    assert h.sent == [
        (0, {"topic": "t", "payload": "a\nb\n"}),
        (2, {"topic": "t", "payload": 0, "signal": None, "timeout": False}),
    ]


async def test_stderr_goes_to_output_1_only_when_it_is_not_empty(harness):
    noisy = harness({"command": py("import sys; sys.stderr.write('oops\\n')"), "append_payload": False})
    await noisy.input({})
    await finished(noisy)
    assert outputs(noisy) == [0, 1, 2]
    assert on(noisy, 1) == ["oops\n"]

    quiet = harness({"command": py("pass"), "append_payload": False})
    await quiet.input({})
    await finished(quiet)
    assert outputs(quiet) == [0, 2]  # stdout is always sent in wait mode, stderr only when printed


async def test_exit_code_goes_to_output_2_and_turns_the_status_red(harness):
    h = harness({"command": "sh -c 'exit 3'", "append_payload": False})
    await h.input({})
    await finished(h)
    assert h.sent[-1] == (2, {"payload": 3, "signal": None, "timeout": False})
    assert h.status == {"color": "red", "text": "exit 3"}


async def test_success_turns_the_status_green_with_exit_0(harness):
    h = harness({"command": "printf ok", "append_payload": False})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["ok"]
    assert h.status == {"color": "green", "text": "exit 0"}


async def test_payload_is_appended_as_last_argument_when_enabled(harness):
    h = harness({"command": "echo first"})
    await h.input({"payload": "last"})
    await finished(h)
    assert on(h, 0) == ["first last\n"]


async def test_payload_is_not_appended_when_disabled(harness):
    h = harness({"command": "echo first", "append_payload": False})
    await h.input({"payload": "last"})
    await finished(h)
    assert on(h, 0) == ["first\n"]


async def test_stream_mode_sends_one_message_per_line_then_the_exit_code(harness):
    h = harness(
        {"command": "sh -c 'echo one; echo two >&2; echo three; exit 4'", "append_payload": False, "mode": "stream"}
    )
    await h.input({"topic": "s"})
    await finished(h)
    assert on(h, 0) == ["one", "three"]
    assert on(h, 1) == ["two"]
    assert outputs(h)[-1] == 2  # the exit code comes after every line
    assert h.sent[-1] == (2, {"topic": "s", "payload": 4, "signal": None, "timeout": False})


async def test_stream_mode_strips_line_endings_and_keeps_an_unterminated_last_line(harness):
    h = harness({"command": "printf 'a\\r\\nb'", "append_payload": False, "mode": "stream"})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["a", "b"]


async def test_stream_mode_with_no_output_sends_only_the_exit_code(harness):
    h = harness({"command": "sh -c 'exit 0'", "append_payload": False, "mode": "stream"})
    await h.input({})
    await finished(h)
    assert outputs(h) == [2]


async def test_status_is_blue_with_the_running_count_while_a_command_runs(harness):
    h = harness({"command": "sleep 30", "append_payload": False})
    await h.input({})
    await until(lambda: h.status == {"color": "blue", "text": "running: 1"})
    await h.input({"kill": True})  # end it here: the test must not wait for the sleep
    await finished(h)


async def test_several_messages_run_at_the_same_time(harness):
    h = harness({"command": "sleep 0.3", "append_payload": False})
    start = time.monotonic()
    await h.input({"_msgid": "a"})
    await h.input({"_msgid": "b"})
    await until(lambda: h.status == {"color": "blue", "text": "running: 2"})
    await until(lambda: outputs(h).count(2) == 2)
    # run one after the other, the two sleeps would take 0.6 s or more
    assert time.monotonic() - start < 0.6


async def test_large_output_arrives_whole_in_wait_mode(harness):
    h = harness({"command": py("print('x' * 200000)"), "append_payload": False})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["x" * 200000 + "\n"]


async def test_command_runs_in_the_current_folder(harness, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    h = harness({"command": "pwd", "append_payload": False})
    await h.input({})
    await finished(h)
    assert Path(on(h, 0)[0].strip()).resolve() == tmp_path.resolve()


async def test_shell_mode_pipes_the_output_through_another_program(harness):
    h = harness({"command": "echo abc | tr a-z A-Z", "append_payload": False, "shell": True})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["ABC\n"]


async def test_shell_mode_runs_and_chained_commands(harness):
    h = harness({"command": "echo one && echo two", "append_payload": False, "shell": True})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["one\ntwo\n"]


async def test_shell_mode_expands_tilde_to_the_home_folder(harness, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    h = harness({"command": "echo ~", "append_payload": False, "shell": True})
    await h.input({})
    await finished(h)
    assert on(h, 0) == [f"{tmp_path}\n"]


async def test_without_shell_pipes_and_variables_are_literal_text(harness):
    h = harness({"command": "echo $BN_X | tr a b", "append_payload": False})
    h.node.env = {"BN_X": "1"}
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["$BN_X | tr a b\n"]


async def test_environment_has_os_variables_and_subflow_parameters_win(harness, monkeypatch):
    monkeypatch.setenv("BN_OUTER", "from-os")
    monkeypatch.setenv("BN_X", "outer")
    h = harness({"command": "echo $BN_OUTER $BN_X", "append_payload": False, "shell": True})
    h.node.env = {"BN_X": "1"}  # parameters of the enclosing subflow
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["from-os 1\n"]


# ----------------------------------------------------------- 4. input edge cases

PAYLOAD_TEXT = [
    pytest.param({"payload": "hi there"}, ["hi there"], id="text"),
    pytest.param({"payload": ""}, [""], id="empty-text-is-an-empty-argument"),
    pytest.param({"payload": 0}, ["0"], id="zero"),
    pytest.param({"payload": 2.5}, ["2.5"], id="float"),
    pytest.param({"payload": False}, ["false"], id="false-is-json"),
    pytest.param({"payload": b"caf\xc3\xa9"}, ["café"], id="bytes-utf8"),
    pytest.param({"payload": bytearray(b"ok")}, ["ok"], id="bytearray"),
    pytest.param({"payload": b"\xff"}, ["�"], id="bytes-invalid-utf8-replaced"),
    pytest.param({"payload": "naïve ✓"}, ["naïve ✓"], id="unicode"),
    pytest.param({"payload": None}, [], id="none-appends-nothing"),
    pytest.param({}, [], id="missing-appends-nothing"),
]


@pytest.mark.parametrize("msg, argv", PAYLOAD_TEXT)
async def test_payload_is_passed_as_one_text_argument(harness, msg, argv):
    h = harness({"command": ARGV})
    await h.input(msg)
    await finished(h)
    assert json.loads(on(h, 0)[0]) == argv


async def test_dict_and_list_payloads_are_one_json_argument(harness):
    h = harness({"command": ARGV})
    await h.input({"payload": {"a": 1, "b": [True, None], "c": "x y"}})
    await finished(h)
    [arg] = json.loads(on(h, 0)[0])  # exactly one argument
    assert json.loads(arg) == {"a": 1, "b": [True, None], "c": "x y"}

    h2 = harness({"command": ARGV})
    await h2.input({"payload": [1, "two"]})
    await finished(h2)
    [arg] = json.loads(on(h2, 0)[0])
    assert json.loads(arg) == [1, "two"]


INJECTIONS = ["a; echo INJECTED", "$(id)", "`id`", "x && echo INJECTED", "it's"]


@pytest.mark.parametrize("shell", [False, True], ids=["no-shell", "shell"])
@pytest.mark.parametrize("payload", INJECTIONS)
async def test_payload_with_shell_syntax_is_one_literal_argument(harness, shell, payload):
    h = harness({"command": py("import sys; print(sys.argv[1])"), "shell": shell})
    await h.input({"payload": payload})
    await finished(h)
    assert on(h, 0) == [payload + "\n"]  # the literal text, never the result of running it


async def test_shell_mode_never_runs_code_found_in_the_payload(harness, tmp_path):
    marker = tmp_path / "marker"
    h = harness({"command": "echo", "shell": True})
    await h.input({"payload": f"x; touch {marker}"})
    await finished(h)
    assert on(h, 0) == [f"x; touch {marker}\n"]
    assert not marker.exists()


# ----------------------------------------------------------- 5. message preservation


async def test_message_keys_are_kept_on_all_three_outputs(harness):
    h = harness({"command": "sh -c 'echo out; echo err >&2; exit 2'", "append_payload": False})
    await h.input({"_msgid": "e1", "topic": "cmd/run", "extra": {"k": 1}, "payload": "replaced"})
    await finished(h)
    assert outputs(h) == [0, 1, 2]
    for _, msg in h.sent:
        assert msg["_msgid"] == "e1" and msg["topic"] == "cmd/run" and msg["extra"] == {"k": 1}
    assert [msg["payload"] for _, msg in h.sent] == ["out\n", "err\n", 2]


async def test_kill_with_nothing_running_sends_nothing_and_reports_no_error(harness):
    h = harness({"command": "echo hi"})
    await h.input({"kill": True})
    await settle()
    assert h.sent == [] and h.rt.errors == [] and h.status is None


# ----------------------------------------------------------- 6. errors


async def test_missing_program_is_reported_with_the_message_and_nothing_is_sent(harness):
    h = harness({"command": "no-such-program-wirefly-test", "append_payload": False})
    msg = {"topic": "x"}
    await h.input(msg)
    await until(lambda: h.rt.errors)
    node_id, exc, reported = h.rt.errors[0]
    assert node_id == "n1"
    assert isinstance(exc, FileNotFoundError)
    assert str(exc) == "program not found: no-such-program-wirefly-test"
    assert reported is msg
    assert h.sent == [] and h.status is None


async def test_file_without_execute_permission_is_a_permission_error(harness, tmp_path):
    tool = tmp_path / "tool.txt"
    tool.write_text("not a program", encoding="utf-8")
    tool.chmod(0o644)
    h = harness({"command": shlex.quote(str(tool)), "append_payload": False})
    await h.input({})
    await until(lambda: h.rt.errors)
    _, exc, _ = h.rt.errors[0]
    assert isinstance(exc, PermissionError)
    assert "not allowed to run" in str(exc)
    assert h.sent == []


# ----------------------------------------------------------- 7. status
# Covered by the tests above: blue "running: N" while a command runs (and "running: 2" for
# two), green "exit 0", red "exit N", red "timeout". No status is set for a command that
# could not start: nothing ran, so there is nothing to show (test_missing_program…).


# ----------------------------------------------------------- 8. lifecycle


async def test_stop_kills_running_commands_and_nothing_is_sent_afterwards(harness):
    h = harness({"command": "sleep 30", "append_payload": False})
    await h.input({})
    await until(lambda: len(h.node.running) == 1)
    (proc,) = h.node.running
    await h.stop()
    assert proc.returncode == -signal.SIGTERM
    assert h.node.running == set()
    await settle(0.1)
    assert h.sent == []


async def test_start_stop_start_keeps_working(harness):
    h = harness({"command": "echo again", "append_payload": False})
    await h.start()
    await h.stop()
    await h.start()
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["again\n"]


async def test_stop_of_a_command_with_a_timeout_set_just_kills_it(harness):
    # the timeout timer is cancelled with the run: stop reports nothing, not even a timeout
    h = harness({"command": "sleep 30", "append_payload": False, "timeout": 30})
    await h.input({})
    await until(lambda: len(h.node.running) == 1)
    await h.stop()
    assert h.node.running == set()
    assert h.sent == []


# ----------------------------------------------------------- 9. timing


async def test_timeout_stops_the_command_with_sigterm(harness):
    h = harness({"command": "sleep 30", "append_payload": False, "timeout": 0.2})
    await h.input({"topic": "slow"})
    await finished(h)
    # what it printed before the timeout (nothing here) is still sent, then its exit code
    assert h.sent == [
        (0, {"topic": "slow", "payload": ""}),
        (2, {"topic": "slow", "payload": -signal.SIGTERM, "signal": "SIGTERM", "timeout": True}),
    ]
    assert h.status == {"color": "red", "text": "timeout"}


async def test_timeout_also_stops_the_children_of_a_shell(harness, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # the shell writes the pid of its background child here
    cmd = "sh -c 'echo early; sleep 30 & echo $! > child.pid; wait; echo late'"
    h = harness({"command": cmd, "append_payload": False, "mode": "stream", "timeout": 0.5})
    await h.input({})
    await finished(h)
    assert on(h, 0) == ["early"]  # "late" would mean the shell survived the timeout
    assert h.sent[-1][1]["payload"] == -signal.SIGTERM
    child = int((tmp_path / "child.pid").read_text())
    await until(lambda: not alive(child))


async def test_kill_message_stops_running_commands_and_starts_nothing(harness):
    h = harness({"command": "sleep 30", "append_payload": False})
    await h.input({})
    await until(lambda: h.status == {"color": "blue", "text": "running: 1"})
    await h.input({"kill": True})
    await finished(h)
    await settle()
    # the command ends by the signal, so its (empty) stdout is sent, then its exit code; no new run
    assert outputs(h) == [0, 2]
    assert h.sent[-1] == (2, {"payload": -signal.SIGTERM, "signal": "SIGTERM", "timeout": False})
    assert h.node.running == set()


async def test_several_messages_are_each_stopped_by_kill(harness):
    h = harness({"command": "sleep 30", "append_payload": False})
    await h.input({})
    await h.input({})
    await until(lambda: h.status == {"color": "blue", "text": "running: 2"})
    await h.input({"kill": True})
    await until(lambda: outputs(h).count(2) == 2)
    assert h.node.running == set()


# ----------------------------------------------------------- 10. integration


async def test_inject_exec_debug_shows_output_then_exit_code():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["ex"]], payload='"hi"'),
            nd("ex", "exec", [["dbg"], [], ["dbg"]], command="echo"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await until(lambda: len(debug_entries(rt)) == 2)
    assert [e["value"]["payload"] for e in debug_entries(rt)] == ["hi\n", 0]
    assert all(e["nodeId"] == "dbg" for e in debug_entries(rt))
    await rt.stop()


async def test_failing_command_is_caught_by_a_catch_node():
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["ex"]], payload="1"),
            nd("ex", "exec", [[]], command="no-such-program-wirefly-test"),
            nd("catch", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await until(lambda: len(debug_entries(rt)) == 1)
    error = debug_entries(rt)[0]["value"]["error"]
    assert "program not found: no-such-program-wirefly-test" in error["message"]
    assert error["source"]["id"] == "ex"
    await rt.stop()


# --- long lines in stream mode ---------------------------------------------------------


async def test_stream_mode_keeps_a_line_longer_than_the_reader_limit(harness):
    h = harness({"command": py("print('x' * 100000)"), "append_payload": False, "mode": "stream"})
    await h.input({})
    await finished(h)
    assert "".join(on(h, 0)) == "x" * 100000


async def test_stream_mode_still_delivers_the_lines_after_a_long_one(harness):
    h = harness({"command": py("print('x' * 70000); print('after')"), "append_payload": False, "mode": "stream"})
    await h.input({})
    await finished(h)
    assert on(h, 0)[-1] == "after"


async def test_large_output_in_stream_mode_is_split_without_losing_short_lines(harness):
    code = "[print('line %d' % i) for i in range(2000)]"
    h = harness({"command": py(code), "append_payload": False, "mode": "stream"})
    await h.input({})
    await finished(h)
    assert on(h, 0) == [f"line {i}" for i in range(2000)]


# ----------------------------------------------------------- 11. help
# Enforced for every built-in node by tests/test_help.py (the docstring format).


# --- review regressions ----------------------------------------------------------------


async def test_output_printed_before_a_timeout_is_not_lost(harness):
    h = harness({"command": "echo early; sleep 30", "shell": True, "append_payload": False, "timeout": 0.4})
    await h.input({})
    await finished(h)
    assert (0, {"payload": "early\n"}) in h.sent
    assert h.sent[-1][1]["timeout"] is True


async def test_exit_code_does_not_wait_for_a_background_child_holding_the_pipes(harness):
    h = harness({"command": "echo started; sleep 5 &", "shell": True, "append_payload": False})
    loop = asyncio.get_running_loop()
    start = loop.time()
    await h.input({})
    await finished(h)
    assert loop.time() - start < 3  # not the 5 s the background child lives
    assert (0, {"payload": "started\n"}) in h.sent
    assert h.sent[-1][0] == 2 and h.sent[-1][1]["payload"] == 0


async def test_the_three_outputs_do_not_share_nested_objects(harness):
    h = harness({"command": "echo out; echo err >&2", "shell": True, "append_payload": False})
    await h.input({"data": {"k": 1}})
    await finished(h)
    datas = [m["data"] for _, m in h.sent]
    assert len(datas) == 3 and all(d == {"k": 1} for d in datas)
    assert len({id(d) for d in datas}) == 3  # a node mutating one branch does not change the others


# ----------------------------------------------------------------- retries


def flaky(tmp_path, fails: int) -> str:
    """A command that fails `fails` times, then succeeds; it prints the number of the run."""
    f = tmp_path / "runs"
    return py(f"import pathlib, sys; f = pathlib.Path({str(f)!r}); n = len(f.read_text()) + 1 if f.exists() else 1; f.write_text('x' * n); print('run', n); sys.exit(3 if n <= {fails} else 0)")


async def ended(h: NodeHarness, count: int = 1) -> None:
    async with asyncio.timeout(10):
        while len(on(h, 2)) < count:
            await asyncio.sleep(0.01)


def test_retry_config_is_off_by_default_and_last():
    assert (Exec.Config().retries, Exec.Config().retry_delay) == (0, 5)
    assert list(Exec.describe()["config"]["properties"])[-2:] == ["retries", "retry_delay"]


@pytest.mark.parametrize(("retries", "fails", "runs", "code"), [(0, 1, 1, 3), (3, 2, 3, 0), (1, 5, 2, 3)])
async def test_retries_send_the_last_run_only(tmp_path, retries, fails, runs, code):
    h = NodeHarness(Exec, {"command": flaky(tmp_path, fails), "retries": retries, "retry_delay": 0.01})
    await h.start()
    await h.input({})
    await ended(h)
    assert on(h, 0) == [f"run {runs}\n"] and on(h, 2) == [code]
    assert h.status["color"] == ("red" if code else "green")
    await h.stop()


async def test_stream_mode_sends_the_lines_of_every_run(tmp_path):
    h = NodeHarness(Exec, {"command": flaky(tmp_path, 1), "mode": "stream", "retries": 2, "retry_delay": 0.01})
    await h.start()
    await h.input({})
    await ended(h)
    assert on(h, 0) == ["run 1", "run 2"] and on(h, 2) == [0]
    await h.stop()


async def test_a_timeout_is_retried_and_a_missing_program_is_not():
    h = NodeHarness(Exec, {"command": py("import time; time.sleep(30)"), "timeout": 0.3, "retries": 1, "retry_delay": 0.01})
    await h.start()
    await h.input({})
    await ended(h)
    assert len(on(h, 2)) == 1 and h.sent[-1][1]["timeout"] is True
    await h.stop()
    h = NodeHarness(Exec, {"command": "no-such-program-here", "retries": 5, "retry_delay": 60})
    await h.start()
    await h.input({})
    async with asyncio.timeout(5):
        while not h.rt.errors:
            await asyncio.sleep(0.01)
    assert h.sent == []
    await h.stop()


async def test_kill_gives_up_the_retries_and_later_messages_still_retry(tmp_path):
    h = NodeHarness(Exec, {"command": flaky(tmp_path, 1), "retries": 5, "retry_delay": 60})
    await h.start()
    await h.input({})
    async with asyncio.timeout(10):
        while "retry 1/5 in 60 s" not in (h.status or {}).get("text", ""):
            await asyncio.sleep(0.01)
    await h.input({"kill": True})
    await ended(h)
    assert on(h, 2) == [3] and on(h, 0) == ["run 1\n"]  # what the last run gave
    await h.input({})
    await ended(h, 2)
    assert on(h, 2) == [3, 0]
    await h.stop()


async def test_a_running_command_that_is_killed_is_not_retried():
    h = NodeHarness(Exec, {"command": py("import time; time.sleep(30)"), "retries": 5, "retry_delay": 0.01})
    await h.start()
    await h.input({})
    async with asyncio.timeout(5):
        while not h.node.running:
            await asyncio.sleep(0.01)
    await h.input({"kill": True})
    await ended(h)
    await h.wait(0.05)
    assert len(on(h, 2)) == 1 and not h.node.running
    await h.stop()


async def test_stopping_the_flow_during_a_wait_sends_nothing(tmp_path):
    h = NodeHarness(Exec, {"command": flaky(tmp_path, 9), "retries": 5, "retry_delay": 60})
    await h.start()
    await h.input({})
    async with asyncio.timeout(10):
        while "retry" not in (h.status or {}).get("text", ""):
            await asyncio.sleep(0.01)
    await h.stop()
    await h.wait(0.05)
    assert h.sent == []
