"""Web Push: encryption (RFC 8291), VAPID (RFC 8292), the devices, the sending, the API."""

from __future__ import annotations

import json
import stat
import struct
import time
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from wirefly.push import PushService, _hmac, b64u, encrypt, unb64u, vapid_authorization
from wirefly.server import create_app


class Phone:
    """A browser's side of a subscription: its keys, and the decryption a real one does."""

    def __init__(self, endpoint: str = "https://push.example.com/send/abc") -> None:
        self.endpoint = endpoint
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.secret = b"0123456789abcdef"
        self.public = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)

    @property
    def keys(self) -> dict[str, str]:
        return {"p256dh": b64u(self.public), "auth": b64u(self.secret)}

    def decrypt(self, body: bytes) -> bytes:
        salt, (rs, idlen) = body[:16], struct.unpack(">IB", body[16:21])
        sender = body[21 : 21 + idlen]
        assert rs == 4096 and idlen == 65
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
        ikm = _hmac(_hmac(self.secret, shared), b"WebPush: info\x00" + self.public + sender + b"\x01")
        prk = _hmac(salt, ikm)
        cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        plain = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
        assert plain.endswith(b"\x02")
        return plain[:-1]


# ------------------------------------------------------------------ encryption and VAPID


def test_a_phone_decrypts_what_is_sent_to_it():
    phone = Phone()
    body = encrypt('{"title":"Door"}'.encode(), **phone.keys)
    assert phone.decrypt(body) == b'{"title":"Door"}'


def test_each_message_has_its_own_salt_and_sender_key():
    phone = Phone()
    a, b = encrypt(b"x", **phone.keys), encrypt(b"x", **phone.keys)
    assert a[:16] != b[:16] and a[21:86] != b[21:86]


@pytest.mark.parametrize("keys", [{"p256dh": "short", "auth": b64u(b"0123456789abcdef")}, {"p256dh": b64u(b"\x04" + b"1" * 64), "auth": "x"}])
def test_bad_subscription_keys_are_refused(keys):
    with pytest.raises(ValueError):
        encrypt(b"x", **keys)


def test_the_vapid_header_is_signed_for_the_push_service():
    key = ec.generate_private_key(ec.SECP256R1())
    header = vapid_authorization("https://web.push.apple.com/abc/def", key, now=1000)
    token, k = header.removeprefix("vapid t=").split(", k=")
    head, claims, sig = token.split(".")
    assert json.loads(unb64u(claims)) == {"aud": "https://web.push.apple.com", "exp": 1000 + 12 * 3600, "sub": "https://wirefly.dev"}
    raw = unb64u(sig)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(k))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if wrong


# ------------------------------------------------------------------ the service


def test_the_key_is_made_once_kept_private_and_reused(tmp_path: Path):
    first = PushService(tmp_path).public_key()
    pem = tmp_path / "push" / "vapid.pem"
    assert stat.S_IMODE(pem.stat().st_mode) == 0o600
    assert PushService(tmp_path).public_key() == first
    assert "push/" in (tmp_path / ".gitignore").read_text()


def test_devices_are_added_updated_kept_and_removed(tmp_path: Path):
    push = PushService(tmp_path)
    phone = Phone()
    d = push.subscribe(phone.endpoint, name="iPhone", user="alice", **phone.keys)
    again = push.subscribe(phone.endpoint, name="", user="alice", **phone.keys)
    assert again.id == d.id and again.name == "iPhone" and len(push.devices) == 1
    assert stat.S_IMODE((tmp_path / "push" / "devices.json").stat().st_mode) == 0o600
    assert [x.id for x in PushService(tmp_path).devices] == [d.id]
    assert push.remove(d.id) and not push.remove(d.id)
    assert PushService(tmp_path).devices == []


def test_a_subscription_must_be_https(tmp_path: Path):
    with pytest.raises(ValueError, match="https"):
        PushService(tmp_path).subscribe("http://push.example.com/x", name="", user=None, **Phone().keys)


def test_a_broken_devices_file_is_not_fatal(tmp_path: Path):
    (tmp_path / "push").mkdir()
    (tmp_path / "push" / "devices.json").write_text("{nope")
    assert PushService(tmp_path).devices == []


def test_devices_are_chosen_by_account_or_name(tmp_path: Path):
    push = PushService(tmp_path)
    a = push.subscribe("https://p.example/a", name="Kitchen tablet", user="bob", **Phone().keys)
    b = push.subscribe("https://p.example/b", name="iPhone", user="alice", **Phone().keys)
    assert push.chosen(None) == push.chosen([]) == [a, b]
    assert push.chosen([" Alice "]) == [b]
    assert push.chosen(["kitchen tablet", "nobody"]) == [a]


def recorder(statuses: dict[str, int], seen: list[httpx.Request]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        code = statuses.get(str(request.url), 201)
        if code == 0:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(code, text="no")

    return httpx.MockTransport(handle)


async def test_sending_encrypts_for_each_device_and_counts(tmp_path: Path):
    seen: list[httpx.Request] = []
    urls = ["https://p.example/ok", "https://p.example/gone", "https://p.example/err", "https://p.example/down"]
    push = PushService(tmp_path, transport=recorder({urls[1]: 410, urls[2]: 500, urls[3]: 0}, seen))
    phones = {u: Phone(u) for u in urls}
    for u, p in phones.items():
        push.subscribe(u, name=u[-3:], user=None, **p.keys)
    result = await push.send({"title": "T", "body": "B"}, list(push.devices), urgency="high", ttl=60)
    assert (result.sent, result.failed, result.removed) == (1, 2, 1)
    assert sorted(d.endpoint for d in push.devices) == sorted([urls[0], urls[2], urls[3]])  # the gone one is forgotten
    ok = next(r for r in seen if str(r.url) == urls[0])
    assert ok.headers["Content-Encoding"] == "aes128gcm" and ok.headers["TTL"] == "60" and ok.headers["Urgency"] == "high"
    assert ok.headers["Authorization"].startswith("vapid t=")
    assert json.loads(phones[urls[0]].decrypt(ok.content)) == {"title": "T", "body": "B"}


async def test_a_too_long_notification_is_refused(tmp_path: Path):
    push = PushService(tmp_path, transport=recorder({}, []))
    with pytest.raises(ValueError, match="too long"):
        await push.send({"body": "x" * 4000}, [])


# ------------------------------------------------------------------ API


def test_the_api_subscribes_lists_tests_and_removes_a_device(tmp_path: Path):
    app = create_app(tmp_path)
    seen: list[httpx.Request] = []
    phone = Phone()
    with TestClient(app) as c:
        app.state.runtime.services["push"] = PushService(tmp_path, transport=recorder({}, seen))
        assert c.get("/api/account/push").json() == {"devices": []}
        key = c.post("/api/account/push/key").json()["key"]
        assert len(unb64u(key)) == 65 and c.post("/api/account/push/key").json()["key"] == key
        r = c.post("/api/account/push", json={"endpoint": phone.endpoint, "keys": phone.keys, "name": "My phone"})
        assert r.status_code == 200, r.text
        device = r.json()
        assert device["name"] == "My phone" and device["service"] == "push.example.com" and "endpoint" not in device
        assert [d["id"] for d in c.get("/api/account/push").json()["devices"]] == [device["id"]]
        assert c.post(f"/api/account/push/{device['id']}/test").status_code == 200
        assert json.loads(phone.decrypt(seen[-1].content))["tag"] == "wirefly-test"
        assert c.delete(f"/api/account/push/{device['id']}").status_code == 200
        assert c.delete(f"/api/account/push/{device['id']}").status_code == 404
        bad = c.post("/api/account/push", json={"endpoint": phone.endpoint, "keys": {"p256dh": "x", "auth": "y"}})
        assert bad.status_code == 422


def test_reading_the_devices_writes_nothing(tmp_path: Path):
    with TestClient(create_app(tmp_path)) as c:
        before = sorted(p.name for p in tmp_path.rglob("*"))
        assert c.get("/api/account/push").json() == {"devices": []}
        assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_a_test_notification_to_a_gone_device_says_so(tmp_path: Path):
    app = create_app(tmp_path)
    phone = Phone()
    with TestClient(app) as c:
        push = app.state.runtime.services["push"] = PushService(tmp_path, transport=recorder({phone.endpoint: 410}, []))
        d = push.subscribe(phone.endpoint, name="", user=None, **phone.keys)
        r = c.post(f"/api/account/push/{d.id}/test")
        assert r.status_code == 502 and "unsubscribed" in r.json()["detail"]


def _until(check, seconds: float = 3.0):
    end = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < end:
        time.sleep(0.02)
    return found


def test_a_tap_on_a_button_reaches_the_notify_node_through_the_api(tmp_path: Path):
    app = create_app(tmp_path)
    seen: list[httpx.Request] = []
    phone = Phone()
    node = lambda id, type, **config: {"id": id, "type": type, "x": 0, "y": 0, "config": config}  # noqa: E731
    flows = {
        "tabs": [
            {
                "id": "f1",
                "label": "F",
                "nodes": [
                    node("inj", "inject", payload="rang"),
                    node("n", "notify", title="Gate", buttons="Open, Ignore"),
                    node("dbg", "debug", complete="true"),
                ],
                "edges": [{"source": "inj", "output": 0, "target": "n"}, {"source": "n", "output": 1, "target": "dbg"}],
            }
        ]
    }
    with TestClient(app) as c:
        rt = app.state.runtime
        push = rt.services["push"] = PushService(tmp_path, transport=recorder({}, seen))
        push.subscribe(phone.endpoint, name="Pixel", user=None, **phone.keys)
        assert c.put("/api/flows", json=flows).status_code == 200
        assert c.post("/api/nodes/inj/inject").status_code == 200
        [note] = _until(lambda: c.get("/api/account/push/sent").json()["notifications"])
        assert (note["title"], note["body"], note["actions"], note["devices"], note["node"]) == ("Gate", "rang", ["Open", "Ignore"], ["Pixel"], "n")
        assert "token" not in note
        token = json.loads(phone.decrypt(seen[-1].content))["token"]

        tap = {"id": note["id"], "token": token, "action": 1, "endpoint": phone.endpoint}
        assert c.post("/api/account/push/answer", json={**tap, "token": "forged"}).status_code == 404
        assert c.post("/api/account/push/answer", json={**tap, "action": 5}).status_code == 404
        r = c.post("/api/account/push/answer", json=tap)
        assert r.json() == {"ok": True, "delivered": True}
        [entry] = _until(lambda: [e for e in rt.debug_log if e["kind"] == "debug"])
        assert (entry["value"]["payload"], entry["value"]["topic"], entry["value"]["device"]) == ("Ignore", "Gate", "Pixel")
        [note] = c.get("/api/account/push/sent").json()["notifications"]
        assert [(a["action"], a["device"]) for a in note["answers"]] == [("Ignore", "Pixel")]
