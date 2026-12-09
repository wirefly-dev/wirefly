"""Passwords, hashed with scrypt (standard library). The parameters are stored with each hash."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

N, R, P = 2**15, 8, 1
MAXMEM = 64 * 1024 * 1024  # n = 2**15, r = 8 needs 32 MiB, OpenSSL's default limit

MIN_LENGTH = 10
MAX_LENGTH = 1024


def check_new(password: str) -> None:
    """Refuse a password too short or too long (ValueError); nothing else is imposed."""
    if len(password) < MIN_LENGTH:
        raise ValueError(f"the password needs {MIN_LENGTH} characters or more")
    if len(password) > MAX_LENGTH:
        raise ValueError(f"the password has more than {MAX_LENGTH} characters")


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=N, r=R, p=P, maxmem=MAXMEM, dklen=32)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(digest)}"


# compared against when the account does not exist: the answer takes as long either way
DUMMY = "scrypt$32768$8$1$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), maxmem=MAXMEM, dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)
