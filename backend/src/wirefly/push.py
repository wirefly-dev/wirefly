"""Web Push: notifications sent to the phones and browsers that asked for them, with no outside service.

A device subscribes from Wirefly's settings: its browser gives an *endpoint* (a URL at Apple, Google or
Mozilla) and two keys. To notify it, Wirefly encrypts the message for that device (RFC 8291, aes128gcm)
and posts it to the endpoint, signed with the project's own key (VAPID, RFC 8292). The push service only
relays the encrypted bytes.

Files, in `<project>/push/` (kept out of git): `vapid.pem`, the project's private key, made on first use;
`devices.json`, the subscribed devices.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import struct
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .project import data_dir, write_file

log = logging.getLogger(__name__)

SUBJECT = "https://wirefly.dev"  # the VAPID contact: push services want a URL or a mailto:
MAX_PAYLOAD = 3000  # bytes of JSON: push services take about 4 KB once encrypted
MAX_DEVICES = 200
MAX_KEPT = 100  # notifications kept in push/sent.json, for the dashboard's list
MAX_ACTIONS = 2  # buttons on a notification: Chrome shows two
MAX_ANSWERS = 20  # taps on a button kept with each notification
RECORD_SIZE = 4096


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hmac(key: bytes, data: bytes) -> bytes:
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None, sender: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """The body of a push message for one device (RFC 8291, aes128gcm, one record)."""
    ua_public = unb64u(p256dh)
    secret = unb64u(auth)
    if len(ua_public) != 65 or len(secret) != 16:
        raise ValueError("not a push subscription's keys")
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    as_public = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    prk_key = _hmac(secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)  # \x02: the last (and only) record
    return salt + struct.pack(">IB", RECORD_SIZE, len(as_public)) + as_public + body


def vapid_authorization(endpoint: str, key: ec.EllipticCurvePrivateKey, subject: str = SUBJECT, now: float | None = None) -> str:
    """The Authorization header for a push to `endpoint` (RFC 8292): a signed token, 12 hours long."""
    url = urlsplit(endpoint)
    claims = {"aud": f"{url.scheme}://{url.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": subject}
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    der = key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    token = f"{head}.{body}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={b64u(_point(key.public_key()))}"


@dataclass
class Device:
    id: str
    endpoint: str
    p256dh: str
    auth: str
    name: str = ""
    user: str | None = None  # the account that subscribed it (None: no sign-in)
    created: float = field(default_factory=time.time)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "user": self.user, "created": self.created, "service": urlsplit(self.endpoint).netloc}


@dataclass
class Sent:
    sent: int = 0
    failed: int = 0
    removed: int = 0  # devices the push service says are gone (unsubscribed, app removed)


class PushService:
    """The project's key and devices, and the sending. One per Wirefly (runtime.services["push"])."""

    def __init__(self, root: Path, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.root = root
        self.folder = root / "push"  # made (and kept out of git) at the first write: reading changes nothing
        self._lock = threading.Lock()
        self._key: ec.EllipticCurvePrivateKey | None = None
        self._transport = transport
        self.devices: list[Device] = self._load()
        self._kept: list[dict[str, Any]] | None = None  # read at first use

    # ---- the key

    @property
    def key(self) -> ec.EllipticCurvePrivateKey:
        if self._key is None:
            pem = self.folder / "vapid.pem"
            if pem.exists():
                loaded = serialization.load_pem_private_key(pem.read_bytes(), password=None)
                if not isinstance(loaded, ec.EllipticCurvePrivateKey):
                    raise ValueError(f"{pem}: not an EC private key")
                self._key = loaded
            else:
                data_dir(self.root, "push")
                self._key = ec.generate_private_key(ec.SECP256R1())
                data = self._key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
                write_file(pem, data.decode(), mode=0o600)
        return self._key

    def public_key(self) -> str:
        """What a browser subscribes with (applicationServerKey)."""
        return b64u(_point(self.key.public_key()))

    # ---- devices

    def _load(self) -> list[Device]:
        path = self.folder / "devices.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            return [Device(**d) for d in raw if isinstance(d, dict)]
        except (ValueError, TypeError) as exc:
            log.warning("push devices not read (%s): starting with none", exc)
            return []

    def _save(self) -> None:
        data_dir(self.root, "push")
        path = self.folder / "devices.json"
        write_file(path, json.dumps([asdict(d) for d in self.devices], indent=2), mode=0o600)

    def subscribe(self, endpoint: str, p256dh: str, auth: str, name: str, user: str | None) -> Device:
        """Add a device, or update it when its endpoint is already known (a browser subscribing again)."""
        if urlsplit(endpoint).scheme != "https":
            raise ValueError("a push endpoint is an https URL")
        encrypt(b"", p256dh, auth)  # checks the keys
        with self._lock:
            old = next((d for d in self.devices if d.endpoint == endpoint), None)
            if old:
                old.p256dh, old.auth, old.name, old.user = p256dh, auth, name or old.name, user
                self._save()
                return old
            if len(self.devices) >= MAX_DEVICES:
                raise ValueError(f"at most {MAX_DEVICES} devices")
            d = Device(id=uuid.uuid4().hex[:12], endpoint=endpoint, p256dh=p256dh, auth=auth, name=name, user=user)
            self.devices.append(d)
            self._save()
            return d

    def remove(self, device_id: str) -> bool:
        with self._lock:
            kept = [d for d in self.devices if d.id != device_id]
            if len(kept) == len(self.devices):
                return False
            self.devices = kept
            self._save()
            return True

    def find(self, device_id: str) -> Device | None:
        return next((d for d in self.devices if d.id == device_id), None)

    def chosen(self, to: list[str] | None) -> list[Device]:
        """The devices `to` names, by account or device name (case ignored); all of them for None or []."""
        if not to:
            return list(self.devices)
        want = {t.strip().lower() for t in to if t.strip()}
        return [d for d in self.devices if (d.user or "").lower() in want or d.name.lower() in want]

    # ---- sending

    async def send(self, message: dict[str, Any], devices: list[Device], urgency: str = "normal", ttl: int = 86400) -> Sent:
        """Encrypt and post `message` (JSON) to each device. Devices that are gone are forgotten."""
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()
        if len(payload) > MAX_PAYLOAD:
            raise ValueError(f"notification too long: {len(payload)} bytes, at most {MAX_PAYLOAD}")
        result = Sent()
        gone: list[str] = []
        async with httpx.AsyncClient(timeout=15, transport=self._transport) as client:

            async def one(d: Device) -> None:
                try:
                    r = await client.post(
                        d.endpoint,
                        content=encrypt(payload, d.p256dh, d.auth),
                        headers={
                            "Authorization": vapid_authorization(d.endpoint, self.key),
                            "Content-Encoding": "aes128gcm",
                            "Content-Type": "application/octet-stream",
                            "TTL": str(ttl),
                            "Urgency": urgency,
                        },
                    )
                except (httpx.HTTPError, ValueError) as exc:
                    log.warning("push to %s failed: %s", d.name or d.id, exc)
                    result.failed += 1
                    return
                if r.status_code in (404, 410):
                    gone.append(d.id)
                    result.removed += 1
                elif r.is_success:
                    result.sent += 1
                else:
                    log.warning("push to %s refused: %s %s", d.name or d.id, r.status_code, r.text[:200])
                    result.failed += 1

            await asyncio.gather(*(one(d) for d in devices))
        for g in gone:
            self.remove(g)
        return result


    # ---- the notifications sent: kept for the dashboard, and for their buttons

    def _sent(self) -> list[dict[str, Any]]:
        if self._kept is None:
            path = self.folder / "sent.json"
            try:
                raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
                self._kept = [r for r in raw if isinstance(r, dict) and isinstance(r.get("id"), str)][-MAX_KEPT:]
            except (ValueError, OSError) as exc:
                log.warning("sent notifications not read (%s): starting with none", exc)
                self._kept = []
        return self._kept

    def _save_sent(self) -> None:
        data_dir(self.root, "push")
        write_file(self.folder / "sent.json", json.dumps(self._sent(), ensure_ascii=False, separators=(",", ":")), mode=0o600)

    async def notify(
        self,
        note: dict[str, Any],
        devices: list[Device],
        *,
        actions: list[str] | None = None,
        node: str = "",
        urgency: str = "normal",
    ) -> tuple[Sent, dict[str, Any]]:
        """Send a notification and keep it: what the dashboard lists, and what a tap on a button answers.

        Each notification has its own random token, sent only (encrypted) to its devices: a tap on a
        button sends it back, so no one else can answer it.
        """
        actions = [a.strip()[:40] for a in (actions or []) if a.strip()][:MAX_ACTIONS]
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex[:16],
            "token": secrets.token_urlsafe(16),
            "time": time.time(),
            **{k: note[k] for k in ("title", "body", "url", "tag") if k in note},
            "node": node,
            "users": sorted({d.user for d in devices if d.user}),
            "devices": sorted({d.name for d in devices if d.name}),
            "actions": actions,
            "answers": [],
        }
        message = {**note, "id": record["id"]}
        if actions:
            message |= {"token": record["token"], "actions": actions}
        sent = await self.send(message, devices, urgency=urgency)
        record |= {"sent": sent.sent, "failed": sent.failed}
        if sent.sent:  # one no device got is not a notification
            with self._lock:
                kept = self._sent()
                kept.append(record)
                del kept[:-MAX_KEPT]
                self._save_sent()
        return sent, record

    def sent_to(self, user: str | None, everyone: bool) -> list[dict[str, Any]]:
        """The notifications kept, newest first: all of them, or those sent to the account's devices."""
        out = [r for r in reversed(self._sent()) if everyone or (user is not None and user in r.get("users", []))]
        return [{k: v for k, v in r.items() if k != "token"} for r in out]

    def answer(self, note_id: str, token: str, action: int, by: str | None, endpoint: str = "") -> tuple[dict[str, Any], dict[str, Any]]:
        """A tap on a notification's button: the notification, and the answer kept with it.

        Raises KeyError for an unknown notification or a wrong token, IndexError for no such button.
        """
        with self._lock:
            record = next((r for r in self._sent() if r["id"] == note_id), None)
            if record is None or not secrets.compare_digest(str(record.get("token", "")), token):
                raise KeyError(note_id)
            if not 0 <= action < len(record.get("actions", [])):
                raise IndexError(action)
            device = next((d for d in self.devices if endpoint and d.endpoint == endpoint), None)
            answer = {"action": record["actions"][action], "index": action, "by": by, "device": device.name if device else "", "time": time.time()}
            record["answers"] = [*record.get("answers", []), answer][-MAX_ANSWERS:]
            self._save_sent()
        return {k: v for k, v in record.items() if k != "token"}, answer


def service(runtime: Any) -> PushService:
    """The runtime's push service, made on first use (tests put their own in `runtime.services`)."""
    found = runtime.services.get("push")
    if found is None:
        if getattr(runtime, "project_root", None) is None:
            raise RuntimeError("no project folder: notifications need one for their key and devices")
        found = runtime.services["push"] = PushService(runtime.project_root)
    return found
