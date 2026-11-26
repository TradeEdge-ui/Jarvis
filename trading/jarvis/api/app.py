"""FastAPI application factory: lifespan, security headers, API routers, WebSocket, PWA static files."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from jarvis import __version__
from jarvis.api import ws
from jarvis.api.routes import auth, system, trading
from jarvis.app_state import AppState
from jarvis.config import Config

log = logging.getLogger("jarvis.api")


class SecurityHeaders(BaseHTTPMiddleware):
    def __init__(self, app, config: Config):
        super().__init__(app)
        self.config = config

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        host = request.headers.get("host", "")
        csp = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
               f"font-src 'self' data:; connect-src 'self' wss://{host} ws://{host}; media-src 'self' blob:; "
               "worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
               "form-action 'self'; object-src 'none'")
        h = response.headers
        h.setdefault("Content-Security-Policy", csp)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Permissions-Policy", "microphone=(self), camera=(), geolocation=(), payment=(), usb=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if self.config.secure_cookies:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response


def create_app(config: Config | None = None, state: AppState | None = None) -> FastAPI:
    cfg = config or Config()
    jarvis = state or AppState(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        problems = cfg.production_problems()
        if problems:
            for p in problems:
                log.error("UNSAFE PRODUCTION CONFIG: %s", p)
            raise RuntimeError("refusing to start in production with unsafe configuration: " + "; ".join(problems))
        await jarvis.startup()
        app.state.jarvis = jarvis
        try:
            yield
        finally:
            await jarvis.shutdown()

    app = FastAPI(title="JARVIS Trading Command Center", version=__version__, lifespan=lifespan,
                  docs_url=None if cfg.is_production else "/api/docs", redoc_url=None,
                  openapi_url=None if cfg.is_production else "/api/openapi.json")
    app.add_middleware(SecurityHeaders, config=cfg)
    app.include_router(auth.router)
    app.include_router(system.router)
    app.include_router(trading.router)
    app.include_router(ws.router)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": f"internal error: {type(exc).__name__}"}, status_code=500)

    dist = cfg.resolved_web_dist
    if dist is not None:
        _mount_spa(app, dist)
    else:
        @app.get("/", include_in_schema=False)
        async def no_ui():
            return JSONResponse({"service": "JARVIS API", "version": __version__,
                                 "ui": "not built — run `npm run build` in trading/web"})
    return app


def _mount_spa(app: FastAPI, dist: Path) -> None:
    root = dist.resolve()
    index = root / "index.html"

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        target = (root / path).resolve() if path else index
        if path and target.is_file() and root in target.parents:
            headers = {}
            if target.name in ("sw.js", "manifest.webmanifest"):
                headers["Cache-Control"] = "no-cache"
                headers["Service-Worker-Allowed"] = "/"
            elif "/assets/" in f"/{path}":
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return FileResponse(target, headers=headers)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
