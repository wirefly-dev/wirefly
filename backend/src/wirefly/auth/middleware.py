"""The gate: /api/… (but /api/auth/… and /api/health), the live connection and /mcp need an account.

Pure ASGI, outermost: it runs before the HTTP-in endpoints (public: the flow decides) and the WebSocket
routes. A request gets in with the session cookie, an access token (`Authorization: Bearer wfy_…`), the MCP
token for /mcp, or, for the desktop app, from this computer. The account and its role are put in the scope
(`wirefly.who`); a dashboard account is held to what its role allows (see roles.py).
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from starlette.requests import cookie_parser

from .roles import allowed
from .service import SESSION_COOKIE, Auth

PUBLIC_API = ("/api/auth/", "/api/health")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def host_only(netloc: str) -> str:
    """`[::1]:1890` → `::1`, `localhost:1890` → `localhost`."""
    host = netloc.rsplit("@", 1)[-1]
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if ":" in host else host
# with a first password still to change, only these answer
FIRST_PASSWORD = {"/api/account", "/api/account/password"}


def guarded(path: str) -> bool:
    if path.startswith("/api/"):
        return not path.startswith(PUBLIC_API)
    return path == "/mcp" or path.startswith("/mcp/")


def identify(auth: Auth, scope: dict[str, Any]) -> dict[str, Any]:
    """Who sends the request: {"user", "session" (the cookie), "local", "via"} (user None: nobody)."""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
    client = (scope.get("client") or ("", 0))[0]
    # the Host too: a site whose name now points at 127.0.0.1 (DNS rebinding) sends its own name as Host
    if auth.config.trust_loopback and client in LOOPBACK and host_only(headers.get("host", "").lower()) in LOOPBACK:
        return {"user": None, "session": None, "local": True, "via": "local", "role": "admin"}
    bearer = headers.get("authorization", "")
    if bearer.lower().startswith("bearer "):
        user = auth.from_token(bearer[7:].strip())
        if user:
            return {"user": user, "session": None, "local": False, "via": "token", "role": auth.role_of(user)}
    cookie = cookie_parser(headers.get("cookie", "")).get(SESSION_COOKIE)
    found = auth.from_session(cookie)
    if found:
        return {"user": found[0], "session": cookie, "local": False, "via": "session", "role": auth.role_of(found[0])}
    return {"user": None, "session": None, "local": False, "via": None, "role": None}


class AuthGate:
    def __init__(self, app: Any, auth: Auth, mcp_token: str | None = None) -> None:
        self.app = app
        self.auth = auth
        self.mcp_token = mcp_token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not self.auth.enabled:
            who = {"user": None, "session": None, "local": True, "via": "off", "role": "admin"}
        elif guarded(path) or path.startswith("/api/auth/"):
            who = identify(self.auth, scope)
        else:  # the UI's files, the flows' own endpoints: nobody is asked
            who = {"user": None, "session": None, "local": False, "via": None, "role": None}
        scope["wirefly.who"] = who
        if not self.auth.enabled or not guarded(path) or who["local"]:
            await self.app(scope, receive, send)
            return
        if who["user"] is None and path.startswith("/mcp") and self.mcp_token and self._mcp_token_ok(scope):
            who["role"] = "admin"
            await self.app(scope, receive, send)
            return
        if who["user"] is None:
            await self._refuse(scope, receive, send, 401, {"detail": "sign in first", "signed_in": False, "setup": self.auth.needs_setup()})
            return
        if self.auth.store.users.get(who["user"], {}).get("must_change") and path not in FIRST_PASSWORD:
            await self._refuse(scope, receive, send, 403, {"detail": "change your first password before anything else", "must_change": True})
            return
        method = "WS" if scope["type"] == "websocket" else scope.get("method", "GET")
        if not allowed(who["role"], method, path):
            await self._refuse(scope, receive, send, 403, {"detail": "this account has access to the dashboard only", "role": who["role"]})
            return
        await self.app(scope, receive, send)

    def _mcp_token_ok(self, scope: dict[str, Any]) -> bool:
        auth = dict(scope.get("headers") or []).get(b"authorization", b"").decode("latin-1")
        return secrets.compare_digest(auth, f"Bearer {self.mcp_token}")

    @staticmethod
    async def _refuse(scope: dict[str, Any], receive: Any, send: Any, status: int, body: dict[str, Any]) -> None:
        if scope["type"] == "websocket":
            message = await receive()  # websocket.connect
            if message.get("type") == "websocket.connect":
                await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})
            return
        data = json.dumps(body).encode()
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})
