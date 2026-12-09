"""The sign-in logic, apart from HTTP: accounts, sessions, access tokens, TOTP, recovery codes, passkeys."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import passwords, totp
from .roles import ROLES, check_role
from .store import AuthStore

log = logging.getLogger("wirefly.auth")

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
SESSION_COOKIE = "wirefly_session"
REMEMBER_IDLE = 30 * 86400  # a session kept ("Stay signed in"): 30 days after its last use
BROWSER_IDLE = 12 * 3600  # otherwise: 12 hours
TICKET_LIFE = 300  # between the password and the second step; a passkey's challenge
SEEN_EVERY = 600  # a session's last use is written at most this often
TOKEN_PREFIX = "wfy_"
TOKEN_EXPIRIES = {"30d": 30 * 86400, "90d": 90 * 86400, "1y": 365 * 86400, "never": None}
RECOVERY_COUNT = 10
RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i
SETUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
THROTTLE_FREE = 4  # failures allowed before waiting
THROTTLE_MAX = 900.0


class AuthError(Exception):
    """A refusal shown to the user: `status` is the HTTP status, `retry` the seconds to wait (429)."""

    def __init__(self, message: str, status: int = 400, retry: float | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry = retry


@dataclass
class AuthConfig:
    """`enabled`: sign-in asked at all. `trust_loopback`: requests from this computer need none (the desktop app,
    which has no proxy in front of it)."""

    enabled: bool = True
    trust_loopback: bool = False


@dataclass
class Ticket:
    user: str | None
    remember: bool
    expires: float
    challenge: bytes | None = None
    rp_id: str | None = None
    origin: str | None = None
    methods: list[str] = field(default_factory=list)


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def check_name(name: str) -> str:
    name = name.strip().lower()
    if not NAME_RE.match(name):
        raise AuthError("a name is 1 to 32 characters: lowercase letters, digits, '.', '_' or '-', starting with a letter or digit")
    return name


def check_password_rules(password: str) -> None:
    try:
        passwords.check_new(password)
    except ValueError as exc:
        raise AuthError(str(exc)) from exc


def _role(role: str) -> str:
    try:
        return check_role(role)
    except ValueError as exc:
        raise AuthError(str(exc)) from exc


def browser_of(agent: str) -> str:
    """A short description of a User-Agent: "Firefox on Linux"."""
    a = agent or ""
    browser = next(
        (n for key, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if key in a),
        None,
    )
    system = next(
        (n for key, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS X", "macOS"), ("Linux", "Linux")) if key in a),
        None,
    )
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or (a[:60] if a else "unknown")


def rp_of(origin: str) -> str:
    """The relying party id of a page: its host name."""
    host = urlsplit(origin).hostname
    if not host:
        raise AuthError("this page's address is not one passkeys can use")
    return host


class Throttle:
    """Failed attempts per key ("user:x99", "addr:192.168.1.20"): past a few, each next one waits longer."""

    def __init__(self) -> None:
        self.failures: dict[str, tuple[int, float]] = {}  # key -> (count, blocked until)

    def check(self, keys: list[str], now: float) -> None:
        wait = max((self.failures.get(k, (0, 0.0))[1] - now for k in keys), default=0.0)
        if wait > 0:
            raise AuthError(f"too many attempts: try again in {int(wait) + 1} s", 429, retry=wait)

    def fail(self, keys: list[str], now: float) -> None:
        for k in keys:
            count = self.failures.get(k, (0, 0.0))[0] + 1
            delay = 0.0 if count <= THROTTLE_FREE else min(2.0 ** (count - THROTTLE_FREE - 1), THROTTLE_MAX)
            self.failures[k] = (count, now + delay)

    def reset(self, keys: list[str]) -> None:
        for k in keys:
            self.failures.pop(k, None)


class Auth:
    def __init__(self, path: Path, config: AuthConfig | None = None, clock: Any = time.time) -> None:
        self.config = config or AuthConfig()
        self.store = AuthStore(path)
        self.clock = clock
        self.throttle = Throttle()
        self.tickets: dict[str, Ticket] = {}
        self.pending_totp: dict[str, str] = {}  # user -> secret being set up
        self.pending_passkey: dict[str, Ticket] = {}  # user -> registration challenge
        self.setup_code: str | None = None
        self._seen_written: dict[str, float] = {}
        if self.config.enabled and not self.store.users:
            self.new_setup_code()

    # ------------------------------------------------------------------ state

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    def needs_setup(self) -> bool:
        if not self.enabled or self.store.users:
            return False
        if self.setup_code is None:  # the accounts went away (auth.yaml deleted): a new code, said again
            log.warning("No account any more: create one at /#/setup?code=%s", self.new_setup_code())
        return True

    def new_setup_code(self) -> str:
        raw = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(12))
        self.setup_code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
        return self.setup_code

    def _now(self) -> float:
        return float(self.clock())

    def _prune(self, now: float) -> None:
        for key in [k for k, t in self.tickets.items() if t.expires < now]:
            del self.tickets[key]
        for key in [k for k, t in self.pending_passkey.items() if t.expires < now]:
            del self.pending_passkey[key]

    def user(self, name: str) -> dict[str, Any]:
        u = self.store.users.get(name)
        if u is None:
            raise AuthError(f"no account {name!r}", 404)
        return u

    @staticmethod
    def two_factor(u: dict[str, Any]) -> list[str]:
        """The second steps an account has: totp, recovery, passkey."""
        methods = []
        if (u.get("totp") or {}).get("secret"):
            methods.append("totp")
            if u.get("recovery"):
                methods.append("recovery")
        if u.get("passkeys"):
            methods.append("passkey")
        return methods

    # ------------------------------------------------------------------ who is asking

    def from_session(self, token: str | None) -> tuple[str, dict[str, Any]] | None:
        """The account and session of a cookie, or None (unknown, expired: an expired one is dropped)."""
        if not token:
            return None
        key = sha(token)
        s = self.store.sessions.get(key)
        if s is None or s.get("user") not in self.store.users:
            return None
        now = self._now()
        idle = REMEMBER_IDLE if s.get("remember") else BROWSER_IDLE
        if now - float(s.get("last_seen", 0)) > idle:
            del self.store.sessions[key]
            self.store.save()
            return None
        s["last_seen"] = now
        if now - self._seen_written.get(key, 0.0) > SEEN_EVERY:
            self._seen_written[key] = now
            self.store.save()
        return s["user"], s

    def from_token(self, bearer: str | None) -> str | None:
        """The account of an access token (`wfy_…`), or None."""
        if not bearer or not bearer.startswith(TOKEN_PREFIX):
            return None
        key = sha(bearer)
        t = self.store.tokens.get(key)
        if t is None or t.get("user") not in self.store.users or self.role_of(str(t["user"])) != "admin":
            return None
        now = self._now()
        if t.get("expires") is not None and now > float(t["expires"]):
            return None
        if now - float(t.get("last_used") or 0) > SEEN_EVERY:
            t["last_used"] = now
            self.store.save()
        return str(t["user"])

    # ------------------------------------------------------------------ sessions

    def _open_session(self, name: str, remember: bool, agent: str, address: str) -> str:
        token = secrets.token_urlsafe(32)
        now = self._now()
        self.store.sessions[sha(token)] = {
            "id": secrets.token_hex(6),
            "user": name,
            "created": now,
            "last_seen": now,
            "remember": bool(remember),
            "agent": browser_of(agent),
            "address": address,
        }
        self.store.save()
        log.info("signed in: %s from %s", name, address)
        return token

    def close_session(self, token: str | None) -> None:
        if token and self.store.sessions.pop(sha(token), None) is not None:
            self.store.save()

    def sessions_of(self, name: str, current: str | None) -> list[dict[str, Any]]:
        here = sha(current) if current else None
        out = [
            {
                "id": s["id"],
                "created": s.get("created"),
                "last_seen": s.get("last_seen"),
                "agent": s.get("agent"),
                "address": s.get("address"),
                "remember": s.get("remember", False),
                "current": key == here,
            }
            for key, s in self.store.sessions.items()
            if s.get("user") == name
        ]
        return sorted(out, key=lambda s: -float(s["last_seen"] or 0))

    def end_session(self, name: str, session_id: str) -> None:
        for key, s in list(self.store.sessions.items()):
            if s.get("user") == name and s.get("id") == session_id:
                del self.store.sessions[key]
                self.store.save()
                return
        raise AuthError("no such session", 404)

    def end_other_sessions(self, name: str, keep: str | None) -> int:
        here = sha(keep) if keep else None
        gone = [k for k, s in self.store.sessions.items() if s.get("user") == name and k != here]
        for k in gone:
            del self.store.sessions[k]
        if gone:
            self.store.save()
        return len(gone)

    # ------------------------------------------------------------------ first account, accounts

    async def setup(self, code: str, name: str, password: str, agent: str, address: str) -> str:
        """Create the first account (with the setup code printed at start); returns its session."""
        now = self._now()
        keys = [f"addr:{address}"]
        self.throttle.check(keys, now)
        if not self.needs_setup():
            raise AuthError("an account exists already: sign in", 409)
        given = re.sub(r"[^A-Z0-9]", "", code.upper())
        wanted = re.sub(r"[^A-Z0-9]", "", self.setup_code or "")
        if not wanted or not hmac.compare_digest(given, wanted):
            self.throttle.fail(keys, now)
            raise AuthError("wrong setup code: it is in Wirefly's console output (or docker logs)", 403)
        name = check_name(name)
        check_password_rules(password)
        hashed = await asyncio.to_thread(passwords.hash_password, password)
        if not self.needs_setup():  # someone else, during the hash
            raise AuthError("an account exists already: sign in", 409)
        self._add(name, hashed, must_change=False)
        self.setup_code = None
        log.info("first account created: %s", name)
        return self._open_session(name, True, agent, address)

    def role_of(self, name: str) -> str:
        """The account's role ("admin" when it has none: accounts made before roles)."""
        role = self.store.users.get(name, {}).get("role") or "admin"
        return role if role in ROLES else "view"  # a role this version does not know grants the least

    def _admins(self) -> list[str]:
        return [n for n in self.store.users if self.role_of(n) == "admin"]

    def _add(self, name: str, hashed: str, must_change: bool, role: str = "admin") -> None:
        self.store.users[name] = {
            "role": role,
            "password": hashed,
            "must_change": must_change,
            "created": self._now(),
            "handle": b64u(secrets.token_bytes(16)),
            "passkeys": [],
        }
        self.store.save()

    async def add_user(self, name: str, password: str, must_change: bool = True, role: str = "admin") -> str:
        name = check_name(name)
        role = _role(role)
        if name in self.store.users:
            raise AuthError(f"an account {name!r} exists already", 409)
        check_password_rules(password)
        hashed = await asyncio.to_thread(passwords.hash_password, password)
        self._add(name, hashed, must_change, role)
        self.setup_code = None
        log.info("account added: %s (%s)", name, role)
        return name

    def remove_user(self, name: str) -> None:
        self.user(name)
        if len(self.store.users) == 1:
            raise AuthError("the last account cannot be removed", 409)
        if self._admins() == [name]:
            raise AuthError("the last admin account cannot be removed: make another account admin first", 409)
        self.store.forget_user(name)
        self.store.save()
        log.info("account removed: %s", name)

    def set_role(self, name: str, role: str) -> None:
        u = self.user(name)
        role = _role(role)
        if role != "admin" and self._admins() == [name]:
            raise AuthError("the last admin account stays admin: make another account admin first", 409)
        u["role"] = role
        if role != "admin":  # access tokens are for admins
            for token_id in [k for k, t in self.store.tokens.items() if t.get("user") == name]:
                del self.store.tokens[token_id]
        self.store.save()
        log.info("account %s is now %s", name, role)

    def reset_two_factor(self, name: str) -> None:
        u = self.user(name)
        u.pop("totp", None)
        u.pop("recovery", None)
        u["passkeys"] = []
        self.store.save()
        log.info("two-factor authentication reset: %s", name)

    def users_list(self) -> list[dict[str, Any]]:
        out = []
        for name, u in sorted(self.store.users.items()):
            seen = [float(s.get("last_seen") or 0) for s in self.store.sessions.values() if s.get("user") == name]
            out.append(
                {
                    "name": name,
                    "role": self.role_of(name),
                    "created": u.get("created"),
                    "two_factor": self.two_factor(u),
                    "must_change": bool(u.get("must_change")),
                    "last_seen": max(seen) if seen else None,
                }
            )
        return out

    async def set_password(self, name: str, password: str, keep: str | None = None) -> None:
        """A new password: the account's other sessions end (all of them when `keep` is None)."""
        u = self.user(name)
        check_password_rules(password)
        u["password"] = await asyncio.to_thread(passwords.hash_password, password)
        u["must_change"] = False
        self.end_other_sessions(name, keep)
        self.store.save()
        log.info("password changed: %s", name)

    async def check_password(self, name: str, password: str, address: str) -> None:
        """For actions that ask the password again (turning 2FA off…)."""
        now = self._now()
        keys = [f"user:{name}", f"addr:{address}"]
        self.throttle.check(keys, now)
        ok = len(password) <= passwords.MAX_LENGTH and await asyncio.to_thread(passwords.verify_password, password, self.user(name)["password"])
        if not ok:
            self.throttle.fail(keys, now)
            raise AuthError("wrong password", 403)

    # ------------------------------------------------------------------ signing in

    async def login(self, name: str, password: str, remember: bool, agent: str, address: str) -> dict[str, Any]:
        """{"token": …} when signed in, or {"ticket": …, "methods": […]} when a second step is needed."""
        now = self._now()
        self._prune(now)
        name = name.strip().lower()
        keys = [f"user:{name}", f"addr:{address}"]
        self.throttle.check(keys, now)
        u = self.store.users.get(name)
        stored = u["password"] if u else passwords.DUMMY
        ok = len(password) <= passwords.MAX_LENGTH and await asyncio.to_thread(passwords.verify_password, password, stored)
        if not ok or u is None:
            self.throttle.fail(keys, now)
            log.warning("sign-in failed: %r from %s", name, address)
            raise AuthError("wrong name or password", 401)
        self.throttle.reset(keys)
        methods = self.two_factor(u)
        if not methods:
            return {"token": self._open_session(name, remember, agent, address)}
        ticket = secrets.token_urlsafe(24)
        self.tickets[ticket] = Ticket(user=name, remember=remember, expires=now + TICKET_LIFE, methods=methods)
        return {"ticket": ticket, "methods": methods}

    def _ticket(self, ticket: str) -> Ticket:
        t = self.tickets.get(ticket)
        if t is None or t.expires < self._now():
            raise AuthError("this sign-in expired: start again", 401)
        return t

    def login_code(self, ticket: str, code: str, agent: str, address: str) -> str:
        """The second step with a code from the app, or a recovery code."""
        now = self._now()
        t = self._ticket(ticket)
        assert t.user is not None
        keys = [f"user:{t.user}", f"addr:{address}"]
        self.throttle.check(keys, now)
        u = self.user(t.user)
        if not self._use_code(u, code, now):
            self.throttle.fail(keys, now)
            log.warning("second step failed: %s from %s", t.user, address)
            raise AuthError("wrong or used code", 401)
        self.throttle.reset(keys)
        del self.tickets[ticket]
        return self._open_session(t.user, t.remember, agent, address)

    def _use_code(self, u: dict[str, Any], code: str, now: float) -> bool:
        conf = u.get("totp") or {}
        if conf.get("secret"):
            step = totp.verify(conf["secret"], code, conf.get("last_step"), now)
            if step is not None:
                conf["last_step"] = step
                self.store.save()
                return True
        normal = re.sub(r"[^a-z0-9]", "", code.lower())
        if len(normal) == 8:
            hashed = sha(normal)
            left = u.get("recovery") or []
            if hashed in left:
                left.remove(hashed)
                self.store.save()
                log.info("recovery code used (%d left)", len(left))
                return True
        return False

    # ------------------------------------------------------------------ TOTP

    def totp_start(self, name: str) -> dict[str, str]:
        u = self.user(name)
        if (u.get("totp") or {}).get("secret"):
            raise AuthError("two-factor authentication is on already: turn it off first", 409)
        secret = totp.new_secret()
        self.pending_totp[name] = secret
        return {"secret": secret, "uri": totp.uri(secret, name)}

    def totp_confirm(self, name: str, code: str) -> list[str]:
        u = self.user(name)
        secret = self.pending_totp.get(name)
        if not secret:
            raise AuthError("start the setup again", 409)
        step = totp.verify(secret, code, None, self._now())
        if step is None:
            raise AuthError("wrong code: check the time of the phone, and type the code shown now", 400)
        u["totp"] = {"secret": secret, "last_step": step}
        del self.pending_totp[name]
        codes = self._new_recovery(u)
        log.info("two-factor authentication on: %s", name)
        return codes

    def totp_off(self, name: str) -> None:
        u = self.user(name)
        u.pop("totp", None)
        u.pop("recovery", None)
        self.store.save()
        log.info("two-factor authentication off: %s", name)

    def _new_recovery(self, u: dict[str, Any]) -> list[str]:
        codes = ["".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(8)) for _ in range(RECOVERY_COUNT)]
        u["recovery"] = [sha(c) for c in codes]
        self.store.save()
        return [f"{c[:4]}-{c[4:]}" for c in codes]

    def new_recovery_codes(self, name: str) -> list[str]:
        u = self.user(name)
        if not (u.get("totp") or {}).get("secret"):
            raise AuthError("recovery codes come with two-factor authentication: set it up first", 409)
        return self._new_recovery(u)

    # ------------------------------------------------------------------ access tokens

    def new_token(self, name: str, label: str, expires: str) -> dict[str, Any]:
        self.user(name)
        if self.role_of(name) != "admin":
            raise AuthError("access tokens are for admin accounts", 403)
        label = label.strip()
        if not label or len(label) > 60:
            raise AuthError("give the token a name (60 characters at most)")
        if expires not in TOKEN_EXPIRIES:
            raise AuthError(f"expires: one of {', '.join(TOKEN_EXPIRIES)}")
        life = TOKEN_EXPIRIES[expires]
        now = self._now()
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        entry = {"id": secrets.token_hex(6), "user": name, "name": label, "created": now, "expires": now + life if life else None, "last_used": None}
        self.store.tokens[sha(token)] = entry
        self.store.save()
        log.info("access token created: %s (%s)", label, name)
        return {**{k: v for k, v in entry.items() if k != "user"}, "token": token}

    def tokens_of(self, name: str) -> list[dict[str, Any]]:
        return sorted(
            ({k: v for k, v in t.items() if k != "user"} for t in self.store.tokens.values() if t.get("user") == name),
            key=lambda t: -float(t["created"] or 0),
        )

    def revoke_token(self, name: str, token_id: str) -> None:
        for key, t in list(self.store.tokens.items()):
            if t.get("user") == name and t.get("id") == token_id:
                del self.store.tokens[key]
                self.store.save()
                return
        raise AuthError("no such token", 404)

    # ------------------------------------------------------------------ passkeys

    def passkey_register_options(self, name: str, origin: str) -> dict[str, Any]:
        from webauthn import generate_registration_options, options_to_json
        from webauthn.helpers.structs import (
            AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )

        u = self.user(name)
        rp_id = rp_of(origin)
        options = generate_registration_options(
            rp_id=rp_id,
            rp_name="Wirefly",
            user_name=name,
            user_id=unb64u(u["handle"]),
            user_display_name=name,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED
            ),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=unb64u(p["id"])) for p in u.get("passkeys") or [] if p.get("rp_id") == rp_id],
        )
        now = self._now()
        self._prune(now)
        self.pending_passkey[name] = Ticket(user=name, remember=False, expires=now + TICKET_LIFE, challenge=options.challenge, rp_id=rp_id, origin=origin)
        return json.loads(options_to_json(options))

    def passkey_register(self, name: str, label: str, credential: dict[str, Any]) -> dict[str, Any]:
        from webauthn import verify_registration_response
        from webauthn.helpers.exceptions import InvalidRegistrationResponse

        u = self.user(name)
        pending = self.pending_passkey.pop(name, None)
        if pending is None or pending.expires < self._now() or pending.challenge is None:
            raise AuthError("this passkey request expired: add it again", 409)
        label = label.strip()[:60] or "Passkey"
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=pending.challenge,
                expected_rp_id=pending.rp_id or "",
                expected_origin=pending.origin or "",
                require_user_verification=True,
            )
        except (InvalidRegistrationResponse, ValueError, KeyError, TypeError) as exc:
            raise AuthError(f"the passkey was refused: {exc}") from exc
        entry = {
            "id": b64u(verified.credential_id),
            "public_key": b64u(verified.credential_public_key),
            "sign_count": verified.sign_count,
            "name": label,
            "rp_id": pending.rp_id,
            "created": self._now(),
            "last_used": None,
        }
        if any(self._find_passkey(entry["id"])):
            raise AuthError("this passkey is registered already", 409)
        u.setdefault("passkeys", []).append(entry)
        self.store.save()
        log.info("passkey added: %s (%s)", label, name)
        return self._public_passkey(entry)

    @staticmethod
    def _public_passkey(p: dict[str, Any]) -> dict[str, Any]:
        return {k: p.get(k) for k in ("id", "name", "rp_id", "created", "last_used")}

    def passkeys_of(self, name: str) -> list[dict[str, Any]]:
        return [self._public_passkey(p) for p in self.user(name).get("passkeys") or []]

    def remove_passkey(self, name: str, passkey_id: str) -> None:
        u = self.user(name)
        keys = u.get("passkeys") or []
        left = [p for p in keys if p.get("id") != passkey_id]
        if len(left) == len(keys):
            raise AuthError("no such passkey", 404)
        u["passkeys"] = left
        self.store.save()

    def _find_passkey(self, credential_id: str) -> tuple[str | None, dict[str, Any] | None]:
        for name, u in self.store.users.items():
            for p in u.get("passkeys") or []:
                if p.get("id") == credential_id:
                    return name, p
        return None, None

    def passkey_login_options(self, origin: str, ticket: str | None, remember: bool) -> dict[str, Any]:
        """The challenge of a passkey sign-in: alone (any account's passkey), or the second step of `ticket`."""
        from webauthn import generate_authentication_options, options_to_json
        from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

        rp_id = rp_of(origin)
        now = self._now()
        self._prune(now)
        allow = []
        user = None
        if ticket:
            t = self._ticket(ticket)
            user = t.user
            remember = t.remember
            allow = [PublicKeyCredentialDescriptor(id=unb64u(p["id"])) for p in self.user(user or "").get("passkeys") or [] if p.get("rp_id") == rp_id]
            if not allow:
                raise AuthError(f"no passkey of this account works at {rp_id}", 409)
        options = generate_authentication_options(rp_id=rp_id, allow_credentials=allow, user_verification=UserVerificationRequirement.REQUIRED)
        key = secrets.token_urlsafe(24)
        self.tickets[key] = Ticket(user=user, remember=remember, expires=now + TICKET_LIFE, challenge=options.challenge, rp_id=rp_id, origin=origin)
        if ticket:
            del self.tickets[ticket]  # the passkey's ticket replaces the password's
        return {"ticket": key, "options": json.loads(options_to_json(options))}

    def passkey_login(self, ticket: str, credential: dict[str, Any], agent: str, address: str) -> str:
        from webauthn import verify_authentication_response
        from webauthn.helpers.exceptions import InvalidAuthenticationResponse

        now = self._now()
        keys = [f"addr:{address}"]
        self.throttle.check(keys, now)
        t = self.tickets.pop(ticket, None)
        if t is None or t.expires < now or t.challenge is None:
            raise AuthError("this sign-in expired: start again", 401)
        name, p = self._find_passkey(str(credential.get("id") or credential.get("rawId") or ""))
        if p is None or name is None or (t.user is not None and name != t.user) or p.get("rp_id") != t.rp_id:
            self.throttle.fail(keys, now)
            raise AuthError("this passkey is not one of an account here", 401)
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=t.challenge,
                expected_rp_id=t.rp_id or "",
                expected_origin=t.origin or "",
                credential_public_key=unb64u(p["public_key"]),
                credential_current_sign_count=int(p.get("sign_count") or 0),
                require_user_verification=True,
            )
        except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError) as exc:
            self.throttle.fail(keys, now)
            log.warning("passkey sign-in refused: %s from %s: %s", name, address, exc)
            raise AuthError("the passkey was refused", 401) from exc
        p["sign_count"] = verified.new_sign_count
        p["last_used"] = now
        self.store.save()
        self.throttle.reset([*keys, f"user:{name}"])
        return self._open_session(name, t.remember, agent, address)

    # ------------------------------------------------------------------ the account page

    def account(self, name: str, current: str | None) -> dict[str, Any]:
        u = self.user(name)
        return {
            "name": name,
            "role": self.role_of(name),
            "must_change": bool(u.get("must_change")),
            "totp": bool((u.get("totp") or {}).get("secret")),
            "recovery_left": len(u.get("recovery") or []),
            "passkeys": self.passkeys_of(name),
            "sessions": self.sessions_of(name, current),
            "tokens": self.tokens_of(name),
        }
