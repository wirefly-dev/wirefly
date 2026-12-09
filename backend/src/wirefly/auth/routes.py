"""HTTP routes of sign-in: /api/auth/… (public), /api/account/… (the signed-in account), /api/users/…."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .middleware import identify
from .service import REMEMBER_IDLE, SESSION_COOKIE, Auth, AuthError


class SetupIn(BaseModel):
    code: str = Field(max_length=40)
    name: str = Field(max_length=64)
    password: str = Field(max_length=2048)


class LoginIn(BaseModel):
    name: str = Field(max_length=64)
    password: str = Field(max_length=2048)
    remember: bool = True


class CodeIn(BaseModel):
    ticket: str = Field(max_length=100)
    code: str = Field(max_length=20)


class PasskeyOptionsIn(BaseModel):
    ticket: str | None = Field(default=None, max_length=100)
    remember: bool = True


class PasskeyLoginIn(BaseModel):
    ticket: str = Field(max_length=100)
    credential: dict[str, Any]


class PasswordIn(BaseModel):
    current: str = Field(max_length=2048)
    new: str = Field(max_length=2048)


class ConfirmIn(BaseModel):
    password: str = Field(max_length=2048)


class TotpCodeIn(BaseModel):
    code: str = Field(max_length=20)


class PasskeyIn(BaseModel):
    name: str = Field(default="", max_length=60)
    credential: dict[str, Any]


class TokenIn(BaseModel):
    name: str = Field(max_length=60)
    expires: str = Field(default="90d", max_length=10)


class UserIn(BaseModel):
    name: str = Field(max_length=64)
    password: str = Field(max_length=2048)
    role: str = Field(default="admin", max_length=20)


class RoleIn(BaseModel):
    role: str = Field(max_length=20)


def _client(request: Request) -> tuple[str, str]:
    return request.headers.get("user-agent", ""), request.client.host if request.client else "unknown"


def _https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("origin", "").startswith("https://")


def _origin(request: Request) -> str:
    origin = request.headers.get("origin")
    if not origin:
        raise AuthError("passkeys need the page's address (the Origin header): use Wirefly from a browser")
    return origin


def register(app: FastAPI, auth: Auth) -> None:
    async def auth_error(_request: Request, exc: AuthError) -> JSONResponse:
        headers = {"Retry-After": str(int(exc.retry) + 1)} if exc.retry else None
        return JSONResponse({"detail": str(exc)}, status_code=exc.status, headers=headers)

    app.add_exception_handler(AuthError, auth_error)  # type: ignore[arg-type]

    def who(request: Request) -> dict[str, Any]:
        return request.scope.get("wirefly.who") or identify(auth, request.scope)

    def me(request: Request) -> str:
        w = who(request)
        if w["user"] is None:
            if w["local"]:
                raise HTTPException(409, "no account is used here: this computer needs no sign-in")
            raise HTTPException(401, "sign in first")
        return str(w["user"])

    def signed_in(request: Request, response: Response, token: str, remember: bool) -> dict[str, Any]:
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=REMEMBER_IDLE if remember else None,
            httponly=True,
            samesite="lax",
            secure=_https(request),
            path="/",
        )
        found = auth.from_session(token)
        return {"done": True, "user": found[0] if found else None}

    # ---------------------------------------------------------------- public

    @app.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/auth/status")
    async def status(request: Request) -> dict[str, Any]:
        w = who(request)
        user = w["user"]
        u = auth.store.users.get(user) if user else None
        return {
            "enabled": auth.enabled,
            "setup": auth.needs_setup(),
            "signed_in": bool(user) or bool(w["local"]) or not auth.enabled,
            "user": user,
            "local": bool(w["local"]) and auth.enabled,
            "must_change": bool(u and u.get("must_change")),
            "role": w.get("role") or ("admin" if w["local"] or not auth.enabled else None),
        }

    @app.post("/api/auth/setup")
    async def setup(data: SetupIn, request: Request, response: Response) -> dict[str, Any]:
        agent, address = _client(request)
        token = await auth.setup(data.code, data.name, data.password, agent, address)
        return signed_in(request, response, token, True)

    @app.post("/api/auth/login")
    async def login(data: LoginIn, request: Request, response: Response) -> dict[str, Any]:
        agent, address = _client(request)
        out = await auth.login(data.name, data.password, data.remember, agent, address)
        if "token" in out:
            return signed_in(request, response, out["token"], data.remember)
        return {"done": False, "ticket": out["ticket"], "methods": out["methods"]}

    @app.post("/api/auth/login/code")
    async def login_code(data: CodeIn, request: Request, response: Response) -> dict[str, Any]:
        agent, address = _client(request)
        ticket = auth.tickets.get(data.ticket)
        token = auth.login_code(data.ticket, data.code, agent, address)
        return signed_in(request, response, token, ticket.remember if ticket else True)

    @app.post("/api/auth/passkey/options")
    async def passkey_options(data: PasskeyOptionsIn, request: Request) -> dict[str, Any]:
        return auth.passkey_login_options(_origin(request), data.ticket, data.remember)

    @app.post("/api/auth/passkey/login")
    async def passkey_login(data: PasskeyLoginIn, request: Request, response: Response) -> dict[str, Any]:
        agent, address = _client(request)
        ticket = auth.tickets.get(data.ticket)
        token = auth.passkey_login(data.ticket, data.credential, agent, address)
        return signed_in(request, response, token, ticket.remember if ticket else True)

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response) -> dict[str, bool]:
        auth.close_session(who(request).get("session"))
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    # ---------------------------------------------------------------- the signed-in account

    @app.get("/api/account")
    async def account(request: Request) -> dict[str, Any]:
        return auth.account(me(request), who(request).get("session"))

    @app.put("/api/account/password")
    async def change_password(data: PasswordIn, request: Request) -> dict[str, bool]:
        name = me(request)
        _agent, address = _client(request)
        await auth.check_password(name, data.current, address)
        await auth.set_password(name, data.new, keep=who(request).get("session"))
        return {"ok": True}

    @app.post("/api/account/totp/start")
    async def totp_start(request: Request) -> dict[str, str]:
        return auth.totp_start(me(request))

    @app.post("/api/account/totp/confirm")
    async def totp_confirm(data: TotpCodeIn, request: Request) -> dict[str, Any]:
        return {"recovery_codes": auth.totp_confirm(me(request), data.code)}

    @app.post("/api/account/totp/off")
    async def totp_off(data: ConfirmIn, request: Request) -> dict[str, bool]:
        name = me(request)
        await auth.check_password(name, data.password, _client(request)[1])
        auth.totp_off(name)
        return {"ok": True}

    @app.post("/api/account/recovery-codes")
    async def recovery_codes(data: ConfirmIn, request: Request) -> dict[str, Any]:
        name = me(request)
        await auth.check_password(name, data.password, _client(request)[1])
        return {"recovery_codes": auth.new_recovery_codes(name)}

    @app.post("/api/account/passkeys/options")
    async def passkey_register_options(request: Request) -> dict[str, Any]:
        return auth.passkey_register_options(me(request), _origin(request))

    @app.post("/api/account/passkeys")
    async def passkey_add(data: PasskeyIn, request: Request) -> dict[str, Any]:
        return auth.passkey_register(me(request), data.name, data.credential)

    @app.delete("/api/account/passkeys/{passkey_id}")
    async def passkey_remove(passkey_id: str, request: Request) -> dict[str, bool]:
        auth.remove_passkey(me(request), passkey_id)
        return {"ok": True}

    @app.delete("/api/account/sessions/{session_id}")
    async def session_end(session_id: str, request: Request) -> dict[str, bool]:
        auth.end_session(me(request), session_id)
        return {"ok": True}

    @app.post("/api/account/sessions/others/end")
    async def sessions_others(request: Request) -> dict[str, int]:
        return {"ended": auth.end_other_sessions(me(request), who(request).get("session"))}

    @app.post("/api/account/tokens")
    async def token_add(data: TokenIn, request: Request) -> dict[str, Any]:
        return auth.new_token(me(request), data.name, data.expires)

    @app.delete("/api/account/tokens/{token_id}")
    async def token_remove(token_id: str, request: Request) -> dict[str, bool]:
        auth.revoke_token(me(request), token_id)
        return {"ok": True}

    # ---------------------------------------------------------------- accounts (admins manage them: see roles.py)

    @app.get("/api/users")
    async def users() -> list[dict[str, Any]]:
        return auth.users_list()

    @app.post("/api/users")
    async def user_add(data: UserIn) -> dict[str, Any]:
        return {"name": await auth.add_user(data.name, data.password, role=data.role)}

    @app.put("/api/users/{name}/role")
    async def user_role(name: str, data: RoleIn) -> dict[str, bool]:
        auth.set_role(name, data.role)
        return {"ok": True}

    @app.delete("/api/users/{name}")
    async def user_remove(name: str) -> dict[str, bool]:
        auth.remove_user(name)
        return {"ok": True}

    @app.post("/api/users/{name}/reset-2fa")
    async def user_reset(name: str) -> dict[str, bool]:
        auth.reset_two_factor(name)
        return {"ok": True}
