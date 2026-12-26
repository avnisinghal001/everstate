"""Sign-in and sign-out for the dashboard: exchanging a Google sign-in for a session cookie.

Public endpoints (no session required). The app's engine and AuthConfig come from app.state.
Blocking Firebase calls run in a worker thread, never on the event loop.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from everstate.policy import principal_for

from . import firebase as fs
from .auth import AuthConfig, auth_config_payload, authenticate, is_email_authorized, is_secure_request

log = logging.getLogger("everstate.api.session")
router = APIRouter(tags=["auth"])
DEFAULT_DEV_EMAIL = "developer@example.com"


class SessionRequest(BaseModel):
    idToken: str = Field(..., min_length=1, description="Firebase ID token, or the local developer login marker")
    email: str | None = Field(None, description="local developer login only: the email to act as")


def _auth(request: Request) -> AuthConfig:
    return request.app.state.auth


@router.get("/api/auth/config")
async def auth_config(request: Request) -> dict[str, Any]:
    return auth_config_payload(_auth(request))


@router.get("/api/auth/me")
async def auth_me(request: Request) -> dict[str, Any]:
    auth = _auth(request)
    found = await authenticate(request, request.app.state.engine, auth)
    if not found or not is_email_authorized(found[0], auth.allowed_emails):
        return {"authenticated": False, "email": None}
    p = principal_for(found[0], org_domains=auth.org_domains, admins=auth.admins, via=found[1])
    return {"authenticated": True, "email": p.email, "tenant": p.tenant_id, "is_admin": p.is_admin, "via": p.via}


async def _verified_email(token: str) -> str:
    try:
        identity = await run_in_threadpool(fs.verify_firebase_id_token, token,
                                           max_auth_age_seconds=fs.SESSION_EXCHANGE_MAX_AUTH_AGE_SECONDS)
    except Exception as exc:  # noqa: BLE001 - fail closed
        log.info("sign-in rejected: %s", exc)
        raise HTTPException(401, "could not verify sign-in") from exc
    return identity.email


@router.post("/api/auth/session")
async def create_session(body: SessionRequest, request: Request, response: Response) -> dict[str, Any]:
    """Local developer login (off Cloud Run only) or a Firebase ID token -> HttpOnly session cookie."""
    token = body.idToken.strip()
    local = token == fs.LOCAL_DEV_LOGIN_TOKEN and fs.is_local_dev_auth_allowed()
    if local:
        email = (body.email or DEFAULT_DEV_EMAIL).strip().lower()
        try:
            principal_for(email)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        email = await _verified_email(token)
    if not is_email_authorized(email, _auth(request).allowed_emails):
        raise HTTPException(403, f"{email} is not allowed to use this service")
    if local:
        cookie = fs.create_local_dev_session(email)
    else:
        try:
            cookie = await run_in_threadpool(fs.create_firebase_session_cookie, token, fs.SESSION_TTL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            log.error("createSessionCookie failed: %s", exc)
            raise HTTPException(502, "could not start a session") from exc
    response.set_cookie(key=fs.SESSION_COOKIE_NAME, value=cookie, max_age=fs.SESSION_TTL_SECONDS, path="/",
                        httponly=True, secure=is_secure_request(request), samesite="lax")
    return {"status": "ok", "email": email}


def _end_session(request: Request, response: Response) -> None:
    fs.revoke_local_dev_session(request.cookies.get(fs.SESSION_COOKIE_NAME))
    response.delete_cookie(fs.SESSION_COOKIE_NAME, path="/", httponly=True, secure=is_secure_request(request),
                           samesite="lax")


@router.post("/api/auth/logout")
async def logout_api(request: Request, response: Response) -> dict[str, str]:
    _end_session(request, response)
    return {"status": "ok"}


@router.get("/logout", include_in_schema=False)
async def logout_page(request: Request) -> Response:
    redirect = RedirectResponse(url="/login", status_code=302)
    _end_session(request, redirect)
    return redirect
