"""Tests for the Notify node (a push notification to the subscribed devices).

Checklist items that do not apply:
- 9 (timing): Notify has no timers.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from wirefly.nodes.notify import Notify
from wirefly.push import PushService
from wirefly.registry import default_registry
from wirefly.runtime import FlowDef, NodeDef, Runtime
from wirefly.testing import NodeHarness


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_push import Phone  # noqa: E402  (a browser's side of a subscription)

REG = default_registry()


class Relay:
    """The push services: what each device received, decrypted."""

    def __init__(self, gone: set[str] | None = None) -> None:
        self.phones: dict[str, Phone] = {}
        self.got: dict[str, list[dict]] = {}
        self.gone = gone or set()
        self.ids: list[str] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url in self.gone:
                return httpx.Response(410)
            note = json.loads(self.phones[url].decrypt(request.content))
            self.ids.append(note.pop("id"))  # each notification's own id, for its buttons and the dashboard
            self.got.setdefault(url, []).append(note)
            return httpx.Response(201)

        return httpx.MockTransport(handle)

    def add(self, push: PushService, name: str, user: str | None) -> str:
        url = f"https://push.example.com/{name.replace(' ', '-')}"
        self.phones[url] = Phone(url)
        push.subscribe(url, name=name, user=user, **self.phones[url].keys)
        return url


@pytest.fixture
def relay(tmp_path: Path):
    r = Relay()
    r.push = PushService(tmp_path, transport=r.transport())  # type: ignore[attr-defined]
    return r


async def harness(relay: Relay, **config) -> NodeHarness:
    h = NodeHarness(Notify, config)
    h.rt.services["push"] = relay.push  # type: ignore[attr-defined]
    await h.start()
    return h


# ---------------------------------------------------------------- 1. metadata & schema


def test_describe_reports_type_category_ports_and_help():
    d = Notify.describe()
    assert (d["type"], d["label"], d["category"], d["inputs"], d["outputs"]) == ("notify", "Notify", "common", 1, 2)
    props = d["config"]["properties"]
    assert props["title"]["format"] == "template" and props["body"]["default"] == "{{ payload }}"
    assert props["recipients"]["x-show-if"] == {"to": "some"}
    help_text = Notify.help_text()
    for section in ("### Inputs", "### Outputs", "### Configuration", "### Details"):
        assert section in help_text


# ---------------------------------------------------------------- 2. config validation


@pytest.mark.parametrize("bad", [{"to": "everyone"}, {"tag": "x" * 101}, {"title": "x" * 501}])
def test_invalid_config_is_rejected(bad):
    with pytest.raises(ValidationError):
        Notify.Config.model_validate(bad)


def test_a_template_syntax_error_stops_the_node_at_start(relay):
    with pytest.raises(Exception, match="unexpected|expected"):
        asyncio.run(harness(relay, title="{{ oops"))


# ---------------------------------------------------------------- 3. modes


async def test_all_devices_get_the_rendered_notification(relay):
    a = relay.add(relay.push, "iPhone", "alice")
    b = relay.add(relay.push, "Pixel", "bob")
    h = await harness(relay, title="{{ topic }}", body="It is {{ payload }}°C", url="/#/dashboard/home", tag="temp")
    await h.input({"payload": 31, "topic": "Living room", "_msgid": "m1"})
    expected = {"title": "Living room", "body": "It is 31°C", "url": "/#/dashboard/home", "tag": "temp"}
    assert relay.got == {a: [expected], b: [expected]}
    [(port, out)] = h.sent
    assert port == 0 and out["push"] == {"sent": 2, "failed": 0, "removed": 0, "id": relay.ids[0]}
    assert h.status == {"color": "green", "text": "sent to 2"}


async def test_some_devices_by_account_or_name(relay):
    a = relay.add(relay.push, "iPhone", "alice")
    relay.add(relay.push, "Pixel", "bob")
    k = relay.add(relay.push, "Kitchen tablet", None)
    h = await harness(relay, to="some", recipients="Alice, kitchen tablet")
    await h.input({"payload": "hi"})
    assert sorted(relay.got) == sorted([a, k])


async def test_msg_overrides_title_url_and_to(relay):
    relay.add(relay.push, "iPhone", "alice")
    b = relay.add(relay.push, "Pixel", "bob")
    h = await harness(relay)
    await h.input({"payload": "x", "title": "Door", "url": "https://example.com", "to": ["bob"]})
    assert relay.got == {b: [{"title": "Door", "body": "x", "url": "https://example.com"}]}
    await h.input({"payload": "y", "to": "bob"})
    assert len(relay.got[b]) == 2


async def test_urgent_asks_for_high_urgency(tmp_path):
    seen: list[httpx.Request] = []
    phone = Phone()
    push = PushService(tmp_path, transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(201))[1]))
    push.subscribe(phone.endpoint, name="", user=None, **phone.keys)
    h = NodeHarness(Notify, {"urgent": True})
    h.rt.services["push"] = push
    await h.start()
    await h.input({"payload": 1})
    assert seen[0].headers["Urgency"] == "high"


# ---------------------------------------------------------------- 4. input edge cases


@pytest.mark.parametrize("payload, body", [(None, "None"), ("", ""), ({"a": 1}, "{'a': 1}"), (b"x", "b'x'")])
async def test_any_payload_renders(relay, payload, body):
    url = relay.add(relay.push, "iPhone", None)
    h = await harness(relay)
    await h.input({"payload": payload})
    assert relay.got[url][0]["body"] == body


async def test_a_missing_payload_and_an_empty_title_fall_back(relay):
    url = relay.add(relay.push, "iPhone", None)
    h = await harness(relay, title="{{ nothing }}", url="")
    await h.input({})
    assert relay.got[url] == [{"title": "Wirefly", "body": "", "url": "/"}]


async def test_a_long_text_is_cut(relay):
    url = relay.add(relay.push, "iPhone", None)
    h = await harness(relay)
    await h.input({"payload": "é" * 1500})
    assert len(relay.got[url][0]["body"]) == 1000


# ---------------------------------------------------------------- 5. message preservation


async def test_the_message_goes_on_unchanged_but_push(relay):
    relay.add(relay.push, "iPhone", None)
    h = await harness(relay)
    await h.input({"payload": 1, "topic": "t", "_msgid": "m1", "extra": [1]})
    [(_, out)] = h.sent
    assert {k: out[k] for k in ("payload", "topic", "_msgid", "extra")} == {"payload": 1, "topic": "t", "_msgid": "m1", "extra": [1]}


# ---------------------------------------------------------------- 6. errors and 7. status


async def test_no_device_is_a_yellow_status_not_an_error(relay):
    h = await harness(relay)
    await h.input({"payload": 1})
    assert h.status["text"] == "no device subscribed" and h.status["color"] == "yellow"
    assert h.sent[0][1]["push"] == {"sent": 0, "failed": 0, "removed": 0, "id": ""}


async def test_no_device_matching_to(relay):
    relay.add(relay.push, "iPhone", "alice")
    h = await harness(relay, to="some", recipients="bob")
    await h.input({"payload": 1})
    assert h.status["text"] == "no device matches To"


async def test_to_some_with_nobody_named_is_an_error(relay):
    h = await harness(relay, to="some", recipients=" , ")
    with pytest.raises(ValueError, match="no account or device"):
        await h.input({"payload": 1})


async def test_a_gone_device_is_forgotten_and_counted(tmp_path):
    relay = Relay(gone={"https://push.example.com/old"})
    relay.push = PushService(tmp_path, transport=relay.transport())  # type: ignore[attr-defined]
    relay.add(relay.push, "old", None)
    relay.add(relay.push, "new", None)
    h = await harness(relay)
    await h.input({"payload": 1})
    assert h.sent[0][1]["push"] == {"sent": 1, "failed": 0, "removed": 1, "id": relay.ids[0]}
    assert [d.name for d in relay.push.devices] == ["new"]


async def test_every_device_failing_is_red(tmp_path):
    phone = Phone()
    push = PushService(tmp_path, transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    push.subscribe(phone.endpoint, name="", user=None, **phone.keys)
    h = NodeHarness(Notify, {})
    h.rt.services["push"] = push
    await h.start()
    await h.input({"payload": 1})
    assert h.status["color"] == "red" and h.sent[0][1]["push"]["failed"] == 1


async def test_without_a_project_folder_it_is_an_error():
    h = NodeHarness(Notify, {})
    await h.start()
    with pytest.raises(RuntimeError, match="project folder"):
        await h.input({"payload": 1})


# ---------------------------------------------------------------- 8. lifecycle


async def test_start_stop_start(relay):
    url = relay.add(relay.push, "iPhone", None)
    h = await harness(relay)
    await h.stop()
    await h.start()
    await h.input({"payload": 1})
    assert len(relay.got[url]) == 1


# ---------------------------------------------------------------- 10. integration


async def test_in_a_runtime_wired_to_debug(relay):
    url = relay.add(relay.push, "iPhone", None)
    rt = Runtime(REG)
    rt.services["push"] = relay.push  # type: ignore[attr-defined]
    try:
        await rt.deploy(
            [
                FlowDef(
                    id="f1",
                    label="F",
                    nodes=[
                        NodeDef(id="inj", type="inject", flow_id="f1", config={"payload": "open"}, wires=[["n"]]),
                        NodeDef(id="n", type="notify", flow_id="f1", config={"title": "Door"}, wires=[["dbg"]]),
                        NodeDef(id="dbg", type="debug", flow_id="f1", config={"complete": "true"}),
                    ],
                )
            ]
        )
        rt.inject("inj")
        for _ in range(50):
            await asyncio.sleep(0.01)
            if any(e["kind"] == "debug" for e in rt.debug_log):
                break
        assert relay.got[url] == [{"title": "Door", "body": "open", "url": "/"}]
        [entry] = [e for e in rt.debug_log if e["kind"] == "debug"]
        assert entry["value"]["push"]["sent"] == 1
    finally:
        await rt.stop()


# ---------------------------------------------------------------- buttons and the list of sent notifications


async def test_buttons_go_with_a_token_and_a_tap_comes_out_of_the_button_output(relay):
    url = relay.add(relay.push, "Pixel", "bob")
    h = await harness(relay, title="Gate", buttons="Open the gate, , Ignore, Third", tag="gate")
    await h.input({"payload": "someone rang"})
    [note] = relay.got[url]
    assert note["actions"] == ["Open the gate", "Ignore"]  # at most two, the empty one skipped
    token = note.pop("token")
    assert note == {"title": "Gate", "body": "someone rang", "url": "/", "tag": "gate", "actions": ["Open the gate", "Ignore"]}

    record, answer = relay.push.answer(relay.ids[0], token, 0, "bob", url)
    assert (answer["action"], answer["by"], answer["device"]) == ("Open the gate", "bob", "Pixel")
    await h.node.on_answer(record, answer)
    port, msg = h.sent[-1]
    assert port == 1 and (msg["payload"], msg["topic"], msg["by"], msg["device"]) == ("Open the gate", "gate", "bob", "Pixel")
    assert msg["notification"] == {"id": relay.ids[0], "title": "Gate", "body": "someone rang", "url": "/", "tag": "gate"}

    with pytest.raises(KeyError):
        relay.push.answer(relay.ids[0], "forged", 0, "eve")
    with pytest.raises(IndexError):
        relay.push.answer(relay.ids[0], token, 2, "bob")


async def test_msg_buttons_replace_the_configured_ones_and_no_buttons_send_no_token(relay):
    url = relay.add(relay.push, "Pixel", None)
    h = await harness(relay, buttons="A, B")
    await h.input({"payload": 1, "buttons": ["Yes"]})
    await h.input({"payload": 2, "buttons": []})
    first, second = relay.got[url]
    assert first["actions"] == ["Yes"] and "token" in first
    assert "actions" not in second and "token" not in second


async def test_sent_notifications_are_kept_per_account_without_their_token(relay, tmp_path):
    relay.add(relay.push, "iPhone", "alice")
    relay.add(relay.push, "Pixel", "bob")
    h = await harness(relay, to="some", recipients="bob", buttons="Ok")
    await h.input({"payload": "for bob"})
    h2 = await harness(relay)
    await h2.input({"payload": "for all"})
    assert [n["body"] for n in relay.push.sent_to("alice", False)] == ["for all"]
    assert [n["body"] for n in relay.push.sent_to("bob", False)] == ["for all", "for bob"]
    assert [n["body"] for n in relay.push.sent_to(None, True)] == ["for all", "for bob"]
    assert all("token" not in n for n in relay.push.sent_to(None, True))
    again = PushService(tmp_path)  # read back from push/sent.json
    assert [n["body"] for n in again.sent_to("bob", False)] == ["for all", "for bob"]
    assert oct((tmp_path / "push" / "sent.json").stat().st_mode & 0o777) == "0o600"


async def test_only_the_last_hundred_are_kept_and_none_that_reached_no_device(relay, monkeypatch):
    monkeypatch.setattr("wirefly.push.MAX_KEPT", 3)
    relay.add(relay.push, "Pixel", None)
    h = await harness(relay)
    for i in range(5):
        await h.input({"payload": i})
    assert [n["body"] for n in relay.push.sent_to(None, True)] == ["4", "3", "2"]
    relay.gone.add("https://push.example.com/Pixel")
    await h.input({"payload": "lost"})
    assert [n["body"] for n in relay.push.sent_to(None, True)] == ["4", "3", "2"]
