"""Tests for the Watch node: a message when files change in a folder (or a single file).

Organised by the checklist of tests/README.md (1 metadata … 10 integration).
Checklist items that do not apply to a node are explained in a comment.
Real folders live under pytest's tmp_path; the watcher is the real watchfiles one.
Watch events arrive after a 300 ms debounce, so the tests poll with until() and only
wait briefly (settle) before asserting that nothing else arrived.
"""

import asyncio
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

import wirefly.nodes.watch as watch_mod
from wirefly.nodes.watch import NODES, Watch
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the file-watch behaviour is checked on POSIX only")

REG = default_registry()


# ----------------------------------------------------------------- helpers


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


async def settle(seconds: float = 0.4) -> None:
    """Longer than the 300 ms debounce: anything the watcher will report has been reported."""
    await asyncio.sleep(seconds)


async def watching(h: NodeHarness) -> None:
    await until(lambda: h.status == {"color": "green", "text": "watching"})


def events(h: NodeHarness) -> list[tuple[str, str]]:
    """(event, topic) of every message sent, in order."""
    return [(msg["event"], msg["topic"]) for _, msg in h.sent]


def topics(h: NodeHarness) -> set[str]:
    return {msg["topic"] for _, msg in h.sent}


def sent_for(h: NodeHarness, topic: str, event: str | None = None) -> dict:
    """The first message about `topic` (and `event`, when given)."""
    return next(msg for _, msg in h.sent if msg["topic"] == topic and (event is None or msg["event"] == event))


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


@pytest.fixture
async def harness():
    """Builds Watch harnesses; any still running when the test ends are stopped (no stray watchers)."""
    made: list[NodeHarness] = []

    def build(config: dict | None = None) -> NodeHarness:
        h = NodeHarness(Watch, config)
        made.append(h)
        return h

    yield build
    for h in made:
        await h.stop()


# ----------------------------------------------------------- 1. metadata & schema


def test_watch_metadata():
    d = Watch.describe()
    assert d["type"] == "watch"
    assert d["category"] == "storage"
    assert (d["inputs"], d["outputs"]) == (0, 1)
    assert d["outputLabels"] is None
    assert d["label"] and d["description"]


def test_watch_schema_and_defaults():
    assert_schema_complete(Watch)
    cfg = Watch.Config()
    assert (cfg.path, cfg.recursive, cfg.pattern, cfg.events) == (".", False, "", "all")


def test_watch_module_registers_the_node():
    assert NODES == [Watch]
    assert REG.get("watch") is Watch


# ----------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("path", ["", "   ", "\t"], ids=["empty", "spaces", "tab"])
def test_blank_path_is_rejected(path):
    with pytest.raises(ValidationError, match="a path is required"):
        Watch.Config.model_validate({"path": path})


@pytest.mark.parametrize("path", ["a\0b", "\0"], ids=["inside", "only"])
def test_path_with_a_nul_character_is_rejected(path):
    with pytest.raises(ValidationError, match="NUL"):
        Watch.Config.model_validate({"path": path})


def test_path_length_bound_is_4096_characters():
    assert Watch.Config.model_validate({"path": "a" * 4096}).path == "a" * 4096
    with pytest.raises(ValidationError):
        Watch.Config.model_validate({"path": "a" * 4097})


@pytest.mark.parametrize("events", ["all", "created", "modified", "deleted"])
def test_events_accepts_every_documented_value(events):
    assert Watch.Config.model_validate({"events": events}).events == events


@pytest.mark.parametrize("events", ["renamed", "ALL", "", "change"])
def test_events_rejects_unknown_values(events):
    with pytest.raises(ValidationError):
        Watch.Config.model_validate({"events": events})


def test_pattern_length_bound_is_1000_characters():
    assert Watch.Config.model_validate({"pattern": "*" * 1000}).pattern == "*" * 1000
    with pytest.raises(ValidationError):
        Watch.Config.model_validate({"pattern": "*" * 1001})


def test_recursive_must_be_a_boolean():
    with pytest.raises(ValidationError):
        Watch.Config.model_validate({"recursive": "maybe"})


def test_default_path_dot_is_a_valid_configuration():
    assert Watch.Config.model_validate({}).path == "."
    assert Watch.Config.model_validate({"path": "."}).path == "."


# ----------------------------------------------------------- path resolution


def test_relative_path_is_resolved_against_the_current_folder(harness, tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.chdir(tmp_path)
    h = harness({"path": "data"})
    assert h.node.resolved() == (tmp_path / "data").resolve()


def test_default_path_is_the_current_folder(harness, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert harness().node.resolved() == tmp_path.resolve()


def test_tilde_is_expanded_to_the_home_folder(harness, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "notes").mkdir()
    assert harness({"path": "~/notes"}).node.resolved() == (tmp_path / "notes").resolve()


# ----------------------------------------------------------- 3. happy path, every mode


async def test_new_file_sends_created_with_full_path_and_relative_topic(harness, tmp_path):
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    await until(lambda: any(m["event"] == "created" for _, m in h.sent))
    msg = sent_for(h, "a.txt", "created")
    assert msg["payload"] == str(tmp_path.resolve() / "a.txt")
    assert msg["filename"] == msg["payload"]  # the full path: File in reads msg.filename
    assert msg["file"] == "a.txt"
    assert h.sent[0][0] == 0  # the only output
    await h.stop()


async def test_changed_file_sends_modified(harness, tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("v1", encoding="utf-8")
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    f.write_text("v2 with more text", encoding="utf-8")
    await until(lambda: any(m["event"] == "modified" for _, m in h.sent))
    msg = sent_for(h, "doc.txt", "modified")
    assert msg["payload"] == str(tmp_path.resolve() / "doc.txt")
    await h.stop()


async def test_deleted_file_sends_deleted(harness, tmp_path):
    f = tmp_path / "gone.txt"
    f.write_text("bye", encoding="utf-8")
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    f.unlink()
    await until(lambda: any(m["event"] == "deleted" for _, m in h.sent))
    assert sent_for(h, "gone.txt", "deleted")["payload"] == str(tmp_path.resolve() / "gone.txt")
    await h.stop()


async def test_existing_files_are_not_reported_at_start(harness, tmp_path):
    (tmp_path / "old.txt").write_text("already here", encoding="utf-8")
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    await settle(0.1)
    assert h.sent == []
    await h.stop()


@pytest.mark.parametrize("wanted", ["created", "modified", "deleted"])
async def test_events_filter_sends_only_the_chosen_kind(harness, tmp_path, wanted):
    (tmp_path / "old.txt").write_text("1", encoding="utf-8")
    (tmp_path / "other.txt").write_text("2", encoding="utf-8")
    h = harness({"path": str(tmp_path), "events": wanted})
    await h.start()
    await watching(h)
    (tmp_path / "new.txt").write_text("3", encoding="utf-8")  # created
    (tmp_path / "old.txt").write_text("4", encoding="utf-8")  # modified
    (tmp_path / "other.txt").unlink()  # deleted
    expected = {"created": "new.txt", "modified": "old.txt", "deleted": "other.txt"}[wanted]
    await until(lambda: (wanted, expected) in events(h))
    await settle()
    assert {event for event, _ in events(h)} == {wanted}
    await h.stop()


async def test_pattern_keeps_only_matching_names(harness, tmp_path):
    h = harness({"path": str(tmp_path), "pattern": "*.txt"})
    await h.start()
    await watching(h)
    for name in ("a.txt", "b.md", "c.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    await until(lambda: {"a.txt", "c.txt"} <= topics(h))
    await settle()
    assert topics(h) == {"a.txt", "c.txt"}
    await h.stop()


async def test_comma_separated_patterns_are_all_accepted(harness, tmp_path):
    h = harness({"path": str(tmp_path), "pattern": " *.txt ,*.md, "})
    await h.start()
    await watching(h)
    for name in ("a.txt", "b.md", "c.bin"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    await until(lambda: {"a.txt", "b.md"} <= topics(h))
    await settle()
    assert topics(h) == {"a.txt", "b.md"}
    await h.stop()


async def test_without_subfolders_files_below_them_are_ignored(harness, tmp_path):
    (tmp_path / "sub").mkdir()
    h = harness({"path": str(tmp_path)})  # recursive is off by default
    await h.start()
    await watching(h)
    (tmp_path / "sub" / "deep.txt").write_text("d", encoding="utf-8")
    (tmp_path / "top.txt").write_text("t", encoding="utf-8")
    await until(lambda: "top.txt" in topics(h))
    await settle()
    assert topics(h) == {"top.txt"}
    await h.stop()


async def test_recursive_reports_nested_files_with_path_relative_to_the_folder(harness, tmp_path):
    (tmp_path / "sub" / "deeper").mkdir(parents=True)
    h = harness({"path": str(tmp_path), "recursive": True})
    await h.start()
    await watching(h)
    (tmp_path / "sub" / "file.txt").write_text("1", encoding="utf-8")
    (tmp_path / "sub" / "deeper" / "x.txt").write_text("2", encoding="utf-8")
    expected = {str(Path("sub") / "file.txt"), str(Path("sub") / "deeper" / "x.txt")}
    await until(lambda: expected <= topics(h))
    assert sent_for(h, str(Path("sub") / "file.txt"))["payload"] == str(tmp_path.resolve() / "sub" / "file.txt")
    await h.stop()


async def test_watching_a_single_file_reports_its_changes(harness, tmp_path):
    f = tmp_path / "single.txt"
    f.write_text("1", encoding="utf-8")
    h = harness({"path": str(f)})
    await h.start()
    await watching(h)
    f.write_text("2 changed", encoding="utf-8")
    await until(lambda: any(m["event"] == "modified" for _, m in h.sent))
    msg = sent_for(h, "single.txt", "modified")
    assert msg["payload"] == str(f.resolve())
    assert msg["filename"] == msg["payload"] and msg["file"] == "single.txt"
    await h.stop()


async def test_burst_of_writes_is_grouped_into_one_modified_event(harness, tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("0", encoding="utf-8")
    h = harness({"path": str(tmp_path), "events": "modified"})
    await h.start()
    await watching(h)
    for i in range(5):  # one "save" made of several writes
        f.write_text(str(i), encoding="utf-8")
    await until(lambda: len(h.sent) >= 1)
    await settle()
    assert events(h) == [("modified", "doc.txt")]
    await h.stop()


async def test_writes_spread_over_the_debounce_are_one_modified_event(harness, tmp_path):
    """A slow machine splits one save into several watcher batches: still one message."""
    f = tmp_path / "doc.txt"
    f.write_text("0", encoding="utf-8")
    h = harness({"path": str(tmp_path), "events": "modified"})
    await h.start()
    await watching(h)
    for i in range(4):  # 80 ms apart: more than the watcher's 50 ms step, within the 300 ms debounce
        f.write_text(str(i), encoding="utf-8")
        await asyncio.sleep(0.08)
    await until(lambda: len(h.sent) >= 1)
    await settle()
    assert events(h) == [("modified", "doc.txt")]
    await h.stop()


async def test_a_file_changing_steadily_keeps_reporting(harness, tmp_path):
    """Grouping is per debounce window, not forever: a log written all the time still reports."""
    f = tmp_path / "log.txt"
    f.write_text("", encoding="utf-8")
    h = harness({"path": str(tmp_path), "events": "modified"})
    await h.start()
    await watching(h)
    for i in range(12):  # 1.2 s of writes every 100 ms
        f.write_text(str(i), encoding="utf-8")
        await asyncio.sleep(0.1)
    await settle()
    assert 2 <= len(events(h)) <= 6
    await h.stop()


async def test_missing_path_shows_waiting_and_watches_once_it_exists(harness, tmp_path, monkeypatch):
    monkeypatch.setattr(watch_mod, "WAIT_FOR_PATH", 0.05)
    target = tmp_path / "later"
    h = harness({"path": str(target)})
    await h.start()
    await until(lambda: h.status is not None and h.status["color"] == "yellow")
    assert h.status["text"].startswith("waiting for")
    await settle(0.15)  # several checks go by while the folder is missing
    assert h.sent == []

    target.mkdir()
    await watching(h)
    (target / "first.txt").write_text("x", encoding="utf-8")
    await until(lambda: "first.txt" in topics(h))
    assert sent_for(h, "first.txt", "created")["payload"] == str((target / "first.txt").resolve())
    await h.stop()


# ----------------------------------------------------------- 4. input edge cases
# Not applicable: Watch has no input (inputs = 0). on_message is never called.


# ----------------------------------------------------------- 5. message preservation


async def test_every_event_has_an_id_topic_and_is_sent_on_output_0(harness, tmp_path):
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    await until(lambda: h.sent)
    for out, msg in h.sent:
        assert out == 0
        assert isinstance(msg["_msgid"], str) and msg["_msgid"]
        assert msg["topic"] == "a.txt"
        assert msg["event"] in {"created", "modified", "deleted"}
    await h.stop()


# ----------------------------------------------------------- 6. errors
# Configuration errors are covered in section 2. Failures of the watcher itself (OSError,
# RuntimeError inside awatch) need the operating system to fail and cannot be triggered
# harmlessly here; a missing path is not an error: the node waits for it (section 3).


# ----------------------------------------------------------- 7. status


async def test_status_goes_yellow_while_waiting_then_green_watching(harness, tmp_path, monkeypatch):
    monkeypatch.setattr(watch_mod, "WAIT_FOR_PATH", 0.05)
    target = tmp_path / "soon"
    h = harness({"path": str(target)})
    await h.start()
    await until(lambda: h.status is not None and h.status["color"] == "yellow")
    target.mkdir()
    await until(lambda: h.status == {"color": "green", "text": "watching"})
    await h.stop()


# ----------------------------------------------------------- 8. lifecycle


async def test_stop_ends_the_watch_task_and_no_event_follows(harness, tmp_path):
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    (task,) = h.node._tasks
    await h.stop()
    assert task.done()
    (tmp_path / "late.txt").write_text("x", encoding="utf-8")
    await settle()
    assert h.sent == []


async def test_stop_while_waiting_for_the_path_ends_promptly(harness, tmp_path):
    h = harness({"path": str(tmp_path / "never")})  # default WAIT_FOR_PATH: 2 s between checks
    await h.start()
    await until(lambda: h.status is not None and h.status["color"] == "yellow")
    (task,) = h.node._tasks
    started = time.monotonic()
    await h.stop()
    assert task.done()
    assert time.monotonic() - started < 1


async def test_start_stop_start_watches_again(harness, tmp_path):
    h = harness({"path": str(tmp_path)})
    await h.start()
    await watching(h)
    await h.stop()
    h.rt.set_status(h.node.id, None)  # the runtime clears the status on stop; so does the next start
    await h.start()
    await watching(h)
    (tmp_path / "again.txt").write_text("x", encoding="utf-8")
    await until(lambda: "again.txt" in topics(h))
    await h.stop()


# ----------------------------------------------------------- 9. timing
# Covered by test_burst_of_writes_is_grouped_into_one_modified_event (one event per burst,
# after the debounce) and by the waiting test (checks repeat every WAIT_FOR_PATH seconds).


# ----------------------------------------------------------- 10. integration


async def test_watch_in_runtime_sends_changes_to_a_debug_node(tmp_path):
    rt = Runtime(REG)
    await rt.deploy(flow(nd("w", "watch", [["dbg"]], path=str(tmp_path)), nd("dbg", "debug")))
    await until(lambda: rt.statuses.get("w") == {"color": "green", "text": "watching"})
    (tmp_path / "in.txt").write_text("x", encoding="utf-8")
    await until(lambda: any(e["value"].get("topic") == "in.txt" for e in debug_entries(rt)))
    value = next(e["value"] for e in debug_entries(rt) if e["value"].get("topic") == "in.txt")
    assert value["payload"] == str(tmp_path.resolve() / "in.txt")
    assert value["event"] == "created"
    await rt.stop()
    assert rt.statuses == {}  # stopping the flow clears the node's status


# ----------------------------------------------------------- 11. help
# Enforced for every built-in node by tests/test_help.py (the docstring format).
