"""FastAPI dependencies: application state, authentication, CSRF/origin enforcement, roles, client IP."""
from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from starlette.websockets import WebSocket

from jarvis.app_state import AppState
from jarvis.security.auth import AuthContext, RateLimiter, role_at_least

SESSION_COOKIE = "jarvis_session"
CSRF_COOKIE = "jarvis_csrf"
CSRF_HEADER = "x-csrf-token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

_mutation_limiter = RateLimiter(rate=3.0, burst=40)


def get_app(request: Request) -> AppState:
    return request.app.state.jarvis


def client_ip(request: Request | WebSocket) -> str:
    app: AppState = request.app.state.jarvis
    peer = request.client.host if request.client else "unknown"
    if peer in app.config.trusted_proxy_set:
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            return fwd.split(",")[0].strip()
    return peer


def origin_ok(request: Request | WebSocket) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True          # same-origin navigations/non-browser clients; CSRF token still required for cookies
    app: AppState = request.app.state.jarvis
    origin = origin.rstrip("/")
    host = request.headers.get("host", "")
    scheme = request.headers.get("x-forwarded-proto") if (request.client and request.client.host in
                                                           app.config.trusted_proxy_set) else None
    scheme = scheme or request.url.scheme.replace("ws", "http")
    own = {f"{scheme}://{host}", f"https://{host}", f"http://{host}"} if not app.config.is_production else {f"https://{host}"}
    if origin in own or origin in app.config.origin_allowlist:
        return True
    return urlsplit(origin).netloc == host and app.config.env != "production"


async def current_user(request: Request) -> AuthContext:
    app = get_app(request)
    token = request.cookies.get(SESSION_COOKIE)
    ctx = await app.auth.resolve(token)
    if ctx is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    if request.method not in SAFE_METHODS:
        if not origin_ok(request):
            raise HTTPException(status_code=403, detail="cross-origin request refused")
        sent = request.headers.get(CSRF_HEADER, "")
        if not sent or not hmac.compare_digest(sent, ctx.csrf_token):
            raise HTTPException(status_code=403, detail="missing or invalid CSRF token")
        if not _mutation_limiter.allow(f"u{ctx.user_id}"):
            raise HTTPException(status_code=429, detail="too many requests")
    request.state.user = ctx
    return ctx


def require(role: str):
    async def dep(user: AuthContext = Depends(current_user)) -> AuthContext:
        if not role_at_least(user.role, role):
            raise HTTPException(status_code=403, detail=f"requires role '{role}' (you are '{user.role}')")
        return user
    return dep


viewer = require("viewer")
trader = require("trader")
admin = require("admin")
