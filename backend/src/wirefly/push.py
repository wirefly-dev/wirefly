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


def service(runtime: Any) -> PushService:
    """The runtime's push service, made on first use (tests put their own in `runtime.services`)."""
    found = runtime.services.get("push")
    if found is None:
        if getattr(runtime, "project_root", None) is None:
            raise RuntimeError("no project folder: notifications need one for their key and devices")
        found = runtime.services["push"] = PushService(runtime.project_root)
    return found
