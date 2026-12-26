"""The Everstate service: one FastAPI app for the console, the REST API and agent clients.

    uvicorn everstate.api.app:app            # or: python -m everstate serve

Startup builds one engine from EVERSTATE_* settings and refuses to run on Cloud Run with
non-durable adapters (Settings.check_deployable). The built dashboard (web/dist) is served
from the same origin, so the session cookie never crosses sites.
"""

from __future__ import annotations

import logging
import os
import pathlib
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from everstate import __version__
from everstate.config import Settings
from everstate.domain import (
    Conflict, EverstateError, Forbidden, LLMError, NotFound, TenantViolation,
)
from everstate.engine import Everstate
from everstate.policy import principal_for

from .auth import AuthConfig, authenticate, is_email_authorized
from .routes import router
from .session import router as session_router

log = logging.getLogger("everstate.api")

PUBLIC_API = {"/api/health", "/api/auth/config", "/api/auth/me", "/api/auth/session", "/api/auth/logout"}
STATIC_SUFFIXES = (".css", ".js", ".mjs", ".map", ".jpg", ".jpeg", ".png", ".svg", ".ico", ".webp", ".woff",
                   ".woff2", ".ttf", ".otf", ".txt", ".webmanifest")
DEFAULT_DIST = pathlib.Path(__file__).resolve().parents[3] / "web" / "dist"


def _status_for(exc: Exception) -> int:
    if isinstance(exc, (Forbidden, TenantViolation)):
        return 403
    if isinstance(exc, NotFound):
        return 404
    if isinstance(exc, Conflict):
        return 409
    if isinstance(exc, LLMError):
        return 502
    if isinstance(exc, ValueError):
        return 422
    return 500


def create_app(*, settings: Settings | None = None, auth: AuthConfig | None = None,
               engine: Everstate | None = None, web_dist: pathlib.Path | None = None) -> FastAPI:
    if engine is None:
        settings = settings or Settings.from_env()
        settings.check_deployable()
        engine = Everstate.from_settings(settings)
    auth = auth or AuthConfig.from_env()
    dist = web_dist or pathlib.Path(os.environ.get("EVERSTATE_WEB_DIST", DEFAULT_DIST))

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await engine.rt.index.ensure()
        log.info("everstate %s ready: %s", __version__, engine.rt.settings.describe())
        yield
        await engine.aclose()

    app = FastAPI(title="Everstate", version=__version__, lifespan=lifespan,
                  description="Governed long-term memory for AI agents.")
    app.state.engine, app.state.auth = engine, auth
    app.include_router(session_router)
    app.include_router(router)

    # ------------------------------------------------------------ errors
    @app.exception_handler(EverstateError)
    async def everstate_error(request: Request, exc: EverstateError) -> JSONResponse:
        status = _status_for(exc)
        if status >= 500:
            log.exception("request failed", exc_info=exc)
        return JSONResponse(status_code=status, content={"detail": str(exc) if status < 500 else "internal error"})

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    # ------------------------------------------------------------ authentication middleware
    @app.middleware("http")
    async def authenticate_requests(request: Request, call_next: Any) -> Response:
        path = request.url.path
        is_api = path.startswith("/api/")
        if (is_api and path in PUBLIC_API) or (not is_api and (path == "/login" or path.endswith(STATIC_SUFFIXES))):
            return await call_next(request)
        found = await authenticate(request, engine, auth)
        if not found:
            if is_api:
                return JSONResponse(status_code=401, content={"detail": "authentication required"})
            return RedirectResponse(url="/login", status_code=302)
        email, via = found
        if not is_email_authorized(email, auth.allowed_emails):
            if is_api:
                return JSONResponse(status_code=403, content={"detail": f"{email} is not allowed to use this service"})
            return RedirectResponse(url="/login?error=unauthorized", status_code=302)
        request.state.principal = principal_for(email, org_domains=auth.org_domains, admins=auth.admins, via=via)
        return await call_next(request)

    # ------------------------------------------------------------ public endpoints
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        """Liveness: no secrets, no backend calls."""
        return {"ok": True, "version": __version__, "profile": engine.rt.settings.profile}

    # ------------------------------------------------------------ dashboard (SPA)
    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> Response:
        if path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "not found"})
        target = (dist / path).resolve()
        if path and target.is_file() and dist.resolve() in target.parents:
            return FileResponse(target)
        index = dist / "index.html"
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return JSONResponse(status_code=404, content={"detail": "dashboard not built: run `make build`"})

    return app


class _AppProxy:
    """`everstate.api.app:app` for uvicorn, built on first use so imports stay side-effect free."""

    _app: FastAPI | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self._app is None:
            type(self)._app = create_app()
        await self._app(scope, receive, send)  # type: ignore[misc]


app = _AppProxy()
