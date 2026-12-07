"""Tests for the storage nodes: FileIn and FileOut.

Organised by the checklist of tests/README.md (1 metadata … 10 integration).
Checklist items that do not apply to a node are explained in a comment.
All files live under pytest's tmp_path.
"""

import asyncio
import json

import pytest
from pydantic import ValidationError

from wirefly.nodes.storage import NODES, FileIn, FileOut
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()


# ----------------------------------------------------------------- helpers


def payloads(h: NodeHarness) -> list:
    return [msg["payload"] for _, msg in h.sent]


def assert_schema_complete(cls) -> None:
    """Every config field has a title and a default (the editor form relies on both)."""
    props = cls.describe()["config"]["properties"]
    assert props, f"{cls.type} has no config fields"
    for name, prop in props.items():
        assert prop.get("title"), f"{cls.type}.{name} has no title"
        assert "default" in prop, f"{cls.type}.{name} has no default"


async def wait_until(pred, timeout: float = 1.0) -> None:
    """Poll until pred() is true; returns as soon as it is, so the happy path stays fast."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pred():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


# =================================================================== FileIn
# ---------------------------------------------------------- 1. metadata & schema


def test_file_in_metadata():
    d = FileIn.describe()
    assert d["type"] == "file-in"
    assert d["category"] == "storage"
    assert (d["inputs"], d["outputs"]) == (1, 1)
    assert d["outputLabels"] is None


def test_file_in_schema_and_defaults():
    assert_schema_complete(FileIn)
    cfg = FileIn.Config()
    assert (cfg.path, cfg.mode) == ("/data/input.txt", "text")


def test_storage_module_registers_both_nodes():
    assert NODES == [FileIn, FileOut]
    assert REG.get("file-in") is FileIn
    assert REG.get("file-out") is FileOut


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("mode", ["json", "TEXT", "", "line"])
def test_file_in_rejects_unknown_output_mode(mode):
    with pytest.raises(ValidationError):
        FileIn.Config.model_validate({"mode": mode})


@pytest.mark.parametrize("mode", ["text", "lines", "bytes"])
def test_file_in_accepts_every_output_mode(mode):
    assert FileIn.Config.model_validate({"mode": mode}).mode == mode


def test_file_in_path_must_be_text():
    with pytest.raises(ValidationError):
        FileIn.Config.model_validate({"path": 5})


def test_file_in_empty_path_is_accepted_at_config_time():
    # An empty path is only rejected when a message is read (see errors section).
    assert FileIn.Config.model_validate({"path": ""}).path == ""


# ---------------------------------------------------------- 3. happy path, every mode


async def test_file_in_text_reads_whole_file(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("hello", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input({"topic": "t"})
    assert h.sent == [(0, {"topic": "t", "payload": "hello"})]


async def test_file_in_text_keeps_unicode_and_trailing_newline(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("café ✓\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "text"})
    await h.input({})
    assert payloads(h) == ["café ✓\n"]


async def test_file_in_text_empty_file_gives_empty_string(tmp_path):
    f = tmp_path / "empty.txt"
    f.write_bytes(b"")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input({})
    assert payloads(h) == [""]


async def test_file_in_lines_emits_one_message_per_line(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("a\nb\nc\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({"topic": "t"})
    assert [m["payload"] for _, m in h.sent] == ["a", "b", "c"]
    assert h.sent[1][1]["parts"] == {"index": 1, "count": 3}
    assert h.sent[1][1]["topic"] == "t"


async def test_file_in_lines_numbers_parts_from_zero_with_total_count(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("x\ny\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({})
    assert [m["parts"] for _, m in h.sent] == [{"index": 0, "count": 2}, {"index": 1, "count": 2}]


async def test_file_in_lines_handles_crlf_and_missing_final_newline(tmp_path):
    f = tmp_path / "in.txt"
    f.write_bytes(b"first\r\nsecond\r\nlast")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({})
    assert payloads(h) == ["first", "second", "last"]


async def test_file_in_lines_keeps_blank_lines(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("a\n\nb\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({})
    assert payloads(h) == ["a", "", "b"]
    assert h.sent[1][1]["parts"] == {"index": 1, "count": 3}


async def test_file_in_bytes_mode_returns_raw_bytes(tmp_path):
    f = tmp_path / "in.bin"
    f.write_bytes(b"\x00\x01")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "bytes"})
    await h.input({})
    assert h.sent[0][1]["payload"] == b"\x00\x01"


async def test_file_in_bytes_mode_does_not_decode_utf8(tmp_path):
    f = tmp_path / "in.bin"
    f.write_bytes(b"\xff\xfe\x80")  # not valid UTF-8
    h = NodeHarness(FileIn, {"path": str(f), "mode": "bytes"})
    await h.input({})
    assert payloads(h) == [b"\xff\xfe\x80"]


async def test_file_in_bytes_mode_empty_file_gives_empty_bytes(tmp_path):
    f = tmp_path / "empty.bin"
    f.write_bytes(b"")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "bytes"})
    await h.input({})
    assert payloads(h) == [b""]


async def test_file_in_uses_msg_filename_when_present(tmp_path):
    configured = tmp_path / "configured.txt"
    configured.write_text("configured", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("other", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(configured)})
    await h.input({"filename": str(other)})
    assert h.sent[0][1]["payload"] == "other"


async def test_file_in_msg_filename_works_in_lines_mode(tmp_path):
    other = tmp_path / "other.txt"
    other.write_text("one\ntwo\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(tmp_path / "unused.txt"), "mode": "lines"})
    await h.input({"filename": str(other)})
    assert payloads(h) == ["one", "two"]


# ---------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize(
    "msg",
    [{}, {"payload": None}, {"payload": b"ignored"}, {"payload": {"nested": [1]}}, {"payload": "héllo"}],
    ids=["missing", "none", "bytes", "nested", "unicode"],
)
async def test_file_in_ignores_incoming_payload(tmp_path, msg):
    f = tmp_path / "in.txt"
    f.write_text("from disk", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input(msg)
    assert payloads(h) == ["from disk"]


async def test_file_in_none_filename_falls_back_to_configured_path(tmp_path):
    f = tmp_path / "configured.txt"
    f.write_text("configured", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input({"filename": None})
    assert payloads(h) == ["configured"]


async def test_file_in_empty_filename_falls_back_to_configured_path(tmp_path):
    f = tmp_path / "configured.txt"
    f.write_text("configured", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input({"filename": ""})
    assert payloads(h) == ["configured"]


async def test_file_in_text_reports_invalid_utf8_as_decode_error(tmp_path):
    f = tmp_path / "bad.txt"
    f.write_bytes(b"\xff\xfe")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "text"})
    with pytest.raises(UnicodeDecodeError):
        await h.input({})
    assert h.sent == []


async def test_file_in_lines_splits_only_on_newlines(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("a b\x0cc\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({})
    assert payloads(h) == ["a b\x0cc"]


# ---------------------------------------------------------- 5. message preservation


async def test_file_in_keeps_msgid_topic_and_extra_keys(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("data", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.input({"_msgid": "f1", "topic": "files/a", "payload": "old", "extra": {"k": 1}})
    assert h.sent == [(0, {"_msgid": "f1", "topic": "files/a", "payload": "data", "extra": {"k": 1}})]


async def test_file_in_lines_copies_keep_msgid_topic_and_extra_keys(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("a\nb\n", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({"_msgid": "f2", "topic": "files/b", "extra": "x"})
    assert all(m["_msgid"] == "f2" and m["topic"] == "files/b" and m["extra"] == "x" for _, m in h.sent)


async def test_file_in_sends_nothing_when_read_fails(tmp_path):
    h = NodeHarness(FileIn, {"path": str(tmp_path / "missing.txt")})
    with pytest.raises(FileNotFoundError):
        await h.input({})
    assert h.sent == []


async def test_file_in_lines_of_empty_file_sends_nothing(tmp_path):
    f = tmp_path / "empty.txt"
    f.write_bytes(b"")
    h = NodeHarness(FileIn, {"path": str(f), "mode": "lines"})
    await h.input({})
    assert h.sent == []


# ---------------------------------------------------------- 6. errors


async def test_file_in_missing_file_error_names_the_path(tmp_path):
    missing = tmp_path / "nope.txt"
    h = NodeHarness(FileIn, {"path": str(missing)})
    with pytest.raises(FileNotFoundError) as exc:
        await h.input({})
    assert str(missing) in str(exc.value)


async def test_file_in_directory_path_raises_os_error(tmp_path):
    h = NodeHarness(FileIn, {"path": str(tmp_path)})
    with pytest.raises(IsADirectoryError):
        await h.input({})


async def test_file_in_missing_file_error_is_reported_by_runtime(tmp_path):
    missing = tmp_path / "gone.txt"
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fin"]], payload="1"),
            nd("fin", "file-in", [[]], path=str(missing)),
            nd("catch", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    message = debug_entries(rt)[0]["value"]["error"]["message"]
    assert message.startswith("FileNotFoundError") and "gone.txt" in message
    await rt.stop()


# ---------------------------------------------------------- 7. status
# Not applicable: FileIn never calls status(); nothing to set or clear.


# ---------------------------------------------------------- 8. lifecycle


async def test_file_in_start_stop_start_keeps_reading(tmp_path):
    f = tmp_path / "in.txt"
    f.write_text("v", encoding="utf-8")
    h = NodeHarness(FileIn, {"path": str(f)})
    await h.start()
    await h.stop()
    await h.start()
    await h.input({})
    assert payloads(h) == ["v"]
    await h.stop()


# ---------------------------------------------------------- 9. timing
# Not applicable: FileIn has no timers; reads run in a worker thread and are awaited.


# ---------------------------------------------------------- 10. integration


async def test_file_in_in_runtime_reads_file_written_by_file_out(tmp_path):
    path = tmp_path / "round.txt"
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fout"]], payload='"hello"'),
            nd("fout", "file-out", [["fin"]], path=str(path), mode="overwrite", newline=False),
            nd("fin", "file-in", [["dbg"]], path=str(path), mode="text"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert path.read_text(encoding="utf-8") == "hello"
    assert debug_entries(rt)[0]["value"]["payload"] == "hello"
    await rt.stop()


# =================================================================== FileOut
# ---------------------------------------------------------- 1. metadata & schema


def test_file_out_metadata():
    d = FileOut.describe()
    assert d["type"] == "file-out"
    assert d["category"] == "storage"
    assert (d["inputs"], d["outputs"]) == (1, 1)


def test_file_out_schema_and_defaults():
    assert_schema_complete(FileOut)
    cfg = FileOut.Config()
    assert (cfg.path, cfg.mode, cfg.newline) == ("/data/log.csv", "append", True)


# ---------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("mode", ["write", "APPEND", "", "truncate"])
def test_file_out_rejects_unknown_action(mode):
    with pytest.raises(ValidationError):
        FileOut.Config.model_validate({"mode": mode})


@pytest.mark.parametrize("mode", ["append", "overwrite", "delete"])
def test_file_out_accepts_every_action(mode):
    assert FileOut.Config.model_validate({"mode": mode}).mode == mode


def test_file_out_newline_must_be_boolean():
    with pytest.raises(ValidationError):
        FileOut.Config.model_validate({"newline": "maybe"})


def test_file_out_path_must_be_text():
    with pytest.raises(ValidationError):
        FileOut.Config.model_validate({"path": ["a"]})


# ---------------------------------------------------------- 3. happy path, every mode


async def test_file_out_append_adds_lines_and_forwards_message(tmp_path):
    f = tmp_path / "log.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append"})
    first = {"payload": "a"}
    await h.input(first)
    await h.input({"payload": {"x": 1}})
    assert f.read_text(encoding="utf-8") == 'a\n{"x": 1}\n'
    assert h.sent[0] == (0, first)


async def test_file_out_append_keeps_existing_content(tmp_path):
    f = tmp_path / "log.txt"
    f.write_text("before\n", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append"})
    await h.input({"payload": "after"})
    assert f.read_text(encoding="utf-8") == "before\nafter\n"


async def test_file_out_append_without_newline_concatenates(tmp_path):
    f = tmp_path / "raw.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append", "newline": False})
    await h.input({"payload": "ab"})
    await h.input({"payload": "cd"})
    assert f.read_text(encoding="utf-8") == "abcd"


async def test_file_out_overwrite_replaces_content(tmp_path):
    f = tmp_path / "log.txt"
    f.write_text("old", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite"})
    await h.input({"payload": "new"})
    assert f.read_text(encoding="utf-8") == "new\n"


async def test_file_out_overwrite_keeps_only_the_last_message(tmp_path):
    f = tmp_path / "log.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": False})
    await h.input({"payload": "first"})
    await h.input({"payload": "second"})
    assert f.read_text(encoding="utf-8") == "second"


async def test_file_out_overwrite_creates_a_missing_file(tmp_path):
    f = tmp_path / "new.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite"})
    await h.input({"payload": 7})
    assert f.read_text(encoding="utf-8") == "7\n"


async def test_file_out_writes_bytes_as_is_and_creates_parent_dirs(tmp_path):
    f = tmp_path / "sub" / "dir" / "data.bin"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": True})
    await h.input({"payload": b"\x00\x01"})
    assert f.read_bytes() == b"\x00\x01"


async def test_file_out_bytes_never_get_a_newline_appended(tmp_path):
    f = tmp_path / "data.bin"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append", "newline": True})
    await h.input({"payload": b"\x01"})
    await h.input({"payload": b""})
    assert f.read_bytes() == b"\x01"


async def test_file_out_append_creates_missing_parent_directories(tmp_path):
    f = tmp_path / "a" / "b" / "log.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append"})
    await h.input({"payload": "deep"})
    assert f.read_text(encoding="utf-8") == "deep\n"


async def test_file_out_dict_and_list_payloads_are_written_as_json(tmp_path):
    f = tmp_path / "log.json"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": False})
    await h.input({"payload": {"a": True, "b": None, "c": [1, 2.5]}})
    assert json.loads(f.read_text(encoding="utf-8")) == {"a": True, "b": None, "c": [1, 2.5]}


async def test_file_out_json_text_is_valid_and_round_trips_unicode(tmp_path):
    f = tmp_path / "log.json"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": False})
    await h.input({"payload": {"city": "Zürich"}})
    assert json.loads(f.read_text(encoding="utf-8")) == {"city": "Zürich"}


@pytest.mark.parametrize(
    "payload, expected",
    [
        ("text", "text\n"),
        ("héllo ✓", "héllo ✓\n"),
        (5, "5\n"),
        (1.5, "1.5\n"),
        ("", "\n"),
        pytest.param(None, "null\n"),
        pytest.param(True, "true\n"),
        pytest.param(False, "false\n"),
    ],
    ids=["text", "unicode", "int", "float", "empty", "none", "true", "false"],
)
async def test_file_out_scalar_payload_text(tmp_path, payload, expected):
    f = tmp_path / "scalar.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite"})
    await h.input({"payload": payload})
    assert f.read_text(encoding="utf-8") == expected


async def test_file_out_empty_text_without_newline_creates_empty_file(tmp_path):
    f = tmp_path / "empty.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": False})
    await h.input({"payload": ""})
    assert f.exists() and f.read_bytes() == b""


async def test_file_out_delete_removes_file_and_tolerates_missing(tmp_path):
    f = tmp_path / "log.txt"
    f.write_text("x", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(f), "mode": "delete"})
    await h.input({"payload": "ignored"})
    assert not f.exists()
    await h.input({"payload": "ignored"})
    assert [out for out, _ in h.sent] == [0, 0]


async def test_file_out_delete_removes_nothing_else(tmp_path):
    keep = tmp_path / "keep.txt"
    keep.write_text("k", encoding="utf-8")
    victim = tmp_path / "victim.txt"
    victim.write_text("v", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(victim), "mode": "delete"})
    await h.input({})
    assert keep.read_text(encoding="utf-8") == "k"
    assert not victim.exists()


# ---------------------------------------------------------- 4. input edge cases


async def test_file_out_writes_unicode_text_as_utf8(tmp_path):
    f = tmp_path / "u.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "overwrite", "newline": False})
    await h.input({"payload": "naïve ✓"})
    assert f.read_bytes() == "naïve ✓".encode("utf-8")


async def test_file_out_delete_ignores_payload_type(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(f), "mode": "delete"})
    await h.input({"payload": {"not": "used"}})
    assert not f.exists()


# ---------------------------------------------------------- 5. message preservation


async def test_file_out_keeps_msgid_topic_and_extra_keys(tmp_path):
    f = tmp_path / "log.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append"})
    msg = {"_msgid": "o1", "topic": "log/a", "payload": "row", "extra": [1]}
    await h.input(msg)
    assert h.sent == [(0, msg)]


async def test_file_out_delete_still_forwards_the_message(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("x", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(f), "mode": "delete"})
    msg = {"_msgid": "o2", "topic": "t", "payload": "ignored"}
    await h.input(msg)
    assert h.sent == [(0, msg)]


async def test_file_out_sends_nothing_when_the_write_fails(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("i am a file", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(blocker / "log.txt"), "mode": "append"})
    with pytest.raises(OSError):
        await h.input({"payload": "x"})
    assert h.sent == []


# ---------------------------------------------------------- 6. errors


async def test_file_out_parent_that_is_a_file_raises_os_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("i am a file", encoding="utf-8")
    h = NodeHarness(FileOut, {"path": str(blocker / "log.txt"), "mode": "append"})
    with pytest.raises(OSError):
        await h.input({"payload": "x"})


async def test_file_out_directory_path_raises_os_error(tmp_path):
    h = NodeHarness(FileOut, {"path": str(tmp_path), "mode": "overwrite"})
    with pytest.raises(IsADirectoryError):
        await h.input({"payload": "x"})


async def test_file_out_write_error_is_reported_by_runtime(tmp_path):
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fout"]], payload='"x"'),
            nd("fout", "file-out", [[]], path=str(tmp_path), mode="overwrite"),
            nd("catch", "catch", [["dbg"]]),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 1)
    assert debug_entries(rt)[0]["value"]["error"]["source"]["id"] == "fout"
    await rt.stop()


# ---------------------------------------------------------- 7. status
# Not applicable: FileOut never calls status(); nothing to set or clear.


# ---------------------------------------------------------- 8. lifecycle


async def test_file_out_start_stop_start_keeps_writing(tmp_path):
    f = tmp_path / "log.txt"
    h = NodeHarness(FileOut, {"path": str(f), "mode": "append", "newline": False})
    await h.start()
    await h.input({"payload": "a"})
    await h.stop()
    await h.start()
    await h.input({"payload": "b"})
    await h.stop()
    assert f.read_text(encoding="utf-8") == "ab"


# ---------------------------------------------------------- 9. timing
# Not applicable: FileOut has no timers. Writes are awaited in a worker thread and the
# runtime processes one message at a time per node, so writes never interleave.


# ---------------------------------------------------------- 10. integration


async def test_file_out_in_runtime_appends_each_message_and_forwards_it(tmp_path):
    path = tmp_path / "events.log"
    rt = Runtime(REG)
    await rt.deploy(
        flow(
            nd("inj", "inject", [["fout"]], payload='{"id": 7}'),
            nd("fout", "file-out", [["dbg"]], path=str(path), mode="append"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("inj")
    rt.inject("inj")
    await wait_until(lambda: len(debug_entries(rt)) == 2)
    assert path.read_text(encoding="utf-8") == '{"id": 7}\n{"id": 7}\n'
    await rt.stop()


# ------------------------------------------------ review regressions


async def test_a_lone_surrogate_does_not_fail_the_write(tmp_path):
    target = tmp_path / "out.txt"
    h = NodeHarness(FileOut, {"path": str(target), "mode": "overwrite"})
    await h.input({"payload": "ok \ud800 end"})
    await h.input({"payload": json.loads('{"a": "\\ud800"}')})
    assert target.exists()


async def test_lines_do_not_share_nested_objects(tmp_path):
    source = tmp_path / "in.txt"
    source.write_text("a\nb\nc\n")
    h = NodeHarness(FileIn, {"path": str(source), "mode": "lines"})
    await h.input({"meta": {"k": 1}})
    metas = [m["meta"] for _, m in h.sent]
    assert len(metas) == 3 and len({id(m) for m in metas}) == 3


async def test_file_in_reads_the_file_a_watch_node_reports(tmp_path, monkeypatch):
    from wirefly.nodes.watch import Watch

    monkeypatch.chdir(tmp_path)  # not the watched folder: a bare file name would be looked up here
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    watch = NodeHarness(Watch, {"path": str(inbox)})
    await watch.start()
    await asyncio.sleep(0.3)
    (inbox / "a.txt").write_text("hello")
    for _ in range(300):
        if watch.sent:
            break
        await asyncio.sleep(0.02)
    await watch.stop()
    reader = NodeHarness(FileIn, {"mode": "text"})
    await reader.input(watch.sent[0][1])
    assert reader.sent[0][1]["payload"] == "hello"
