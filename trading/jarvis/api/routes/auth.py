from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from jarvis.api.deps import CSRF_COOKIE, SESSION_COOKIE, admin, client_ip, current_user, get_app, origin_ok
from jarvis.db.models import User
from jarvis.security.auth import ROLES, AuthContext, AuthError

router = APIRouter(prefix="/api", tags=["auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    totp_code: str | None = Field(None, max_length=12)


class SetupBody(BaseModel):
    setup_token: str = Field(min_length=8, max_length=200)
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)


class PasswordBody(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class CodeBody(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class Disable2FABody(BaseModel):
    password: str = Field(max_length=256)
    code: str = Field(min_length=6, max_length=12)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)
    role: str = "viewer"


class UserPatch(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    password: str | None = Field(None, min_length=12, max_length=256)


def _set_cookies(request: Request, response: Response, token: str, csrf: str) -> None:
    app = get_app(request)
    secure = app.config.secure_cookies
    max_age = app.config.session_ttl_hours * 3600
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=secure, samesite="lax", max_age=max_age, path="/")
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, secure=secure, samesite="strict", max_age=max_age, path="/")


def _me(ctx: AuthContext, app) -> dict:
    return {"id": ctx.user_id, "username": ctx.username, "role": ctx.role, "totp_enabled": ctx.totp_enabled,
            "csrf_token": ctx.csrf_token}


@router.get("/auth/setup-status")
async def setup_status(request: Request):
    app = get_app(request)
    return {"needs_setup": await app.auth.user_count() == 0}


@router.post("/auth/setup")
async def setup(body: SetupBody, request: Request, response: Response):
    app = get_app(request)
    if not origin_ok(request):
        raise HTTPException(403, "cross-origin request refused")
    if await app.auth.user_count() > 0 or not app.setup_token:
        raise HTTPException(409, "setup already completed")
    if not hmac.compare_digest(body.setup_token.strip(), app.setup_token):
        await app.audit.record("system", "anonymous", "setup.bad_token", ip=client_ip(request))
        raise HTTPException(403, "invalid setup token")
    try:
        user = await app.auth.create_user(body.username, body.password, "admin")
    except ValueError as e:
        raise HTTPException(422, str(e))
    app.setup_token = None
    try:
        (app.config.data_dir / "setup-token.txt").unlink(missing_ok=True)
    except OSError:
        pass
    token, csrf = await app.auth.create_session(user, client_ip(request), request.headers.get("user-agent"))
    _set_cookies(request, response, token, csrf)
    await app.audit.record("user", user.username, "setup.admin_created", ip=client_ip(request))
    return {"ok": True, "user": {"id": user.id, "username": user.username, "role": user.role, "totp_enabled": False,
                                 "csrf_token": csrf}}


@router.post("/auth/login")
async def login(body: LoginBody, request: Request, response: Response):
    app = get_app(request)
    if not origin_ok(request):
        raise HTTPException(403, "cross-origin request refused")
    ip = client_ip(request)
    try:
        user = await app.auth.authenticate(body.username, body.password, body.totp_code, ip)
    except AuthError as e:
        await app.audit.record("user", body.username[:64], "auth.login_failed", details={"reason": str(e)}, ip=ip)
        raise HTTPException(e.status, str(e))
    token, csrf = await app.auth.create_session(user, ip, request.headers.get("user-agent"))
    _set_cookies(request, response, token, csrf)
    await app.audit.record("user", user.username, "auth.login", ip=ip)
    return {"ok": True, "user": {"id": user.id, "username": user.username, "role": user.role,
                                 "totp_enabled": user.totp_enabled, "csrf_token": csrf}}


@router.post("/auth/logout")
async def logout(request: Request, response: Response, user: AuthContext = Depends(current_user)):
    app = get_app(request)
    await app.auth.revoke(user.session_id)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
    await app.audit.record("user", user.username, "auth.logout", ip=client_ip(request))
    return {"ok": True}


@router.get("/auth/session")
async def session_state(request: Request):
    """Like /auth/me but answers 200 with user=null when signed out (used by the UI on load)."""
    app = get_app(request)
    from jarvis.api.deps import SESSION_COOKIE
    ctx = await app.auth.resolve(request.cookies.get(SESSION_COOKIE))
    return {"user": _me(ctx, app) if ctx else None, "needs_setup": await app.auth.user_count() == 0,
            "timezone": app.config.timezone}


@router.get("/auth/me")
async def me(request: Request, user: AuthContext = Depends(current_user)):
    return {"user": _me(user, get_app(request))}


@router.post("/auth/password")
async def change_password(body: PasswordBody, request: Request, response: Response,
                          user: AuthContext = Depends(current_user)):
    app = get_app(request)
    if not await app.auth.verify_password_for(user.user_id, body.current_password):
        raise HTTPException(403, "current password is incorrect")
    try:
        await app.auth.set_password(user.user_id, body.new_password)
    except ValueError as e:
        raise HTTPException(422, str(e))
    async with app.sm() as s:
        u = await s.get(User, user.user_id)
    token, csrf = await app.auth.create_session(u, client_ip(request), request.headers.get("user-agent"))
    _set_cookies(request, response, token, csrf)
    await app.audit.record("user", user.username, "auth.password_changed", ip=client_ip(request))
    return {"ok": True, "csrf_token": csrf}


@router.post("/auth/2fa/setup")
async def totp_setup(request: Request, user: AuthContext = Depends(current_user)):
    try:
        return await get_app(request).auth.begin_totp(user.user_id)
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.post("/auth/2fa/enable")
async def totp_enable(body: CodeBody, request: Request, user: AuthContext = Depends(current_user)):
    app = get_app(request)
    try:
        await app.auth.enable_totp(user.user_id, body.code)
    except ValueError as e:
        raise HTTPException(422, str(e))
    await app.audit.record("user", user.username, "auth.2fa_enabled", ip=client_ip(request))
    return {"ok": True}


@router.post("/auth/2fa/disable")
async def totp_disable(body: Disable2FABody, request: Request, user: AuthContext = Depends(current_user)):
    app = get_app(request)
    if not await app.auth.verify_password_for(user.user_id, body.password):
        raise HTTPException(403, "password is incorrect")
    if not await app.auth.verify_totp_for(user.user_id, body.code):
        raise HTTPException(403, "two-factor code is incorrect")
    await app.auth.disable_totp(user.user_id)
    await app.audit.record("user", user.username, "auth.2fa_disabled", ip=client_ip(request))
    return {"ok": True}


@router.get("/auth/sessions")
async def sessions(request: Request, user: AuthContext = Depends(current_user)):
    rows = await get_app(request).auth.list_sessions(user.user_id)
    return {"sessions": [{"id": r.id, "created_at": r.created_at.isoformat(), "last_seen_at": r.last_seen_at.isoformat(),
                          "ip": r.ip, "user_agent": r.user_agent, "current": r.id == user.session_id} for r in rows]}


@router.delete("/auth/sessions/{session_id}")
async def revoke_session(session_id: int, request: Request, user: AuthContext = Depends(current_user)):
    app = get_app(request)
    if session_id not in {s.id for s in await app.auth.list_sessions(user.user_id)}:
        raise HTTPException(404, "no such session")
    await app.auth.revoke(session_id)
    await app.audit.record("user", user.username, "auth.session_revoked", target=str(session_id), ip=client_ip(request))
    return {"ok": True}


@router.post("/auth/sessions/revoke-others")
async def revoke_others(request: Request, user: AuthContext = Depends(current_user)):
    app = get_app(request)
    await app.auth.revoke_all(user.user_id, except_session=user.session_id)
    await app.audit.record("user", user.username, "auth.sessions_revoked_all", ip=client_ip(request))
    return {"ok": True}


# ----------------------------------------------------------------------------- users (admin)
@router.get("/users")
async def list_users(request: Request, _: AuthContext = Depends(admin)):
    async with get_app(request).sm() as s:
        rows = (await s.execute(select(User).order_by(User.id))).scalars().all()
    return {"users": [{"id": u.id, "username": u.username, "role": u.role, "disabled": u.disabled,
                       "totp_enabled": u.totp_enabled, "created_at": u.created_at.isoformat(),
                       "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None} for u in rows]}


@router.post("/users")
async def create_user(body: UserCreate, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    try:
        u = await app.auth.create_user(body.username, body.password, body.role)
    except ValueError as e:
        raise HTTPException(422, str(e))
    await app.audit.record("user", user.username, "user.create", target=u.username, details={"role": u.role},
                           ip=client_ip(request))
    return {"ok": True, "id": u.id}


@router.patch("/users/{user_id}")
async def patch_user(user_id: int, body: UserPatch, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    async with app.sm() as s:
        u = await s.get(User, user_id)
        if u is None:
            raise HTTPException(404, "no such user")
        if body.role is not None:
            if body.role not in ROLES:
                raise HTTPException(422, f"role must be one of {ROLES}")
            if u.id == user.user_id and body.role != "admin":
                raise HTTPException(409, "you cannot demote yourself")
            u.role = body.role
        if body.disabled is not None:
            if u.id == user.user_id and body.disabled:
                raise HTTPException(409, "you cannot disable yourself")
            u.disabled = body.disabled
        await s.commit()
        username = u.username
    if body.password:
        try:
            await app.auth.set_password(user_id, body.password)
        except ValueError as e:
            raise HTTPException(422, str(e))
    app.auth.invalidate_user(user_id)
    if body.disabled:
        await app.auth.revoke_all(user_id)
    await app.audit.record("user", user.username, "user.update", target=username,
                           details={"role": body.role, "disabled": body.disabled, "password_reset": bool(body.password)},
                           ip=client_ip(request))
    return {"ok": True}


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    if user_id == user.user_id:
        raise HTTPException(409, "you cannot delete yourself")
    async with app.sm() as s:
        u = await s.get(User, user_id)
        if u is None:
            raise HTTPException(404, "no such user")
        name = u.username
        await s.delete(u)
        await s.commit()
    app.auth.invalidate_user(user_id)
    await app.audit.record("user", user.username, "user.delete", target=name, ip=client_ip(request))
    return {"ok": True}
