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
from pydantic import BaseModel, Field

from everstate import __version__
from everstate.config import Settings
from everstate.domain import (
    Conflict, EverstateError, Forbidden, LLMError, NotFound, TenantViolation,
)
from everstate.engine import Everstate
from everstate.policy import principal_for

from . import firebase as fs
from .auth import AuthConfig, auth_config_payload, authenticate, is_email_authorized, is_secure_request
from .routes import router

log = logging.getLogger("everstate.api")

PUBLIC_API = {"/api/health", "/api/auth/config", "/api/auth/me", "/api/auth/session", "/api/auth/logout"}
STATIC_SUFFIXES = (".css", ".js", ".mjs", ".map", ".jpg", ".jpeg", ".png", ".svg", ".ico", ".webp", ".woff",
                   ".woff2", ".ttf", ".otf", ".txt", ".webmanifest")
DEFAULT_DIST = pathlib.Path(__file__).resolve().parents[3] / "web" / "dist"


class SessionRequest(BaseModel):
    idToken: str = Field(..., min_length=1, description="Firebase ID token, or the local developer login marker")
    email: str | None = Field(None, description="local developer login only: the email to act as")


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

    @app.get("/api/auth/config")
    async def auth_config() -> dict[str, Any]:
        return auth_config_payload(auth)

    @app.get("/api/auth/me")
    async def auth_me(request: Request) -> dict[str, Any]:
        found = await authenticate(request, engine, auth)
        if not found or not is_email_authorized(found[0], auth.allowed_emails):
            return {"authenticated": False, "email": None}
        p = principal_for(found[0], org_domains=auth.org_domains, admins=auth.admins, via=found[1])
        return {"authenticated": True, "email": p.email, "tenant": p.tenant_id, "is_admin": p.is_admin, "via": p.via}

    @app.post("/api/auth/session")
    async def create_session(body: SessionRequest, request: Request, response: Response) -> dict[str, Any]:
        from starlette.concurrency import run_in_threadpool

        token = body.idToken.strip()
        local = token == fs.LOCAL_DEV_LOGIN_TOKEN and fs.is_local_dev_auth_allowed()
        if local:
            email = (body.email or "developer@example.com").strip().lower()
            try:
                principal_for(email)
            except ValueError as exc:
                return JSONResponse(status_code=422, content={"detail": str(exc)})  # type: ignore[return-value]
        else:
            try:
                email = (await run_in_threadpool(
                    fs.verify_firebase_id_token, token,
                    max_auth_age_seconds=fs.SESSION_EXCHANGE_MAX_AUTH_AGE_SECONDS)).email
            except Exception as exc:  # noqa: BLE001 - fail closed
                log.info("sign-in rejected: %s", exc)
                return JSONResponse(status_code=401, content={"detail": "could not verify sign-in"})  # type: ignore[return-value]
        if not is_email_authorized(email, auth.allowed_emails):
            return JSONResponse(status_code=403, content={"detail": f"{email} is not allowed to use this service"})  # type: ignore[return-value]
        if local:
            cookie = fs.create_local_dev_session(email)
        else:
            try:
                cookie = await run_in_threadpool(fs.create_firebase_session_cookie, token, fs.SESSION_TTL_SECONDS)
            except Exception as exc:  # noqa: BLE001
                log.error("createSessionCookie failed: %s", exc)
                return JSONResponse(status_code=502, content={"detail": "could not start a session"})  # type: ignore[return-value]
        response.set_cookie(key=fs.SESSION_COOKIE_NAME, value=cookie, max_age=fs.SESSION_TTL_SECONDS, path="/",
                            httponly=True, secure=is_secure_request(request), samesite="lax")
        return {"status": "ok", "email": email}

    def _logout(request: Request, response: Response) -> None:
        fs.revoke_local_dev_session(request.cookies.get(fs.SESSION_COOKIE_NAME))
        response.delete_cookie(fs.SESSION_COOKIE_NAME, path="/", httponly=True, secure=is_secure_request(request),
                               samesite="lax")

    @app.post("/api/auth/logout")
    async def logout_api(request: Request, response: Response) -> dict[str, str]:
        _logout(request, response)
        return {"status": "ok"}

    @app.get("/logout", include_in_schema=False)
    async def logout_page(request: Request) -> Response:
        redirect = RedirectResponse(url="/login", status_code=302)
        _logout(request, redirect)
        return redirect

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


def _lazy_app() -> FastAPI:
    return create_app()


class _AppProxy:
    """`everstate.api.app:app` for uvicorn, built on first use so imports stay side-effect free."""

    _app: FastAPI | None = None

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if self._app is None:
            type(self)._app = _lazy_app()
        await self._app(scope, receive, send)  # type: ignore[misc]


app = _AppProxy()
