"""Tests for the desktop nodes (wirefly.desktop.nodes): Hotkey, Notify, Clipboard, ClipboardWatch.

Nothing touches the real OS. A node reaches the OS only through `system_of(runtime)`, which returns
`runtime.services["desktop"]` when present: every test puts a `FakeSystem` there before the node
starts (see the `make_node` fixture). FakeSystem bundles a FakeHotkeys, a FakeClipboard and records
the notifications shown.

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

from wirefly.desktop.nodes import NODES, Clipboard, ClipboardWatch, Hotkey, Notify
from wirefly.desktop.system import MAX_PENDING_NOTIFICATIONS, DesktopError, Shortcut
from wirefly.jsonutil import dumps
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness

REG = default_registry()
REG.register_all(NODES)


# ----------------------------------------------------------------- fakes


class FakeHandle:
    """Returned by FakeHotkeys.register; unregister removes the entry it points to."""

    def __init__(self, entry: tuple) -> None:
        self.entry = entry


class FakeHotkeys:
    def __init__(self) -> None:
        # (shortcut, description, callback, on_status) per registered shortcut
        self.registered: list[tuple[Shortcut, str, Callable[[], None], Callable[[str, str], None]]] = []

    def register(self, shortcut: Shortcut, description: str, callback: Callable[[], None], on_status: Callable[[str, str], None]) -> FakeHandle:
        entry = (shortcut, description, callback, on_status)
        self.registered.append(entry)
        on_status("yellow", "registering…")
        return FakeHandle(entry)

    def unregister(self, handle: FakeHandle) -> None:
        self.registered = [e for e in self.registered if e is not handle.entry]


class FakeClipboard:
    def __init__(self) -> None:
        self.text = ""
        self.writes: list[str] = []
        self.listeners: list[Callable[[str], None]] = []
        self.fail: BaseException | None = None  # when set, read and write raise it

    async def read(self) -> str:
        if self.fail is not None:
            raise self.fail
        return self.text

    async def write(self, text: str) -> None:
        if self.fail is not None:
            raise self.fail
        self.text = text
        self.writes.append(text)

    def watch(self, listener: Callable[[str], None]) -> None:
        self.listeners.append(listener)

    async def unwatch(self, listener: Callable[[str], None]) -> None:
        if listener in self.listeners:
            self.listeners.remove(listener)

    def change(self, text: str) -> None:
        """The user copied `text`: the clipboard holds it and every watcher is told."""
        self.text = text
        for listener in list(self.listeners):
            listener(text)


class FakeSystem:
    def __init__(self) -> None:
        self.hotkeys = FakeHotkeys()
        self._clip = FakeClipboard()
        self.clip_error: RuntimeError | None = None  # when set, clipboard() raises it
        self.notified: list[dict[str, Any]] = []  # one dict of the notify() arguments per call
        self.notify_error: BaseException | None = None  # when set, notify() raises it
        self.forgotten: list[Callable[[str], None]] = []
        self._ids = 0

    def clipboard(self) -> FakeClipboard:
        if self.clip_error is not None:
            raise self.clip_error
        return self._clip

    async def notify(self, title: str, body: str, buttons: list[str], urgency: str, timeout: float, on_action: Callable[[str], None]) -> int:
        self._ids += 1
        self.notified.append(
            {"id": self._ids, "title": title, "body": body, "buttons": buttons, "urgency": urgency, "timeout": timeout, "on_action": on_action}
        )
        if self.notify_error is not None:
            raise self.notify_error
        return self._ids

    def forget(self, on_action: Callable[[str], None]) -> None:
        self.forgotten.append(on_action)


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

# (payload, text the node should produce): shared by Notify (body) and Clipboard (write)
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


# ------------------------------------------------ 1. metadata & schema

METADATA = [
    (Hotkey, "desktop-hotkey", "Hotkey", 0, 1),
    (Notify, "desktop-notify", "Notification", 1, 1),
    (Clipboard, "desktop-clipboard", "Clipboard", 1, 1),
    (ClipboardWatch, "desktop-clipboard-watch", "Clipboard watch", 0, 1),
]
NODE_CLASSES = [Hotkey, Notify, Clipboard, ClipboardWatch]


@pytest.mark.parametrize(("cls", "type_", "label", "inputs", "outputs"), METADATA, ids=[m[1] for m in METADATA])
def test_describe(cls: type, type_: str, label: str, inputs: int, outputs: int) -> None:
    d = cls.describe()
    assert (d["type"], d["label"], d["category"]) == (type_, label, "desktop")
    assert (d["inputs"], d["outputs"], d["widget"]) == (inputs, outputs, None)
    assert d["config"] == cls.Config.model_json_schema()


def test_the_four_nodes_are_registered_for_the_desktop_app() -> None:
    assert [c.type for c in NODES][:4] == ["desktop-hotkey", "desktop-notify", "desktop-clipboard", "desktop-clipboard-watch"]
    assert all(c.type.startswith("desktop-") and c.category == "desktop" for c in NODES)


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
    assert Hotkey.Config().shortcut == "Ctrl+Alt+B"
    assert Hotkey.Config().description == ""
    notify = Notify.Config()
    assert (notify.title, notify.buttons, notify.urgency, notify.timeout) == ("", "", "normal", 0)
    assert Clipboard.Config().mode == "write"
    assert ClipboardWatch.Config().ignore_empty is True


# ------------------------------------------------ 2. config validation


@pytest.mark.parametrize(
    ("shortcut", "label"),
    [
        ("ctrl+alt+b", "Ctrl+Alt+B"),
        ("cmd+shift+space", "Shift+Super+Space"),
        ("Super+Shift+F5", "Shift+Super+F5"),
        ("win+enter", "Super+Enter"),
        ("ctrl+option+7", "Ctrl+Alt+7"),
        ("alt+pagedn", "Alt+PageDown"),
        ("  ctrl + b ", "Ctrl+B"),
        ("F5", "F5"),  # a function key needs no modifier
        ("Print", "Print"),
    ],
)
def test_shortcut_is_normalized(shortcut: str, label: str) -> None:
    assert Hotkey.Config(shortcut=shortcut).shortcut == label


@pytest.mark.parametrize(
    "shortcut",
    [
        "b",  # a bare letter would block typing
        "Space",  # same, for a non-function key
        "hyper+a",  # unknown modifier
        "ctrl+",  # missing key
        "ctrl+ctrl+a",  # modifier given twice
        "",
        "ctrl+é",  # not ASCII
        "ctrl+shift",  # a modifier is not a key
        "ctrl+ab",  # not a known key
        "ctrl+f25",  # only F1-F24
    ],
)
def test_invalid_shortcut_is_rejected(shortcut: str) -> None:
    with pytest.raises(ValidationError):
        Hotkey.Config(shortcut=shortcut)


def test_description_length_bounds() -> None:
    assert len(Hotkey.Config(description="x" * 200).description) == 200
    with pytest.raises(ValidationError):
        Hotkey.Config(description="x" * 201)


def test_notify_title_length_bounds() -> None:
    assert len(Notify.Config(title="x" * 200).title) == 200
    with pytest.raises(ValidationError):
        Notify.Config(title="x" * 201)


@pytest.mark.parametrize("buttons", ["", "Snooze", "a, b, c", "a,,b", " , ", "a, b, c, , ", "x" * 40, "ok, " + "y" * 40])
def test_buttons_within_bounds_are_accepted(buttons: str) -> None:
    assert Notify.Config(buttons=buttons).buttons == buttons


@pytest.mark.parametrize("buttons", ["a, b, c, d", "a, b, c, d, e", "x" * 41, "ok, " + "y" * 41])
def test_buttons_over_bounds_are_rejected(buttons: str) -> None:
    with pytest.raises(ValidationError):
        Notify.Config(buttons=buttons)


def test_button_error_messages_are_clear() -> None:
    with pytest.raises(ValidationError, match="at most 3 buttons"):
        Notify.Config(buttons="a, b, c, d")
    with pytest.raises(ValidationError, match="at most 40 characters"):
        Notify.Config(buttons="x" * 41)


@pytest.mark.parametrize("urgency", ["low", "normal", "critical"])
def test_every_urgency_is_accepted(urgency: str) -> None:
    assert Notify.Config(urgency=urgency).urgency == urgency


@pytest.mark.parametrize("urgency", ["high", "LOW", "", None])
def test_unknown_urgency_is_rejected(urgency: Any) -> None:
    with pytest.raises(ValidationError):
        Notify.Config(urgency=urgency)


@pytest.mark.parametrize("timeout", [0, 0.5, 3600])
def test_timeout_bounds_are_accepted(timeout: float) -> None:
    assert Notify.Config(timeout=timeout).timeout == timeout


@pytest.mark.parametrize("timeout", [-1, 3601, "soon"])
def test_timeout_out_of_bounds_or_not_a_number_is_rejected(timeout: Any) -> None:
    with pytest.raises(ValidationError):
        Notify.Config(timeout=timeout)


@pytest.mark.parametrize("mode", ["write", "read"])
def test_every_clipboard_mode_is_accepted(mode: str) -> None:
    assert Clipboard.Config(mode=mode).mode == mode


@pytest.mark.parametrize("mode", ["delete", "Write", "", None])
def test_unknown_clipboard_mode_is_rejected(mode: Any) -> None:
    with pytest.raises(ValidationError):
        Clipboard.Config(mode=mode)


def test_ignore_empty_must_be_a_boolean() -> None:
    with pytest.raises(ValidationError):
        ClipboardWatch.Config(ignore_empty=["yes"])


# ------------------------------------------------ 3. happy path, every mode


@pytest.mark.parametrize(
    ("shortcut", "expected"),
    [
        ("ctrl+alt+b", Shortcut(("ctrl", "alt"), "b")),
        ("cmd+shift+space", Shortcut(("shift", "super"), "space")),
        ("F5", Shortcut((), "f5")),
        ("Super+Shift+F5", Shortcut(("shift", "super"), "f5")),
    ],
)
async def test_on_start_registers_the_parsed_shortcut_once(make_node, shortcut: str, expected: Shortcut) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {"shortcut": shortcut}, fake)
    await h.start()
    assert len(fake.hotkeys.registered) == 1
    registered_shortcut, _, callback, on_status = fake.hotkeys.registered[0]
    assert registered_shortcut == expected
    assert callback == h.node._pressed  # the registry calls back into the node
    assert on_status == h.node.status  # and the node's status reaches the registry


async def test_description_is_passed_to_the_registry(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {"description": "Open Wirefly"}, fake)
    await h.start()
    _, description, _, _ = fake.hotkeys.registered[0]
    assert description == "Open Wirefly"


async def test_default_description_is_empty_and_left_to_the_registry(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    _, description, _, _ = fake.hotkeys.registered[0]
    assert description == ""


async def test_hotkey_shows_yellow_registering_at_start(make_node) -> None:
    h = make_node(Hotkey, {})
    await h.start()
    assert h.status == {"color": "yellow", "text": "registering…"}


@pytest.mark.parametrize(
    ("color", "text"),
    [
        ("green", "Ctrl+Alt+B"),
        ("yellow", "bind it in Hyprland: global, dev.wirefly.Wirefly:ctrl-alt-b"),
        ("red", "refused by the portal"),
    ],
)
async def test_status_from_the_registry_is_shown_under_the_node(make_node, color: str, text: str) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    _, _, _, on_status = fake.hotkeys.registered[0]
    on_status(color, text)
    assert h.status == {"color": color, "text": text}


async def test_key_press_sends_the_shortcut_with_topic_and_key(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {"name": "open", "shortcut": "ctrl+alt+b"}, fake)
    await h.start()
    _, _, press, _ = fake.hotkeys.registered[0]
    press()
    await h.wait(0.01)
    assert len(h.sent) == 1
    out, msg = h.sent[0]
    assert out == 0
    assert set(msg) == {"_msgid", "payload", "topic", "shortcut"}
    assert msg["payload"] == "Ctrl+Alt+B"
    assert msg["topic"] == "open"
    assert msg["shortcut"] == "Ctrl+Alt+B"


async def test_each_press_sends_its_own_message(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    _, _, press, _ = fake.hotkeys.registered[0]
    press()
    press()
    await h.wait(0.01)
    assert len(h.sent) == 2
    assert h.sent[0][1]["_msgid"] != h.sent[1][1]["_msgid"]


@pytest.mark.parametrize(
    ("config", "msg", "expected"),
    [
        ({"title": "Cfg"}, {"title": "msg-title", "topic": "t"}, "Cfg"),
        ({}, {"title": "msg-title", "topic": "t"}, "msg-title"),
        ({}, {"topic": "t"}, "t"),
        ({}, {}, "Wirefly"),
        ({}, {"title": "", "topic": ""}, "Wirefly"),
        ({}, {"title": None, "topic": "x"}, "x"),
        ({}, {"title": 42}, "42"),
    ],
)
async def test_title_resolution(make_node, config: dict, msg: dict, expected: str) -> None:
    fake = FakeSystem()
    h = make_node(Notify, config, fake)
    await h.start()
    await h.input({"payload": "x", **msg})
    assert fake.notified[0]["title"] == expected


@pytest.mark.parametrize(
    ("buttons", "expected"),
    [
        ("", []),
        ("Snooze", ["Snooze"]),
        ("Snooze, Done", ["Snooze", "Done"]),
        ("a,,b", ["a", "b"]),
        (" , ", []),
        ("a, b, c", ["a", "b", "c"]),
    ],
)
async def test_buttons_are_split_on_commas_and_empty_entries_ignored(make_node, buttons: str, expected: list[str]) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"buttons": buttons}, fake)
    await h.start()
    await h.input({"payload": "x"})
    assert fake.notified[0]["buttons"] == expected


@pytest.mark.parametrize("urgency", ["low", "normal", "critical"])
async def test_urgency_and_timeout_reach_the_system(make_node, urgency: str) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"urgency": urgency, "timeout": 5}, fake)
    await h.start()
    await h.input({"payload": "x"})
    assert fake.notified[0]["urgency"] == urgency
    assert fake.notified[0]["timeout"] == 5


@pytest.mark.parametrize(
    ("key", "payload", "button"),
    [
        ("0", "Snooze", 0),
        ("1", "Done", 1),
        ("default", "click", None),  # the body of the notification was clicked
        ("7", "click", None),  # no such button
        ("", "click", None),
    ],
)
async def test_click_or_button_sends_the_action(make_node, key: str, payload: str, button: int | None) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"buttons": "Snooze, Done"}, fake)
    await h.start()
    await h.input({"payload": "Wake up"})
    fake.notified[0]["on_action"](key)
    await h.wait(0.01)
    assert [(out, m["payload"], m["action"], m["button"]) for out, m in h.sent] == [(0, payload, payload, button)]


async def test_click_without_buttons_is_a_plain_click(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.input({"payload": "x"})
    fake.notified[0]["on_action"]("0")
    await h.wait(0.01)
    assert [(out, m["action"], m["button"]) for out, m in h.sent] == [(0, "click", None)]


async def test_clipboard_write_copies_the_payload(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Clipboard, {"mode": "write"}, fake)
    await h.start()
    await h.input({"payload": "hello"})
    assert fake._clip.writes == ["hello"]


async def test_clipboard_read_sends_the_clipboard_text(make_node) -> None:
    fake = FakeSystem()
    fake._clip.text = "copied"
    h = make_node(Clipboard, {"mode": "read"}, fake)
    await h.start()
    await h.input({"payload": "ignored"})
    assert [(out, m["payload"]) for out, m in h.sent] == [(0, "copied")]


async def test_clipboard_read_of_an_empty_clipboard_sends_empty_text(make_node) -> None:
    h = make_node(Clipboard, {"mode": "read"})
    await h.start()
    await h.input({"payload": "x"})
    assert [m["payload"] for _, m in h.sent] == [""]


async def test_watch_sends_each_change_with_topic_and_text(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {"name": "copies"}, fake)
    await h.start()
    fake._clip.change("first")
    fake._clip.change("second")
    await h.wait(0.01)
    assert [(out, m["payload"], m["topic"]) for out, m in h.sent] == [(0, "first", "copies"), (0, "second", "copies")]


async def test_watch_with_ignore_empty_off_sends_empty_text(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {"ignore_empty": False}, fake)
    await h.start()
    fake._clip.change("")
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == [""]


async def test_watch_is_green_watching_once_started(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    assert h.status == {"color": "green", "text": "watching"}
    assert len(fake._clip.listeners) == 1


# ------------------------------------------------ 4. input edge cases


@pytest.mark.parametrize(("payload", "expected"), TEXT_CASES, ids=[repr(p) for p, _ in TEXT_CASES])
async def test_notification_body_is_the_payload_as_text(make_node, payload: Any, expected: str) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert fake.notified[0]["body"] == expected


async def test_notification_without_payload_has_an_empty_body(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.input({})
    assert fake.notified[0]["body"] == ""


async def test_dict_body_is_the_same_text_as_jsonutil_dumps(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    value = {"temp": 21.5, "tags": ["a", "é"]}
    await h.input({"payload": value})
    assert fake.notified[0]["body"] == dumps(value)


@pytest.mark.parametrize(("payload", "expected"), TEXT_CASES, ids=[repr(p) for p, _ in TEXT_CASES])
async def test_clipboard_write_copies_the_payload_as_text(make_node, payload: Any, expected: str) -> None:
    fake = FakeSystem()
    h = make_node(Clipboard, {"mode": "write"}, fake)
    await h.start()
    await h.input({"payload": payload})
    assert fake._clip.writes == [expected]


async def test_clipboard_write_without_payload_empties_the_clipboard(make_node) -> None:
    fake = FakeSystem()
    fake._clip.text = "old"
    h = make_node(Clipboard, {"mode": "write"}, fake)
    await h.start()
    await h.input({"topic": "t"})
    assert fake._clip.text == ""


async def test_clipboard_read_keeps_unicode_text_intact(make_node) -> None:
    fake = FakeSystem()
    fake._clip.text = "température ☃"
    h = make_node(Clipboard, {"mode": "read"}, fake)
    await h.start()
    await h.input({"payload": None})
    assert h.sent[0][1]["payload"] == "température ☃"


@pytest.mark.parametrize(
    ("text", "sent"),
    [("", False), ("   ", True), ("température ☃", True)],
    ids=["empty-ignored", "whitespace-is-text", "unicode"],
)
async def test_watch_ignores_only_the_empty_text(make_node, text: str, sent: bool) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    fake._clip.change(text)
    await h.wait(0.01)
    assert len(h.sent) == (1 if sent else 0)


# ------------------------------------------------ 5. message preservation


async def test_click_sends_the_original_message_with_the_action(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"buttons": "Snooze, Done"}, fake)
    await h.start()
    await h.input({"_msgid": "m1", "topic": "alarm", "payload": "Wake up", "room": 3})
    assert h.sent == []  # nothing is sent until the user acts
    fake.notified[0]["on_action"]("1")
    await h.wait(0.01)
    assert h.sent == [
        (0, {"_msgid": "m1", "topic": "alarm", "payload": "Done", "room": 3, "action": "Done", "button": 1}),
    ]


async def test_clipboard_write_passes_the_message_on_unchanged(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Clipboard, {"mode": "write"}, fake)
    await h.start()
    msg = {"_msgid": "m1", "topic": "t", "payload": {"a": 1}, "extra": "keep"}
    before = copy.deepcopy(msg)
    await h.input(msg)
    assert h.sent == [(0, before)]
    assert msg == before  # the node did not rewrite the payload in place


async def test_clipboard_read_keeps_the_other_keys(make_node) -> None:
    fake = FakeSystem()
    fake._clip.text = "copied"
    h = make_node(Clipboard, {"mode": "read"}, fake)
    await h.start()
    await h.input({"_msgid": "m2", "topic": "t", "payload": "ignored", "extra": 1})
    assert h.sent == [(0, {"_msgid": "m2", "topic": "t", "payload": "copied", "extra": 1})]


async def test_watch_message_carries_only_the_text_and_the_topic(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {"name": "copies"}, fake)
    await h.start()
    fake._clip.change("hi")
    await h.wait(0.01)
    out, msg = h.sent[0]
    assert out == 0
    assert set(msg) == {"_msgid", "payload", "topic"}


async def test_notify_sends_nothing_when_it_shows_the_notification(make_node) -> None:
    h = make_node(Notify, {})
    await h.start()
    await h.input({"payload": "x"})
    assert h.sent == []


# ------------------------------------------------ 6. errors


async def test_notification_failure_propagates_with_its_reason(make_node) -> None:
    fake = FakeSystem()
    fake.notify_error = DesktopError("no notification service is running (mako, dunst, swaync…)")
    h = make_node(Notify, {}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="no notification service"):
        await h.input({"payload": "x"})
    assert h.sent == []


async def test_failed_notification_leaves_no_click_handler_to_forget(make_node) -> None:
    fake = FakeSystem()
    fake.notify_error = DesktopError("refused")
    h = make_node(Notify, {}, fake)
    await h.start()
    with pytest.raises(DesktopError):
        await h.input({"payload": "x"})
    await h.stop()
    assert fake.forgotten == []


@pytest.mark.parametrize("mode", ["write", "read"])
async def test_clipboard_unavailable_raises_and_sends_nothing(make_node, mode: str) -> None:
    fake = FakeSystem()
    fake.clip_error = DesktopError("the clipboard needs xclip")
    h = make_node(Clipboard, {"mode": mode}, fake)
    await h.start()
    with pytest.raises(DesktopError, match="needs xclip"):
        await h.input({"payload": "x"})
    assert h.sent == []


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("write", "clipboard write failed (wl-copy exited with 1)"),
        ("read", "clipboard read failed: no selection"),
    ],
)
async def test_clipboard_failure_raises_and_sends_nothing(make_node, mode: str, message: str) -> None:
    fake = FakeSystem()
    fake._clip.fail = DesktopError(message)
    h = make_node(Clipboard, {"mode": mode}, fake)
    await h.start()
    with pytest.raises(DesktopError, match=re.escape(message)):
        await h.input({"payload": "x"})
    assert h.sent == []
    assert fake._clip.writes == []


async def test_watch_without_a_clipboard_shows_red_and_does_not_crash(make_node) -> None:
    fake = FakeSystem()
    fake.clip_error = DesktopError("the clipboard needs xclip")
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()  # must not raise
    assert h.status == {"color": "red", "text": "the clipboard needs xclip"}
    assert h.sent == []
    await h.stop()  # nothing to unwatch: must not raise either


# ------------------------------------------------ 7. status
# Hotkey and ClipboardWatch statuses are covered above (yellow while registering, green watching,
# red when unavailable, statuses from the registry). Clearing the status on stop is done by the
# runtime (Runtime._stop_node), not by the node, so it is covered in the integration section.


async def test_notify_and_clipboard_never_set_a_status(make_node) -> None:
    n = make_node(Notify, {}, FakeSystem())
    c = make_node(Clipboard, {}, FakeSystem())
    await n.start()
    await c.start()
    await n.input({"payload": "x"})
    await c.input({"payload": "x"})
    assert n.status is None and c.status is None


# ------------------------------------------------ 8. lifecycle


async def test_hotkey_stop_unregisters_the_shortcut(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    await h.stop()
    assert fake.hotkeys.registered == []


async def test_hotkey_stop_without_start_is_harmless(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.stop()
    assert fake.hotkeys.registered == []


async def test_hotkey_start_stop_start_registers_again_and_works(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {"name": "k"}, fake)
    await h.start()
    await h.stop()
    await h.start()
    assert len(fake.hotkeys.registered) == 1
    _, _, press, _ = fake.hotkeys.registered[0]
    press()
    await h.wait(0.01)
    assert [m["topic"] for _, m in h.sent] == ["k"]


async def test_press_still_pending_when_the_node_stops_is_dropped(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    _, _, press, _ = fake.hotkeys.registered[0]
    press()  # the send task has not run yet
    await h.stop()
    await h.wait(0.01)
    assert h.sent == []


async def test_callback_kept_from_before_stop_sends_nothing(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Hotkey, {}, fake)
    await h.start()
    _, _, press, _ = fake.hotkeys.registered[0]
    await h.stop()
    press()
    await h.wait(0.01)
    assert h.sent == []


async def test_watch_stop_unwatches_and_nothing_is_sent_after(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    await h.stop()
    assert fake._clip.listeners == []
    fake._clip.change("after stop")
    await h.wait(0.01)
    assert h.sent == []


async def test_watch_stop_without_start_is_harmless(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.stop()
    assert fake._clip.listeners == []


async def test_watch_start_stop_start_listens_again_and_sends_once(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    await h.stop()
    await h.start()
    assert len(fake._clip.listeners) == 1
    fake._clip.change("again")
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == ["again"]


async def test_change_still_pending_when_the_node_stops_is_dropped(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    fake._clip.change("late")  # the send task has not run yet
    await h.stop()
    await h.wait(0.01)
    assert h.sent == []


async def test_listener_kept_from_before_stop_sends_nothing(make_node) -> None:
    fake = FakeSystem()
    h = make_node(ClipboardWatch, {}, fake)
    await h.start()
    listener = fake._clip.listeners[0]
    await h.stop()
    listener("after stop")
    await h.wait(0.01)
    assert h.sent == []


async def test_notify_stop_forgets_the_click_handler_of_every_notification(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.input({"payload": "a"})
    await h.input({"payload": "b"})
    handlers = [n["on_action"] for n in fake.notified]
    await h.stop()
    assert fake.forgotten == handlers
    await h.stop()  # second stop forgets nothing more
    assert fake.forgotten == handlers


async def test_notify_stop_without_notifications_forgets_nothing(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.stop()
    assert fake.forgotten == []


async def test_click_still_pending_when_the_node_stops_is_dropped(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {}, fake)
    await h.start()
    await h.input({"payload": "x"})
    fake.notified[0]["on_action"]("0")  # the send task has not run yet
    await h.stop()
    await h.wait(0.01)
    assert h.sent == []


async def test_notify_keeps_working_after_a_restart(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"buttons": "Done"}, fake)
    await h.start()
    await h.input({"payload": "first"})
    await h.stop()
    await h.start()
    await h.input({"payload": "second"})
    fake.notified[1]["on_action"]("0")
    await h.wait(0.01)
    assert [m["payload"] for _, m in h.sent] == ["Done"]
    assert len(fake.notified) == 2


async def test_no_click_answered_after_stop_even_beyond_the_window(make_node) -> None:
    fake = FakeSystem()
    h = make_node(Notify, {"buttons": "Ok"}, fake)
    await h.start()
    for i in range(MAX_PENDING_NOTIFICATIONS + 1):
        await h.input({"payload": i})
    await h.stop()
    oldest = fake.notified[0]["on_action"]  # no longer tracked by the node, maybe still routed
    oldest("0")
    oldest("default")
    await h.wait(0.01)
    assert h.sent == []


# Clipboard has no start/stop work at all (no task, no subscription, no resource): nothing to test
# for the lifecycle beyond what the runtime does (its worker is cancelled on stop).


# ------------------------------------------------ 9. timing
# Not applicable: none of the four nodes has a timer. Hotkey's debounce and the clipboard polling
# live in the system layer (Hotkeys, Clipboard), and Notify's timeout is handed to the OS.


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


async def test_hotkey_press_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("hk", "desktop-hotkey", [["dbg"]], name="open", shortcut="ctrl+alt+b"), nd("dbg", "debug")))
    assert rt.statuses["hk"] == {"color": "yellow", "text": "registering…"}
    _, _, press, _ = fake.hotkeys.registered[0]
    press()
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert entry["value"]["payload"] == "Ctrl+Alt+B"
    assert entry["topic"] == "open"


async def test_removing_the_hotkey_releases_the_shortcut(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("hk", "desktop-hotkey")))
    assert len(fake.hotkeys.registered) == 1
    res = await rt.deploy([])
    assert res.stopped == 1
    assert fake.hotkeys.registered == []
    assert "hk" not in rt.statuses


async def test_notification_click_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("n", "desktop-notify", [["dbg"]], buttons="Snooze, Done"), nd("dbg", "debug")))
    rt.inject("n", {"_msgid": "m1", "topic": "alarm", "payload": "Wake up"})
    await until(lambda: fake.notified)
    fake.notified[0]["on_action"]("1")
    await until(lambda: debug_entries(rt))
    value = debug_entries(rt)[0]["value"]
    assert (value["payload"], value["action"], value["button"], value["topic"]) == ("Done", "Done", 1, "alarm")


async def test_notification_failure_is_caught_by_a_catch_node(rt: Runtime) -> None:
    fake = FakeSystem()
    fake.notify_error = DesktopError("no notification service is running (mako, dunst, swaync…)")
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("n", "desktop-notify", [[]]), nd("catch", "catch", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("n", {"payload": "x"})
    await until(lambda: debug_entries(rt))
    error = debug_entries(rt)[0]["value"]["error"]
    assert "no notification service" in error["message"]
    assert error["source"]["id"] == "n"


async def test_clipboard_write_then_read_through_wires(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(
        flow(
            nd("w", "desktop-clipboard", [["r"]], mode="write"),
            nd("r", "desktop-clipboard", [["dbg"]], mode="read"),
            nd("dbg", "debug"),
        )
    )
    rt.inject("w", {"payload": {"a": 1}})
    await until(lambda: debug_entries(rt))
    assert fake._clip.writes == ['{"a": 1}']
    assert debug_entries(rt)[0]["value"]["payload"] == '{"a": 1}'


async def test_clipboard_unavailable_is_caught_by_a_catch_node(rt: Runtime) -> None:
    fake = FakeSystem()
    fake.clip_error = DesktopError("the clipboard needs xclip")
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("c", "desktop-clipboard", mode="read"), nd("catch", "catch", [["dbg"]]), nd("dbg", "debug")))
    rt.inject("c", {"payload": "x"})
    await until(lambda: debug_entries(rt))
    assert "xclip" in debug_entries(rt)[0]["value"]["error"]["message"]


async def test_clipboard_change_reaches_the_debug_node(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("w", "desktop-clipboard-watch", [["dbg"]], name="copies"), nd("dbg", "debug")))
    assert rt.statuses["w"] == {"color": "green", "text": "watching"}
    fake._clip.change("copied text")
    await until(lambda: debug_entries(rt))
    entry = debug_entries(rt)[0]
    assert entry["value"]["payload"] == "copied text"
    assert entry["topic"] == "copies"


async def test_removing_the_clipboard_watch_stops_listening(rt: Runtime) -> None:
    fake = FakeSystem()
    rt.services["desktop"] = fake
    await rt.deploy(flow(nd("w", "desktop-clipboard-watch")))
    assert len(fake._clip.listeners) == 1
    res = await rt.deploy([])
    assert res.stopped == 1
    assert fake._clip.listeners == []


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
    assert section(md, "Outputs"), f"{cls.type}: missing '### Outputs'"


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
