"""Tests for the second batch of desktop nodes (wirefly.desktop.nodes): Ask, Session, Open, KeepAwake,
ActiveApp, Idle, Power, MediaControl, NowPlaying. The first batch (Hotkey, Notify, Clipboard,
ClipboardWatch) is tested in test_nodes.py.

Nothing touches the real OS. A node reaches the OS only through `system_of(runtime)`, which returns
`runtime.services["desktop"]`: every test puts a `FakeSystem` there before the node starts (see the
`make_node` fixture). The event sources are real `wirefly.desktop.sources.Feed` objects whose source
never ends: a test drives them as the real sources do, with `set_current` (the state at start),
`emit` (a change) and `_failed` (an OS error).

Sections follow the checklist in tests/README.md. An item that does not apply to a node is noted
in a comment at the top of its section.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from wirefly.desktop.dialogs import Answer
from wirefly.desktop.nodes import (
    NODES,
    ActiveApp,
    Ask,
    Idle,
    KeepAwake,
    MediaControl,
    NowPlaying,
    Open,
    Power,
    Session,
)
from wirefly.desktop.sources import MEDIA_COMMANDS, Feed
from wirefly.desktop.system import DesktopError
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()
REG.register_all(NODES)


# ----------------------------------------------------------------- fakes


async def never_ends(feed: Feed) -> None:
    """The source of every fake feed: it runs until the last node stops listening to it."""
    await asyncio.Event().wait()


class FakeDialogs:
    """`ask` records its arguments, then answers with `answer` or raises `error`.

    With `hold` set, a question stays open until the test calls `finish(index, answer)`: a user who
    takes time. Several questions can then be open at once; `pending` lists them in the order asked.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer = Answer(0, None)
        self.error: BaseException | None = None
        self.hold = False
        self.pending: list[asyncio.Future[Answer]] = []

    async def ask(self, title: str, message: str, buttons: list[str], text_input: bool, default: str, timeout: float) -> Answer:
        self.calls.append(
            {"title": title, "message": message, "buttons": buttons, "text_input": text_input, "default": default, "timeout": timeout}
        )
        if self.error is not None:
            raise self.error
        if not self.hold:
            return self.answer
        future: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self.pending.append(future)
        return await future

    def finish(self, index: int, answer: Answer) -> None:
        future = self.pending[index]
        if not future.done():  # a question whose node was stopped is already cancelled
            future.set_result(answer)


class FakeIdle:
    """`watch` records the delay and both callbacks, and returns a handle; `error` makes it refuse."""

    def __init__(self) -> None:
        self.watches: list[dict[str, Any]] = []  # one entry per watch call
        self.unwatched: list[int] = []
        self.error: BaseException | None = None

    async def watch(self, seconds: float, on_idle: Callable[[], None], on_active: Callable[[], None]) -> int:
        if self.error is not None:
            raise self.error
        handle = len(self.watches) + 1
        self.watches.append({"seconds": seconds, "on_idle": on_idle, "on_active": on_active, "handle": handle})
        return handle

    async def unwatch(self, handle: int) -> None:
        self.unwatched.append(handle)


class FakeInhibitor:
    """`start` and `stop` are recorded in `calls`; `error` makes `start` refuse, as systemd-inhibit does."""

    def __init__(self, error: BaseException | None) -> None:
        self.error = error
        self.calls: list[tuple[Any, ...]] = []  # ("start", what, reason) or ("stop",)
        self.active = False

    async def start(self, what: str, reason: str = "") -> None:
        self.calls.append(("start", what, reason))
        if self.error is not None:
            raise self.error
        self.active = True

    async def stop(self) -> None:
        self.calls.append(("stop",))
        self.active = False


class FakeMpris:
    """`control` records (command, player) and answers with the name of the player; `now` is what the
    player is doing. `error` makes both calls fail."""

    def __init__(self) -> None:
        self.controls: list[tuple[str, str]] = []
        self.asked: list[str] = []  # the player of each now_playing call
        self.now: dict[str, Any] = {"player": "spotify", "status": "Playing", "title": "Song", "artist": "", "album": ""}
        self.player = "spotify"
        self.error: BaseException | None = None

    async def control(self, command: str, player: str = "") -> str:
        self.controls.append((command, player))
        if self.error is not None:
            raise self.error
        if command not in MEDIA_COMMANDS:
            raise DesktopError(f"unknown media command {command!r}: use {', '.join(MEDIA_COMMANDS)}")
        return self.player

    async def now_playing(self, player: str = "") -> dict[str, Any]:
        self.asked.append(player)
        if self.error is not None:
            raise self.error
        return dict(self.now)


class FakeSystem:
    """The OS features of the second batch of desktop nodes, faked. Feeds are real and stored: the same
    object is returned on each call, so a test can drive it."""

    def __init__(self) -> None:
        self.session_feed = Feed("session events", never_ends, dedupe=False)  # as the logind source sets it
        self.app_feed = Feed("active app", never_ends)
        self.power_feed = Feed("power status", never_ends)
        self.playing_feed = Feed("now playing", never_ends)
        self.now_playing_players: list[str] = []  # the player argument of each now_playing() call
        self.idle_monitor = FakeIdle()
        self.media = FakeMpris()
        self.inhibitors: list[FakeInhibitor] = []
        self.inhibitor_error: BaseException | None = None  # given to every inhibitor created
        self.opened: list[str] = []
        self.open_error: BaseException | None = None
        self.failing: dict[str, DesktopError] = {}  # accessor name → the error it raises
        self._dialogs: FakeDialogs | None = FakeDialogs()

    def no_dialog_window(self) -> None:
        """No Wirefly desktop window (the server, or the error path of Ask)."""
        self._dialogs = None

    def _check(self, name: str) -> None:
        if name in self.failing:
            raise self.failing[name]

    @property
    def dialogs(self) -> FakeDialogs:
        if self._dialogs is None:
            raise DesktopError("dialogs need the Wirefly desktop window")
        return self._dialogs

    def session(self) -> Feed:
        self._check("session")
        return self.session_feed

    def active_app(self) -> Feed:
        self._check("active_app")
        return self.app_feed

    def power(self) -> Feed:
        self._check("power")
        return self.power_feed

    def now_playing(self, player: str = "") -> Feed:
        self._check("now_playing")
        self.now_playing_players.append(player)
        return self.playing_feed

    def idle(self) -> FakeIdle:
        return self.idle_monitor

    def inhibitor(self) -> FakeInhibitor:
        inhibitor = FakeInhibitor(self.inhibitor_error)
        self.inhibitors.append(inhibitor)
        return inhibitor

    async def open(self, target: str) -> None:
        self.opened.append(target)
        if self.open_error is not None:
            raise self.open_error

    def mpris(self) -> FakeMpris:
        self._check("mpris")
        return self.media


@pytest.fixture
async def make_node():
    """NodeHarness factory. The fake OS is in `services` before the node can start; all nodes are stopped at the end."""
    made: list[NodeHarness] = []

    def make(cls: type, config: dict[str, Any] | None = None, system: FakeSystem | None = None) -> NodeHarness:
        h = NodeHarness(cls, config)
        h.rt.services["desktop"] = system if system is not None else FakeSystem()
        made.append(h)
        return h

    yield make
    for h in made:
        await h.stop()


# ----------------------------------------------------------------- helpers

# (payload, text the node should produce): the same text rules as the Notify and Clipboard nodes
TEXT_CASES: list[tuple[Any, str]] = [
    ("hello", "hello"),
    ("", ""),
    (None, ""),
    (b"caf\xc3\xa9", "café"),
    (bytearray(b"ok"), "ok"),
    (b"\xff\xfe", "��"),  # not UTF-8: replaced, never an exception
    (42, "42"),
    (21.5, "21.5"),
    (True, "true"),
    (float("nan"), "null"),  # NaN is not JSON
    ([1, "x", None], '[1, "x", null]'),
    ({"a": 1, "b": [1, 2]}, '{"a": 1, "b": [1, 2]}'),
    ({"raw": b"\xff"}, '{"raw": "/w=="}'),  # bytes nested in an object: base64 when not UTF-8
    ("température ☃", "température ☃"),
]

SESSION_EVENTS = ["lock", "unlock", "sleep", "wake"]
COMMANDS = ["play-pause", "play", "pause", "next", "previous", "stop"]
TRUTHY = [True, 1, "on", "yes", " TRUE "]
FALSY = [False, 0, "", "off", "no", "false", "0", None]


async def until(pred: Callable[[], Any], timeout: float = 0.5) -> None:
    """Poll `pred` until true; only a broken test waits the full timeout."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() > end:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.001)


def section(md: str, title: str) -> str | None:
    m = re.search(rf"^### {title}\s*$(.*?)(?=^### |\Z)", md, re.MULTILINE | re.DOTALL)
    return m.group(1) if m else None


def power(source: str = "ac", level: int | None = 100, charging: bool | None = None, state: str | None = None) -> dict[str, Any]:
    return {"source": source, "level": level, "charging": charging, "state": state}


def app(name: str, title: str = "") -> dict[str, str]:
    return {"app": name, "title": title}


def playing(status: str = "Playing", title: str = "Song", player: str = "spotify") -> dict[str, Any]:
    return {"player": player, "status": status, "title": title, "artist": "", "album": ""}


# ------------------------------------------------ 1. metadata & schema

METADATA = [
    (Ask, "desktop-ask", "Ask", 1, 2),
    (Session, "desktop-session", "Session", 0, 1),
    (Open, "desktop-open", "Open", 1, 1),
    (KeepAwake, "desktop-keep-awake", "Keep awake", 1, 0),
    (ActiveApp, "desktop-active-app", "Active app", 1, 1),
    (Idle, "desktop-idle", "Idle", 0, 1),
    (Power, "desktop-power", "Power", 1, 1),
    (MediaControl, "desktop-media", "Media control", 1, 1),
    (NowPlaying, "desktop-now-playing", "Now playing", 1, 1),
]
NODE_CLASSES = [m[0] for m in METADATA]


@pytest.mark.parametrize(("cls", "type_", "label", "inputs", "outputs"), METADATA, ids=[m[1] for m in METADATA])
def test_describe(cls: type, type_: str, label: str, inputs: int, outputs: int) -> None:
    d = cls.describe()
    assert (d["type"], d["label"], d["category"]) == (type_, label, "desktop")
    assert (d["inputs"], d["outputs"], d["widget"]) == (inputs, outputs, None)
    assert d["config"] == cls.Config.model_json_schema()


def test_only_ask_names_its_outputs() -> None:
    assert Ask.describe()["outputLabels"] == ["answer", "no answer"]
    assert all(cls.describe()["outputLabels"] is None for cls in NODE_CLASSES if cls is not Ask)


def test_the_nine_nodes_are_registered_for_the_desktop_app() -> None:
    assert all(cls in NODES for cls in NODE_CLASSES)
    assert all(REG.get(cls.type) is cls for cls in NODE_CLASSES)


@pytest.mark.parametrize("cls", NODE_CLASSES, ids=lambda c: c.type)
def test_every_schema_field_has_a_title_and_a_default(cls: type) -> None:
    props = cls.Config.model_json_schema()["properties"]
    assert "name" in props
    for field, prop in props.items():
        assert prop.get("title"), f"{field} has no title"
        assert "default" in prop, f"{field} has no default"


@pytest.mark.parametrize("cls", NODE_CLASSES, ids=lambda c: c.type)
def test_default_config_is_valid(cls: type) -> None:
    assert cls.Config().name == ""


def test_defaults_are_the_documented_ones() -> None:
    ask = Ask.Config()
    assert (ask.title, ask.message, ask.buttons, ask.text_input, ask.default_text, ask.timeout) == ("", "", "OK, Cancel", False, "", 0)
    s = Session.Config()
    assert (s.lock, s.unlock, s.sleep, s.wake) == (True, True, True, True)
    assert Open.Config().target == ""
    assert (KeepAwake.Config().what, KeepAwake.Config().reason) == ("sleep", "")
    assert ActiveApp.Config().titles is False
    assert Idle.Config().minutes == 5
    assert Power.Config().step == 10
    assert (MediaControl.Config().command, MediaControl.Config().player) == ("play-pause", "")
    assert NowPlaying.Config().player == ""


# ------------------------------------------------ 2. config validation
# Every option of the nine nodes is checked here: bounds at both ends, enum values, types.


@pytest.mark.parametrize("buttons", ["OK", "a,,b", "a, b, c, d", "x" * 40, "ok, " + "y" * 40])
def test_ask_one_to_four_labels_of_40_characters_are_accepted(buttons: str) -> None:
    assert Ask.Config(buttons=buttons).buttons == buttons


@pytest.mark.parametrize("buttons", ["", " , ", "a, b, c, d, e", "x" * 41, "ok, " + "y" * 41])
def test_ask_buttons_outside_the_bounds_are_rejected(buttons: str) -> None:
    with pytest.raises(ValidationError):
        Ask.Config(buttons=buttons)


def test_ask_button_error_messages_are_clear() -> None:
    with pytest.raises(ValidationError, match="between 1 and 4 buttons"):
        Ask.Config(buttons="a, b, c, d, e")
    with pytest.raises(ValidationError, match="at most 40 characters"):
        Ask.Config(buttons="x" * 41)


@pytest.mark.parametrize("timeout", [0, 0.5, 86400])
def test_ask_timeout_bounds_are_accepted(timeout: float) -> None:
    assert Ask.Config(timeout=timeout).timeout == timeout


@pytest.mark.parametrize("timeout", [-1, 86401, "soon"])
def test_ask_timeout_out_of_bounds_or_not_a_number_is_rejected(timeout: Any) -> None:
    with pytest.raises(ValidationError):
        Ask.Config(timeout=timeout)


@pytest.mark.parametrize(("field", "limit"), [("title", 200), ("message", 5000), ("default_text", 2000)])
def test_ask_text_limits_are_accepted_and_exceeded_ones_rejected(field: str, limit: int) -> None:
    assert getattr(Ask.Config(**{field: "x" * limit}), field) == "x" * limit
    with pytest.raises(ValidationError):
        Ask.Config(**{field: "x" * (limit + 1)})


def test_ask_text_field_must_be_a_boolean() -> None:
    with pytest.raises(ValidationError):
        Ask.Config(text_input=["yes"])


@pytest.mark.parametrize("field", SESSION_EVENTS)
def test_session_options_must_be_booleans(field: str) -> None:
    with pytest.raises(ValidationError):
        Session.Config(**{field: ["yes"]})


@pytest.mark.parametrize("target", ["", "x" * 4096])
def test_open_target_up_to_the_limit_is_accepted(target: str) -> None:
    assert Open.Config(target=target).target == target


def test_open_target_over_the_limit_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Open.Config(target="x" * 4097)


@pytest.mark.parametrize("what", ["sleep", "screen"])
def test_keep_awake_accepts_both_modes(what: str) -> None:
    assert KeepAwake.Config(what=what).what == what


@pytest.mark.parametrize("what", ["suspend", "Sleep", "", None])
def test_keep_awake_unknown_mode_is_rejected(what: Any) -> None:
    with pytest.raises(ValidationError):
        KeepAwake.Config(what=what)


def test_keep_awake_reason_limit() -> None:
    assert len(KeepAwake.Config(reason="x" * 200).reason) == 200
    with pytest.raises(ValidationError):
        KeepAwake.Config(reason="x" * 201)


def test_active_app_titles_must_be_a_boolean() -> None:
    with pytest.raises(ValidationError):
        ActiveApp.Config(titles=["yes"])


@pytest.mark.parametrize("minutes", [0.1, 5, 1440])
def test_idle_minutes_bounds_are_accepted(minutes: float) -> None:
    assert Idle.Config(minutes=minutes).minutes == minutes


@pytest.mark.parametrize("minutes", [0, 0.09, 1441, "soon"])
def test_idle_minutes_out_of_bounds_or_not_a_number_is_rejected(minutes: Any) -> None:
    with pytest.raises(ValidationError):
        Idle.Config(minutes=minutes)


@pytest.mark.parametrize("step", [1, 10, 100])
def test_power_step_bounds_are_accepted(step: int) -> None:
    assert Power.Config(step=step).step == step


@pytest.mark.parametrize("step", [0, 101, 2.5, "ten"])
def test_power_step_out_of_bounds_or_not_an_integer_is_rejected(step: Any) -> None:
    with pytest.raises(ValidationError):
        Power.Config(step=step)


@pytest.mark.parametrize("command", [*COMMANDS, "from payload"])
def test_every_media_command_is_accepted(command: str) -> None:
    assert MediaControl.Config(command=command).command == command


@pytest.mark.parametrize("command", ["Play", "fly", "", None, "play_pause"])
def test_unknown_media_command_is_rejected(command: Any) -> None:
    with pytest.raises(ValidationError):
        MediaControl.Config(command=command)


@pytest.mark.parametrize(("cls", "limit"), [(MediaControl, 100), (NowPlaying, 100)])
def test_player_limit(cls: type, limit: int) -> None:
    assert len(cls.Config(player="x" * limit).player) == limit
    with pytest.raises(ValidationError):
        cls.Config(player="x" * (limit + 1))


# ------------------------------------------------ 3. happy path, every mode


@pytest.mark.parametrize(
    ("buttons", "index", "label"),
    [("OK, Cancel", 0, "OK"), ("OK, Cancel", 1, "Cancel"), ("Yes, No, Later", 2, "Later"), ("Only", 0, "Only")],
)
async def test_the_button_pressed_gives_its_label_and_index(make_node, buttons: str, index: int, label: str) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(index, None)
    h = make_node(Ask, {"buttons": buttons}, fake)
    await h.start()
    await h.input({"payload": "Go?"})
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["payload"], msg["button"]) == (0, label, index)


async def test_the_dialog_gets_the_title_message_buttons_and_options(make_node) -> None:
    fake = FakeSystem()
    config = {"title": "Confirm", "message": "Sure?", "buttons": "Yes, No", "text_input": True, "default_text": "draft", "timeout": 30}
    h = make_node(Ask, config, fake)
    await h.start()
    await h.input({"payload": "ignored: the Message setting wins"})
    await until(lambda: fake.dialogs.calls)
    assert fake.dialogs.calls == [
        {"title": "Confirm", "message": "Sure?", "buttons": ["Yes", "No"], "text_input": True, "default": "draft", "timeout": 30}
    ]


async def test_the_text_typed_is_sent_as_answer(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(0, "typed here")
    h = make_node(Ask, {"text_input": True}, fake)
    await h.start()
    await h.input({"payload": "Name?"})
    await until(lambda: h.sent)
    assert h.sent[0][1]["answer"] == "typed here"


async def test_an_empty_text_field_gives_an_empty_answer(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(0, None)  # the window sent no text at all
    h = make_node(Ask, {"text_input": True}, fake)
    await h.start()
    await h.input({"payload": "Name?"})
    await until(lambda: h.sent)
    assert h.sent[0][1]["answer"] == ""


async def test_without_the_text_field_there_is_no_answer_key(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(0, "ignored")
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"payload": "Go?"})
    await until(lambda: h.sent)
    assert "answer" not in h.sent[0][1]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [(Answer(None, None, "timeout"), "timeout"), (Answer(None, None, "closed"), "closed"), (Answer(None, None), "closed")],
    ids=["timeout", "closed", "no-reason-is-closed"],
)
async def test_no_answer_goes_to_output_one_with_the_reason(make_node, answer: Answer, reason: str) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = answer
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"payload": "Go?"})
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["reason"], msg["payload"]) == (1, reason, "Go?")
    assert "button" not in msg


async def test_several_questions_can_be_open_at_once(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.hold = True
    h = make_node(Ask, {"buttons": "Yes, No"}, fake)
    await h.start()
    await h.input({"_msgid": "q1", "payload": "first?"})
    await h.input({"_msgid": "q2", "payload": "second?"})
    await until(lambda: len(fake.dialogs.pending) == 2)
    fake.dialogs.finish(1, Answer(1, None))  # the second question is answered first
    await until(lambda: len(h.sent) == 1)
    fake.dialogs.finish(0, Answer(0, None))
    await until(lambda: len(h.sent) == 2)
    assert [(out, m["_msgid"], m["payload"]) for out, m in h.sent] == [(0, "q2", "No"), (0, "q1", "Yes")]


async def test_session_sends_the_event_with_the_node_name_as_topic(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {"name": "screen"}, fake)
    await h.start()
    fake.session_feed.emit("lock")
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["payload"], msg["topic"]) == (0, "lock", "screen")


@pytest.mark.parametrize("event", SESSION_EVENTS)
async def test_each_event_is_sent_under_its_own_name(make_node, event: str) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    fake.session_feed.emit(event)
    await until(lambda: h.sent)
    assert h.sent[0][1]["payload"] == event


@pytest.mark.parametrize("event", SESSION_EVENTS)
async def test_an_event_switched_off_is_not_sent_and_the_others_are(make_node, event: str) -> None:
    fake = FakeSystem()
    h = make_node(Session, {event: False}, fake)
    await h.start()
    other = next(e for e in SESSION_EVENTS if e != event)
    fake.session_feed.emit(event)
    fake.session_feed.emit(other)
    await until(lambda: h.sent)
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == [other]


async def test_repeated_events_are_each_sent(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    for event in ["sleep", "wake", "sleep", "wake"]:  # a flapping suspend is a real sequence
        fake.session_feed.emit(event)
    await until(lambda: len(h.sent) == 4)
    assert [m["payload"] for _, m in h.sent] == ["sleep", "wake", "sleep", "wake"]


async def test_open_sends_the_message_on_once_the_application_is_launched(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "https://example.com/docs"})
    assert fake.opened == ["https://example.com/docs"]
    assert [(out, m["payload"]) for out, m in h.sent] == [(0, "https://example.com/docs")]


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "mailto:someone@example.com", "tel:+33123456789"])
async def test_urls_are_opened_as_they_are(make_node, url: str) -> None:
    fake = FakeSystem()
    h = make_node(Open, {"target": url}, fake)
    await h.start()
    await h.input({"payload": "ignored"})
    assert fake.opened == [url]


async def test_the_target_setting_wins_over_the_payload(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {"target": "https://configured.example"}, fake)
    await h.start()
    await h.input({"payload": "https://payload.example"})
    assert fake.opened == ["https://configured.example"]


async def test_the_payload_is_used_when_the_target_is_empty(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "mailto:a@b"})
    assert fake.opened == ["mailto:a@b"]


async def test_surrounding_spaces_are_stripped_from_the_target(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "  \n https://example.com \t "})
    assert fake.opened == ["https://example.com"]


async def test_a_relative_path_is_resolved_against_the_current_folder(make_node, tmp_path, monkeypatch) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    monkeypatch.chdir(tmp_path)
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "sub/../notes.txt"})
    assert fake.opened == [str((tmp_path / "notes.txt").resolve())]


async def test_a_relative_target_setting_is_resolved_the_same_way(make_node, tmp_path, monkeypatch) -> None:
    (tmp_path / "notes.txt").write_text("x")
    monkeypatch.chdir(tmp_path)
    fake = FakeSystem()
    h = make_node(Open, {"target": "notes.txt"}, fake)
    await h.start()
    await h.input({"payload": "ignored"})
    assert fake.opened == [str((tmp_path / "notes.txt").resolve())]


async def test_tilde_is_the_home_folder(make_node, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Documents").mkdir()
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "~/Documents"})
    assert fake.opened == [str((tmp_path / "Documents").resolve())]


async def test_a_folder_is_opened_like_a_file(make_node, tmp_path) -> None:
    folder = tmp_path / "projects"
    folder.mkdir()
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": str(folder)})
    assert fake.opened == [str(folder.resolve())]


async def test_keep_awake_starts_the_inhibitor_with_the_default_reason(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": True})
    assert fake.inhibitors[0].calls == [("start", "sleep", "Wirefly flow")]
    assert h.status == {"color": "green", "text": "keeping awake"}


async def test_keep_awake_prevents_the_screen_turning_off_when_asked(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {"what": "screen", "reason": "Backup running"}, fake)
    await h.start()
    await h.input({"payload": "on"})
    assert fake.inhibitors[0].calls == [("start", "screen", "Backup running")]


async def test_keep_awake_releases_on_a_falsy_payload(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": 1})
    await h.input({"payload": "off"})
    assert fake.inhibitors[0].calls == [("start", "sleep", "Wirefly flow"), ("stop",)]
    assert h.status == {"color": "grey", "text": "off"}


async def test_active_app_sends_a_change_of_application(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty", "~"))
    h = make_node(ActiveApp, {"name": "focus"}, fake)
    await h.start()
    value = app("firefox", "Docs")
    fake.app_feed.emit(value)
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["payload"], msg["topic"]) == (0, app("firefox", "Docs"), "focus")


async def test_active_app_title_only_change_is_not_sent_by_default(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty", "~"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    fake.app_feed.emit(app("kitty", "vim"))
    await h.wait(0.01)
    assert h.sent == []


async def test_active_app_title_change_is_sent_with_titles_on(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty", "~"))
    h = make_node(ActiveApp, {"titles": True}, fake)
    await h.start()
    fake.app_feed.emit(app("kitty", "vim"))
    await until(lambda: h.sent)
    assert h.sent[0][1]["payload"] == app("kitty", "vim")


async def test_idle_sends_idle_then_active(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {"name": "away"}, fake)
    await h.start()
    watch = fake.idle_monitor.watches[0]
    watch["on_idle"]()
    watch["on_active"]()
    await until(lambda: len(h.sent) == 2)
    assert [(out, m["payload"], m["topic"]) for out, m in h.sent] == [(0, "idle", "away"), (0, "active", "away")]


async def test_power_sends_a_change_of_source(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 50))
    h = make_node(Power, {"name": "plug"}, fake)
    await h.start()
    fake.power_feed.emit(power("battery", 50, charging=False, state="discharging"))
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["topic"]) == (0, "plug")
    assert msg["payload"] == power("battery", 50, charging=False, state="discharging")


@pytest.mark.parametrize(
    ("step", "start", "levels", "sent"),
    [
        (10, 100, [95], [95]),  # 100 → 95 leaves the 100 bucket
        (10, 100, [95, 92, 89], [95, 89]),  # 92 is in the bucket of the last value sent: not sent
        (10, 95, [91, 92], []),  # every value is in bucket 9: nothing sent
        (1, 50, [49, 48], [49, 48]),  # step 1: every percent
        (100, 100, [99, 50], [99]),  # step 100: only the buckets 0 and 1
        (25, 100, [76, 74], [76, 74]),
    ],
    ids=["crosses-a-multiple", "compared-with-last-sent", "same-bucket", "step-1", "step-100", "step-25"],
)
async def test_power_sends_when_the_level_crosses_a_multiple_of_the_step(make_node, step: int, start: int, levels: list[int], sent: list[int]) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", start))
    h = make_node(Power, {"step": step}, fake)
    await h.start()
    for level in levels:
        fake.power_feed.emit(power("ac", level))
    await h.wait(0.01)
    assert [m["payload"]["level"] for _, m in h.sent] == sent


async def test_without_a_battery_only_a_change_of_source_is_sent(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", None))
    h = make_node(Power, {}, fake)
    await h.start()
    fake.power_feed.emit(power("ac", None, charging=True, state="charging"))  # same source, no level: not a change
    await h.wait(0.01)
    assert h.sent == []
    fake.power_feed.emit(power("battery", None, state="discharging"))
    await until(lambda: h.sent)
    assert [m["payload"]["source"] for _, m in h.sent] == ["battery"]


async def test_media_control_runs_the_command_and_passes_the_player_on(make_node) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "next", "player": "spotify"}, fake)
    await h.start()
    await h.input({"payload": "ignored"})
    assert fake.media.controls == [("next", "spotify")]
    assert [(out, m["player"]) for out, m in h.sent] == [(0, "spotify")]


async def test_now_playing_sends_a_change_of_status(make_node) -> None:
    fake = FakeSystem()
    fake.playing_feed.set_current(playing("Playing", "Song"))
    h = make_node(NowPlaying, {"name": "music"}, fake)
    await h.start()
    fake.playing_feed.emit(playing("Paused", "Song"))
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert (out, msg["payload"], msg["topic"]) == (0, playing("Paused", "Song"), "music")


# ------------------------------------------------ 4. input edge cases


@pytest.mark.parametrize(("payload", "expected"), TEXT_CASES, ids=[repr(p) for p, _ in TEXT_CASES])
async def test_question_text_is_the_payload_as_text(make_node, payload: Any, expected: str) -> None:
    fake = FakeSystem()
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    await until(lambda: fake.dialogs.calls)
    assert fake.dialogs.calls[0]["message"] == expected


async def test_a_question_without_payload_has_an_empty_message(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"topic": "t"})
    await until(lambda: fake.dialogs.calls)
    assert fake.dialogs.calls[0]["message"] == ""


async def test_unicode_title_reaches_the_dialog(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"title": "température ☃", "payload": "x"})
    await until(lambda: fake.dialogs.calls)
    assert fake.dialogs.calls[0]["title"] == "température ☃"


@pytest.mark.parametrize("payload", [None, "", "   ", "\n\t"], ids=["none", "empty", "spaces", "tabs-and-newlines"])
async def test_an_empty_target_is_an_error(make_node, payload: Any) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    with pytest.raises(ValueError, match="nothing to open"):
        await h.input({"payload": payload})
    assert fake.opened == []


async def test_a_missing_payload_is_an_empty_target(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    with pytest.raises(ValueError, match="nothing to open"):
        await h.input({"topic": "t"})


async def test_bytes_payload_is_read_as_the_url(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": b"https://example.com/x"})
    assert fake.opened == ["https://example.com/x"]


async def test_unicode_file_name_is_found_and_opened(make_node, tmp_path, monkeypatch) -> None:
    (tmp_path / "café.txt").write_text("x")
    monkeypatch.chdir(tmp_path)
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.input({"payload": "café.txt"})
    assert fake.opened == [str((tmp_path / "café.txt").resolve())]


@pytest.mark.parametrize("payload", TRUTHY, ids=[repr(v) for v in TRUTHY])
async def test_truthy_payloads_keep_the_computer_awake(make_node, payload: Any) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert fake.inhibitors[0].calls == [("start", "sleep", "Wirefly flow")]


@pytest.mark.parametrize("payload", FALSY, ids=[repr(v) for v in FALSY])
async def test_falsy_payloads_do_not_keep_the_computer_awake(make_node, payload: Any) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert fake.inhibitors == []
    assert h.status == {"color": "grey", "text": "off"}


async def test_a_message_without_payload_lets_the_computer_sleep(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"topic": "t"})
    assert fake.inhibitors == []


@pytest.mark.parametrize("payload", [None, "x", 42, b"bytes", {"a": 1}], ids=["none", "text", "number", "bytes", "dict"])
async def test_active_app_ignores_the_payload_of_its_input(make_node, payload: Any) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty", "~"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert h.sent[0][1]["payload"] == app("kitty", "~")


@pytest.mark.parametrize("payload", [None, "x", 42, b"bytes", {"a": 1}], ids=["none", "text", "number", "bytes", "dict"])
async def test_power_ignores_the_payload_of_its_input(make_node, payload: Any) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 80))
    h = make_node(Power, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert h.sent[0][1]["payload"] == power("ac", 80)


@pytest.mark.parametrize("payload", [None, "x", 42, b"bytes", {"a": 1}], ids=["none", "text", "number", "bytes", "dict"])
async def test_now_playing_ignores_the_payload_of_its_input(make_node, payload: Any) -> None:
    fake = FakeSystem()
    fake.playing_feed.set_current(playing("Playing", "Song"))
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert h.sent[0][1]["payload"] == playing("Playing", "Song")


@pytest.mark.parametrize(
    ("payload", "command"),
    [("pause", "pause"), ("  PAUSE\n", "pause"), (b"Next", "next"), ("Play-Pause", "play-pause"), (" previous ", "previous"), ("stop", "stop")],
)
async def test_from_payload_takes_the_command_from_the_payload(make_node, payload: Any, command: str) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "from payload"}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert fake.media.controls == [(command, "")]


async def test_from_payload_is_ignored_when_a_command_is_set(make_node) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "next"}, fake)
    await h.start()
    await h.input({"payload": "pause"})
    assert fake.media.controls == [("next", "")]


# ------------------------------------------------ 5. message preservation


async def test_ask_keeps_the_message_and_sets_the_payload_to_the_label(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(0, None)
    h = make_node(Ask, {}, fake)
    await h.start()
    msg = {"_msgid": "m1", "topic": "alarm", "payload": "Ready?", "room": 3}
    await h.input(msg)
    await until(lambda: h.sent)
    assert h.sent == [(0, {"_msgid": "m1", "topic": "alarm", "payload": "OK", "room": 3, "button": 0})]
    assert msg["payload"] == "Ready?"  # the incoming message was not rewritten


async def test_ask_timeout_keeps_the_question_as_payload(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(None, None, "timeout")
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"_msgid": "m1", "topic": "alarm", "payload": "Ready?"})
    await until(lambda: h.sent)
    assert h.sent == [(1, {"_msgid": "m1", "topic": "alarm", "payload": "Ready?", "reason": "timeout"})]


async def test_nothing_is_sent_while_the_question_is_open(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.hold = True
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"payload": "Ready?"})
    await until(lambda: fake.dialogs.pending)
    await h.wait(0.01)
    assert h.sent == []


async def test_open_passes_the_message_on_unchanged(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    msg = {"_msgid": "m1", "topic": "t", "payload": "https://x", "extra": {"a": [1, 2]}}
    before = copy.deepcopy(msg)
    await h.input(msg)
    assert h.sent == [(0, before)]
    assert msg == before


async def test_keep_awake_never_sends_anything(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"_msgid": "m1", "payload": True})
    await h.input({"_msgid": "m2", "payload": False})
    assert h.sent == []


async def test_active_app_input_keeps_the_other_keys(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty", "~"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    await h.input({"_msgid": "m2", "topic": "t", "payload": "ignored", "extra": 1})
    assert h.sent == [(0, {"_msgid": "m2", "topic": "t", "payload": app("kitty", "~"), "extra": 1})]


async def test_power_input_keeps_the_other_keys(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 80))
    h = make_node(Power, {}, fake)
    await h.start()
    await h.input({"_msgid": "m3", "topic": "t", "extra": "keep"})
    assert h.sent == [(0, {"_msgid": "m3", "topic": "t", "payload": power("ac", 80), "extra": "keep"})]


async def test_media_control_keeps_the_message_and_adds_the_player(make_node) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "pause"}, fake)
    await h.start()
    msg = {"_msgid": "m4", "topic": "t", "payload": {"a": 1}, "extra": "keep"}
    await h.input(msg)
    assert h.sent == [(0, {"_msgid": "m4", "topic": "t", "payload": {"a": 1}, "extra": "keep", "player": "spotify"})]


async def test_now_playing_input_keeps_the_other_keys(make_node) -> None:
    fake = FakeSystem()
    fake.playing_feed.set_current(playing("Playing", "Song"))
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    await h.input({"_msgid": "m5", "topic": "t", "extra": 2})
    assert h.sent == [(0, {"_msgid": "m5", "topic": "t", "payload": playing("Playing", "Song"), "extra": 2})]


@pytest.mark.parametrize(
    ("cls", "feed_attr", "value"),
    [
        (Session, "session_feed", "lock"),
        (ActiveApp, "app_feed", app("firefox")),
        (Power, "power_feed", power("battery", 5)),
        (NowPlaying, "playing_feed", playing("Playing")),
    ],
    ids=["session", "active-app", "power", "now-playing"],
)
async def test_an_event_message_carries_only_payload_topic_and_id(make_node, cls: type, feed_attr: str, value: Any) -> None:
    fake = FakeSystem()
    h = make_node(cls, {"name": "n"}, fake)
    await h.start()
    getattr(fake, feed_attr).emit(value)
    await until(lambda: h.sent)
    out, msg = h.sent[0]
    assert out == 0
    assert set(msg) == {"_msgid", "payload", "topic"}


async def test_idle_message_carries_only_payload_topic_and_id(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {"name": "n"}, fake)
    await h.start()
    fake.idle_monitor.watches[0]["on_idle"]()
    await until(lambda: h.sent)
    assert set(h.sent[0][1]) == {"_msgid", "payload", "topic"}


async def test_nothing_is_sent_when_a_question_fails_to_open(make_node) -> None:
    fake = FakeSystem()
    fake.no_dialog_window()
    h = make_node(Ask, {}, fake)
    await h.start()
    with pytest.raises(DesktopError):
        await h.input({"payload": "x"})
    assert h.sent == []


# ------------------------------------------------ 6. errors


async def test_ask_without_the_desktop_window_fails_at_once(make_node) -> None:
    fake = FakeSystem()
    fake.no_dialog_window()
    h = make_node(Ask, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="desktop window"):
        await h.input({"payload": "x"})  # raised to the runtime, which reports it: the node reports nothing itself
    assert h.sent == []
    assert h.rt.errors == []


async def test_an_ask_that_fails_is_reported_with_its_message(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.error = DesktopError("the dialog window could not be created")
    h = make_node(Ask, {}, fake)
    await h.start()
    msg = {"_msgid": "q1", "topic": "t", "payload": "x"}
    await h.input(msg)
    await until(lambda: h.rt.errors)
    node_id, exc, reported = h.rt.errors[0]
    assert node_id == h.node.id
    assert isinstance(exc, DesktopError) and "could not be created" in str(exc)
    assert reported == msg
    assert h.sent == []


async def test_an_empty_target_error_says_how_to_fix_it(make_node) -> None:
    h = make_node(Open, {}, FakeSystem())
    await h.start()
    with pytest.raises(ValueError, match="set Target, or send the URL or path as payload"):
        await h.input({"payload": ""})
    assert h.sent == []


async def test_a_missing_file_raises_with_the_name_of_the_file(make_node, tmp_path) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    missing = tmp_path / "gone.txt"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        await h.input({"payload": str(missing)})
    assert fake.opened == []
    assert h.sent == []


async def test_a_failure_of_the_application_is_raised_and_nothing_is_sent(make_node) -> None:
    fake = FakeSystem()
    fake.open_error = DesktopError("cannot open 'https://x': xdg-open exited with 3")
    h = make_node(Open, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="xdg-open exited"):
        await h.input({"payload": "https://x"})
    assert h.sent == []


async def test_keep_awake_refused_by_the_system_propagates(make_node) -> None:
    fake = FakeSystem()
    fake.inhibitor_error = DesktopError("keep awake refused: Interactive authentication required.")
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="refused"):
        await h.input({"payload": True})
    assert h.sent == []
    assert h.status == {"color": "grey", "text": "off"}  # never shown as on


async def test_active_app_input_without_the_feed_raises(make_node) -> None:
    fake = FakeSystem()
    fake.failing["active_app"] = DesktopError("the active app is available on Hyprland, X11 and macOS")
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    with pytest.raises(RuntimeError, match="the active app is not available"):
        await h.input({"payload": "x"})
    assert h.sent == []


async def test_power_input_before_any_state_raises(make_node) -> None:
    h = make_node(Power, {}, FakeSystem())
    await h.start()
    with pytest.raises(RuntimeError, match="the power status is not known yet"):
        await h.input({"payload": "x"})
    assert h.sent == []


async def test_power_input_while_the_source_fails_says_why(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed._failed("power status needs UPower: no system bus")
    h = make_node(Power, {}, fake)
    await h.start()
    with pytest.raises(RuntimeError, match="no system bus"):
        await h.input({"payload": "x"})


async def test_unknown_media_command_from_the_payload_is_an_error(make_node) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "from payload"}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="unknown media command 'rewind'"):
        await h.input({"payload": "rewind"})
    assert h.sent == []


async def test_an_empty_payload_is_an_unknown_media_command(make_node) -> None:
    fake = FakeSystem()
    h = make_node(MediaControl, {"command": "from payload"}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="unknown media command ''"):
        await h.input({"topic": "t"})


async def test_no_media_player_running_is_an_error(make_node) -> None:
    fake = FakeSystem()
    fake.media.error = DesktopError("no media player matching 'spotify' is running")
    h = make_node(MediaControl, {"command": "pause", "player": "spotify"}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="no media player"):
        await h.input({"payload": "x"})
    assert h.sent == []


async def test_media_control_without_mpris_is_an_error(make_node) -> None:
    fake = FakeSystem()
    fake.failing["mpris"] = DesktopError("media control is available on Linux (MPRIS) only for now")
    h = make_node(MediaControl, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="only for now"):
        await h.input({"payload": "x"})
    assert h.sent == []


async def test_now_playing_fallback_failure_is_raised(make_node) -> None:
    fake = FakeSystem()
    fake.media.error = DesktopError("the media bus is not reachable")
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="not reachable"):
        await h.input({"payload": "x"})
    assert h.sent == []


# ------------------------------------------------ 7. status
# Session, ActiveApp, Power and NowPlaying show the state of their feed. Ask, Open and MediaControl
# never set a status, so there is nothing to check for them beyond that.


async def test_session_is_green_watching_once_started(make_node) -> None:
    h = make_node(Session, {}, FakeSystem())
    await h.start()
    assert h.status == {"color": "green", "text": "watching"}


async def test_session_turns_red_on_an_error_and_green_on_recovery(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    fake.session_feed._failed("session events: the source stopped")
    assert h.status == {"color": "red", "text": "session events: the source stopped"}
    fake.session_feed.emit("unlock")
    assert h.status == {"color": "green", "text": "watching"}
    await until(lambda: h.sent)
    assert [m["payload"] for _, m in h.sent] == ["unlock"]


async def test_session_started_while_the_feed_fails_is_red_at_once(make_node) -> None:
    fake = FakeSystem()
    fake.session_feed._failed("session events: no login session found (systemd-logind)")
    h = make_node(Session, {}, fake)
    await h.start()
    assert h.status == {"color": "red", "text": "session events: no login session found (systemd-logind)"}


async def test_session_refused_at_start_is_red_with_the_message(make_node) -> None:
    fake = FakeSystem()
    fake.failing["session"] = DesktopError("no login session found (systemd-logind)")
    h = make_node(Session, {}, fake)
    await h.start()  # must not raise
    assert h.status == {"color": "red", "text": "no login session found (systemd-logind)"}
    await h.stop()  # nothing listened to: must not raise either
    assert fake.session_feed.listeners == []


async def test_active_app_status_follows_its_feed(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    assert h.status == {"color": "green", "text": "watching"}
    fake.app_feed._failed("cannot reach Hyprland's event socket")
    assert h.status == {"color": "red", "text": "cannot reach Hyprland's event socket"}
    fake.app_feed.emit(app("kitty"))
    assert h.status == {"color": "green", "text": "watching"}


async def test_active_app_refused_at_start_is_red_with_the_message(make_node) -> None:
    fake = FakeSystem()
    fake.failing["active_app"] = DesktopError("the active app is available on Hyprland, X11 and macOS")
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    assert h.status == {"color": "red", "text": "the active app is available on Hyprland, X11 and macOS"}


async def test_keep_awake_is_grey_off_then_green_then_grey(make_node) -> None:
    h = make_node(KeepAwake, {}, FakeSystem())
    await h.start()
    assert h.status == {"color": "grey", "text": "off"}
    await h.input({"payload": True})
    assert h.status == {"color": "green", "text": "keeping awake"}
    await h.input({"payload": False})
    assert h.status == {"color": "grey", "text": "off"}


async def test_idle_is_green_with_the_delay_at_start(make_node) -> None:
    h = make_node(Idle, {"minutes": 5}, FakeSystem())
    await h.start()
    assert h.status == {"color": "green", "text": "idle after 5 min"}


@pytest.mark.parametrize(("minutes", "text"), [(5, "idle after 5 min"), (0.5, "idle after 0.5 min"), (90, "idle after 90 min"), (1440, "idle after 1440 min")])
async def test_idle_status_shows_the_delay_in_minutes(make_node, minutes: float, text: str) -> None:
    h = make_node(Idle, {"minutes": minutes}, FakeSystem())
    await h.start()
    assert h.status == {"color": "green", "text": text}


async def test_idle_turns_yellow_when_idle_and_green_when_active(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {"minutes": 5}, fake)
    await h.start()
    watch = fake.idle_monitor.watches[0]
    watch["on_idle"]()
    assert h.status == {"color": "yellow", "text": "idle"}
    watch["on_active"]()
    assert h.status == {"color": "green", "text": "idle after 5 min"}


async def test_idle_refused_by_the_system_is_red(make_node) -> None:
    fake = FakeSystem()
    fake.idle_monitor.error = DesktopError("idle time is not available: needs xprintidle on X11")
    h = make_node(Idle, {}, fake)
    await h.start()  # must not raise
    assert h.status == {"color": "red", "text": "idle time is not available: needs xprintidle on X11"}
    await h.stop()
    assert fake.idle_monitor.unwatched == []  # nothing was watched, so nothing to unwatch


async def test_power_status_shows_source_and_level_at_start(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("battery", 40, charging=False, state="discharging"))
    h = make_node(Power, {}, fake)
    await h.start()
    assert h.status == {"color": "green", "text": "battery 40%"}
    assert h.sent == []  # the state at start is not a change


@pytest.mark.parametrize(
    ("value", "text"),
    [(power("ac", 99), "ac 99%"), (power("battery", 40), "battery 40%"), (power("battery", 0), "battery 0%"), (power("ac", None), "ac")],
    ids=["ac", "battery", "empty-battery", "no-battery"],
)
async def test_power_status_text(make_node, value: dict[str, Any], text: str) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(value)
    h = make_node(Power, {}, fake)
    await h.start()
    assert h.status == {"color": "green", "text": text}


async def test_a_change_within_the_same_bucket_still_updates_the_status(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 95))
    h = make_node(Power, {"step": 10}, fake)
    await h.start()
    fake.power_feed.emit(power("ac", 92))
    assert h.status == {"color": "green", "text": "ac 92%"}
    await h.wait(0.01)
    assert h.sent == []


async def test_a_state_set_after_start_updates_the_status_without_a_message(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Power, {}, fake)
    await h.start()
    fake.power_feed.set_current(power("battery", 30))
    assert h.status == {"color": "green", "text": "battery 30%"}
    await h.wait(0.01)
    assert h.sent == []


async def test_power_started_while_the_source_fails_is_red(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed._failed("power status needs UPower: no system bus")
    h = make_node(Power, {}, fake)
    await h.start()
    assert h.status == {"color": "red", "text": "power status needs UPower: no system bus"}


async def test_power_refused_at_start_is_red_with_the_message(make_node) -> None:
    fake = FakeSystem()
    fake.failing["power"] = DesktopError("power status needs UPower: no system bus")
    h = make_node(Power, {}, fake)
    await h.start()  # must not raise
    assert h.status == {"color": "red", "text": "power status needs UPower: no system bus"}


async def test_power_turns_red_on_an_error_and_green_on_recovery(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 80))
    h = make_node(Power, {}, fake)
    await h.start()
    fake.power_feed._failed("power status needs UPower: no system bus")
    assert h.status == {"color": "red", "text": "power status needs UPower: no system bus"}
    fake.power_feed.emit(power("ac", 79))
    assert h.status == {"color": "green", "text": "ac 79%"}


async def test_now_playing_is_green_watching_without_a_state(make_node) -> None:
    h = make_node(NowPlaying, {}, FakeSystem())
    await h.start()
    assert h.status == {"color": "green", "text": "watching"}


async def test_now_playing_shows_the_track_at_start_when_a_state_is_known(make_node) -> None:
    fake = FakeSystem()
    fake.playing_feed.set_current(playing("Playing", "Song"))
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    assert h.status == {"color": "green", "text": "Playing: Song"}
    assert h.sent == []


@pytest.mark.parametrize(
    ("value", "text"),
    [(playing("Playing", "Song"), "Playing: Song"), (playing("Paused", ""), "Paused"), (playing("Stopped", ""), "Stopped"), ({}, "watching")],
    ids=["track", "no-title", "stopped", "empty"],
)
async def test_now_playing_status_text(make_node, value: dict[str, Any], text: str) -> None:
    fake = FakeSystem()
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    fake.playing_feed.emit(value)
    assert h.status == {"color": "green", "text": text}


async def test_now_playing_status_is_cut_to_60_characters(make_node) -> None:
    fake = FakeSystem()
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    fake.playing_feed.emit(playing("Playing", "x" * 100))
    assert h.status == {"color": "green", "text": "Playing: " + "x" * 51}
    assert len(h.status["text"]) == 60


async def test_now_playing_turns_red_on_an_error_and_green_on_recovery(make_node) -> None:
    fake = FakeSystem()
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    fake.playing_feed._failed("now playing: the media bus is gone")
    assert h.status == {"color": "red", "text": "now playing: the media bus is gone"}
    fake.playing_feed.emit(playing("Paused", "Song"))
    assert h.status == {"color": "green", "text": "Paused: Song"}


async def test_now_playing_refused_at_start_is_red_and_input_still_answers(make_node) -> None:
    fake = FakeSystem()
    fake.failing["now_playing"] = DesktopError("now playing (Linux only for now) is not supported")
    h = make_node(NowPlaying, {}, fake)
    await h.start()  # must not raise
    assert h.status == {"color": "red", "text": "now playing (Linux only for now) is not supported"}
    fake.media.now = playing("Stopped", "")
    await h.input({"payload": "x"})  # falls back to asking the player directly
    assert h.sent[0][1]["payload"] == playing("Stopped", "")


async def test_ask_open_and_media_control_never_set_a_status(make_node) -> None:
    fake = FakeSystem()
    ask = make_node(Ask, {}, fake)
    opened = make_node(Open, {}, fake)
    media = make_node(MediaControl, {}, fake)
    for h in (ask, opened, media):
        await h.start()
    await ask.input({"payload": "x"})
    await opened.input({"payload": "https://x"})
    await media.input({"payload": "x"})
    assert ask.status is None and opened.status is None and media.status is None


# ------------------------------------------------ 8. lifecycle


async def test_session_stop_unlistens_and_nothing_is_sent_after(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    await h.stop()
    assert fake.session_feed.listeners == []
    fake.session_feed.emit("lock")
    await h.wait(0.01)
    assert h.sent == []


async def test_session_stop_without_start_is_harmless(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.stop()
    assert fake.session_feed.listeners == []


async def test_session_start_stop_start_listens_again_and_sends_once(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    await h.stop()
    await h.start()
    assert len(fake.session_feed.listeners) == 1
    fake.session_feed.emit("wake")
    await until(lambda: h.sent)
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == ["wake"]


async def test_an_event_still_pending_when_the_node_stops_is_dropped(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Session, {}, fake)
    await h.start()
    fake.session_feed.emit("lock")  # the send task has not run yet
    await h.stop()
    await h.wait(0.01)
    assert h.sent == []


async def test_ask_stop_closes_the_open_questions_without_answering(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.hold = True
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.input({"payload": "Ready?"})
    await until(lambda: fake.dialogs.pending)
    await h.stop()
    assert fake.dialogs.pending[0].cancelled()
    fake.dialogs.finish(0, Answer(0, None))  # the user answers the window after the redeploy
    await h.wait(0.01)
    assert h.sent == []


async def test_ask_keeps_working_after_a_restart(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Ask, {}, fake)
    await h.start()
    await h.stop()
    await h.start()
    await h.input({"payload": "again"})
    await until(lambda: h.sent)
    assert h.sent[0][1]["payload"] == "OK"


async def test_open_has_nothing_to_release(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Open, {}, fake)
    await h.start()
    await h.stop()
    await h.stop()  # a second stop is harmless too
    await h.start()
    await h.input({"payload": "https://x"})
    assert fake.opened == ["https://x"]


async def test_keep_awake_stop_releases_the_inhibitor(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": True})
    await h.stop()
    assert fake.inhibitors[0].calls[-1] == ("stop",)
    assert fake.inhibitors[0].active is False


async def test_keep_awake_stop_without_start_creates_nothing(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.stop()
    assert fake.inhibitors == []


async def test_keep_awake_inhibitor_is_created_once_and_reused(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": True})
    await h.input({"payload": False})
    await h.input({"payload": True})
    assert len(fake.inhibitors) == 1
    assert fake.inhibitors[0].calls == [("start", "sleep", "Wirefly flow"), ("stop",), ("start", "sleep", "Wirefly flow")]


async def test_keep_awake_start_stop_start_takes_a_new_inhibitor(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": True})
    await h.stop()
    await h.start()
    await h.input({"payload": True})
    assert len(fake.inhibitors) == 2
    assert fake.inhibitors[1].active is True


async def test_keep_awake_stop_twice_is_harmless(make_node) -> None:
    fake = FakeSystem()
    h = make_node(KeepAwake, {}, fake)
    await h.start()
    await h.input({"payload": True})
    await h.stop()
    await h.stop()
    assert fake.inhibitors[0].calls.count(("stop",)) == 1


async def test_active_app_stop_unlistens_and_nothing_is_sent_after(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    await h.stop()
    assert fake.app_feed.listeners == []
    fake.app_feed.emit(app("firefox"))
    await h.wait(0.01)
    assert h.sent == []


async def test_active_app_restart_sends_changes_once(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    await h.stop()
    fake.app_feed.set_current(app("kitty"))  # the source starts again with the current application
    await h.start()
    fake.app_feed.emit(app("firefox"))
    await until(lambda: h.sent)
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == [app("firefox")]


async def test_active_app_change_still_pending_when_the_node_stops_is_dropped(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("kitty"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    fake.app_feed.emit(app("firefox"))
    await h.stop()
    await h.wait(0.01)
    assert h.sent == []


async def test_idle_stop_unwatches_the_handle(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {}, fake)
    await h.start()
    await h.stop()
    assert fake.idle_monitor.unwatched == [1]


async def test_idle_nothing_is_sent_after_stop(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {}, fake)
    await h.start()
    watch = fake.idle_monitor.watches[0]
    await h.stop()
    status = h.status
    watch["on_idle"]()
    watch["on_active"]()
    await h.wait(0.01)
    assert h.sent == []
    assert h.status == status


async def test_idle_stop_without_start_is_harmless(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {}, fake)
    await h.stop()
    assert fake.idle_monitor.unwatched == []


async def test_idle_start_stop_start_watches_again(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {}, fake)
    await h.start()
    await h.stop()
    await h.start()
    assert [w["handle"] for w in fake.idle_monitor.watches] == [1, 2]
    fake.idle_monitor.watches[1]["on_idle"]()
    await until(lambda: h.sent)
    assert len(h.sent) == 1


async def test_a_callback_of_a_stopped_watch_sends_nothing_after_a_restart(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {}, fake)
    await h.start()
    old_idle = fake.idle_monitor.watches[0]["on_idle"]
    await h.stop()
    await h.start()
    old_idle()
    await h.wait(0.01)
    assert h.sent == []


async def test_power_stop_unlistens_and_nothing_is_sent_after(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 100))
    h = make_node(Power, {}, fake)
    await h.start()
    await h.stop()
    assert fake.power_feed.listeners == []
    fake.power_feed.emit(power("battery", 100))
    await h.wait(0.01)
    assert h.sent == []


async def test_power_restart_compares_with_the_new_state_not_the_last_value_sent(make_node) -> None:
    fake = FakeSystem()
    fake.power_feed.set_current(power("ac", 100))
    h = make_node(Power, {"step": 10}, fake)
    await h.start()
    fake.power_feed.emit(power("ac", 95))  # sent: crosses 100
    await until(lambda: h.sent)
    await h.stop()
    fake.power_feed.set_current(power("ac", 100))  # the source starts again at 100
    await h.start()
    fake.power_feed.emit(power("ac", 95))  # crosses 100 again: sent, although 95 was the last value sent
    await until(lambda: len(h.sent) == 2)
    assert [m["payload"]["level"] for _, m in h.sent] == [95, 95]


async def test_now_playing_stop_unlistens_and_nothing_is_sent_after(make_node) -> None:
    fake = FakeSystem()
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    await h.stop()
    assert fake.playing_feed.listeners == []
    fake.playing_feed.emit(playing("Playing", "Song"))
    await h.wait(0.01)
    assert h.sent == []


async def test_now_playing_restart_sends_changes_once(make_node) -> None:
    fake = FakeSystem()
    h = make_node(NowPlaying, {}, fake)
    await h.start()
    await h.stop()
    await h.start()
    fake.playing_feed.emit(playing("Paused", "Song"))
    await until(lambda: h.sent)
    await h.wait(0.01)
    assert len(h.sent) == 1


# ------------------------------------------------ 9. timing
# Idle is the only node with a timer, and it hands the delay to the OS monitor: the node's part is to
# pass it on in seconds, which is checked here. Ask's timeout is likewise handed to the dialog layer
# (checked in section 3). Session, ActiveApp, Power and NowPlaying poll or listen in their sources
# (see tests/desktop/test_sources.py), and KeepAwake and Open do no timing of their own.


@pytest.mark.parametrize(("minutes", "seconds"), [(0.1, 6), (0.5, 30), (5, 300), (1440, 86400)])
async def test_idle_passes_the_delay_to_the_monitor_in_seconds(make_node, minutes: float, seconds: float) -> None:
    fake = FakeSystem()
    h = make_node(Idle, {"minutes": minutes}, fake)
    await h.start()
    assert fake.idle_monitor.watches[0]["seconds"] == pytest.approx(seconds)


async def test_ask_passes_the_timeout_to_the_dialog_and_answers_on_output_one(make_node) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(None, None, "timeout")
    h = make_node(Ask, {"timeout": 2.5}, fake)
    await h.start()
    await h.input({"payload": "x"})
    await until(lambda: h.sent)
    assert fake.dialogs.calls[0]["timeout"] == 2.5
    assert h.sent[0][0] == 1


async def test_fast_changes_are_sent_in_the_order_they_happened(make_node) -> None:
    fake = FakeSystem()
    fake.app_feed.set_current(app("a"))
    h = make_node(ActiveApp, {}, fake)
    await h.start()
    for name in ["b", "c", "d"]:  # three changes with no await in between
        fake.app_feed.emit(app(name))
    await until(lambda: len(h.sent) == 3)
    assert [m["payload"]["app"] for _, m in h.sent] == ["b", "c", "d"]


# ------------------------------------------------ 10. integration (real Runtime + debug node)


@pytest.fixture
async def rt():
    runtime = Runtime(REG)
    yield runtime
    await runtime.stop()


def flow(*nodes: NodeDef) -> list[FlowDef]:
    return [FlowDef(id="f1", label="Flow 1", nodes=list(nodes))]


def nd(id: str, type: str, wires: list[list[str]] | None = None, **config: Any) -> NodeDef:
    return NodeDef(id=id, type=type, flow_id="f1", config=config, wires=wires or [])


def debug_entries(rt: Runtime) -> list[dict[str, Any]]:
    return [e for e in rt.debug_log if e["kind"] == "debug"]


async def test_session_event_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("s", "desktop-session", [["dbg"]], name="screen"), nd("dbg", "debug")))
    assert rt.statuses["s"] == {"color": "green", "text": "watching"}
    fake.session_feed.emit("lock")
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert (entry["value"]["payload"], entry["topic"]) == ("lock", "screen")


async def test_ask_answer_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    fake.dialogs.answer = Answer(1, None)
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("a", "desktop-ask", [["dbg"], []], buttons="Yes, No"), nd("dbg", "debug")))
    rt.inject("a", {"_msgid": "q1", "topic": "confirm", "payload": "Delete?"})
    await until(lambda: debug_entries(rt))
    value = debug_entries(rt)[0]["value"]
    assert (value["payload"], value["button"], value["topic"]) == ("No", 1, "confirm")


async def test_a_missing_file_is_caught_by_a_catch_node(rt: Runtime, tmp_path) -> None:
    rt.services["desktop"] = FakeSystem()
    await rt.deploy(flow(nd("o", "desktop-open", [[]]), nd("catch", "catch", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("o", {"payload": str(tmp_path / "missing.txt")})
    await until(lambda: debug_entries(rt))
    error = debug_entries(rt)[0]["value"]["error"]
    assert "does not exist" in error["message"]
    assert error["source"]["id"] == "o"


async def test_a_refused_open_is_caught_by_a_catch_node(rt: Runtime) -> None:
    fake = FakeSystem()
    fake.open_error = DesktopError("cannot open 'https://x': xdg-open exited with 3")
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("o", "desktop-open", [[]]), nd("catch", "catch", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("o", {"payload": "https://x"})
    await until(lambda: debug_entries(rt))
    assert "xdg-open exited" in debug_entries(rt)[0]["value"]["error"]["message"]


async def test_idle_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("i", "desktop-idle", [["dbg"]], minutes=2, name="away"), nd("dbg", "debug")))
    assert rt.statuses["i"] == {"color": "green", "text": "idle after 2 min"}
    fake.idle_monitor.watches[0]["on_idle"]()
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert (entry["value"]["payload"], entry["topic"]) == ("idle", "away")


async def test_removing_the_idle_node_stops_watching_and_clears_its_status(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("i", "desktop-idle")))
    assert len(fake.idle_monitor.watches) == 1
    await rt.deploy([])
    assert fake.idle_monitor.unwatched == [1]
    assert "i" not in rt.statuses


async def test_removing_the_session_node_stops_listening(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("s", "desktop-session")))
    assert len(fake.session_feed.listeners) == 1
    await rt.deploy([])
    assert fake.session_feed.listeners == []


# ------------------------------------------------ 11. help


HELP_CLASSES = NODE_CLASSES


@pytest.mark.parametrize("cls", HELP_CLASSES, ids=lambda c: c.type)
def test_help_starts_with_a_one_sentence_summary(cls: type) -> None:
    first = cls.help_text().split("\n")[0]
    assert first.endswith("."), f"{cls.type}: summary must end with '.'"
    assert len(first) <= 90, f"{cls.type}: summary too long for the palette ({len(first)} chars)"
    assert not first.startswith("#")


@pytest.mark.parametrize("cls", HELP_CLASSES, ids=lambda c: c.type)
def test_help_documents_inputs_and_outputs(cls: type) -> None:
    md, d = cls.help_text(), cls.describe()
    if d["inputs"]:
        assert section(md, "Inputs"), f"{cls.type}: missing '### Inputs'"
    else:
        assert section(md, "Inputs") is None, f"{cls.type}: has no input, '### Inputs' must go"
    if d["outputs"]:
        outs = section(md, "Outputs")
        assert outs, f"{cls.type}: missing '### Outputs'"
        if d["outputs"] > 1:
            assert len(re.findall(r"^\d+\. ", outs, re.MULTILINE)) == d["outputs"], f"{cls.type}: outputs must be numbered"
    else:
        assert section(md, "Outputs") is None, f"{cls.type}: has no output, '### Outputs' must go"


def test_ask_help_names_both_outputs() -> None:
    outs = section(Ask.help_text(), "Outputs") or ""
    assert "**Answer**" in outs and "**No answer**" in outs


@pytest.mark.parametrize("cls", HELP_CLASSES, ids=lambda c: c.type)
def test_help_documents_every_config_field(cls: type) -> None:
    md = cls.help_text()
    props = cls.Config.model_json_schema().get("properties", {})
    fields = {k: p.get("title", k) for k, p in props.items() if k != "name"}
    conf = section(md, "Configuration")
    assert conf, f"{cls.type}: missing '### Configuration'"
    for key, title in fields.items():
        assert f"**{title}**" in conf, f"{cls.type}: config field {key!r} not documented as **{title}**"


@pytest.mark.parametrize("cls", HELP_CLASSES, ids=lambda c: c.type)
def test_help_is_well_formed_markdown(cls: type) -> None:
    md = cls.help_text()
    assert md.count("```") % 2 == 0, f"{cls.type}: unbalanced code fence"
    assert "\t" not in md, f"{cls.type}: tabs in help"
    for title in re.findall(r"^#+ (.+)$", md, re.MULTILINE):
        assert title in ("Inputs", "Outputs", "Configuration", "Details", "Example", "Examples"), f"{cls.type}: unexpected heading {title!r}"
    assert len(md.split("\n")) >= 5, f"{cls.type}: help too short to be useful"
