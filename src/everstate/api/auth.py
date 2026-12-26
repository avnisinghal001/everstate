"""Authentication for the HTTP API: who is calling. Authorization lives in everstate.policy.

Accepted credentials (identity headers such as X-Goog-Authenticated-User-Email are never
trusted on their own):

1. `session` cookie   a Firebase session cookie (Google-signed; revocation checked), or off
                      Cloud Run only, a local developer session from the login page
2. Bearer token       an Everstate API key (`es_…`, issued in the console, stored hashed),
                      a Firebase ID token for this project, or a Google-signed OIDC token whose
                      audience is this service's public URL
3. Cloud IAP          a verified IAP JWT assertion, only when AUTH_IAP_AUDIENCE is set

The email allowlist (AUTH_ALLOWED_EMAILS: emails, domains or `*`) is applied afterwards and
fails closed when empty. Off Cloud Run an unset allowlist means `*` for local development.
"""

from __future__ import annotations

import logging
import os
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping

from fastapi import Request
from starlette.concurrency import run_in_threadpool

from everstate.engine import Everstate
from everstate.service import email_for_api_key

from . import firebase as fs

log = logging.getLogger("everstate.api.auth")
IAP_PUBLIC_KEYS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
IAP_ISSUER = "https://cloud.google.com/iap"


def _csv(raw: str | None) -> frozenset[str]:
    return frozenset(x.strip().lower() for x in (raw or "").split(",") if x.strip())


def _origin(url: str) -> str:
    parsed = urllib.parse.urlparse((url or "").strip())
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""


@dataclass(frozen=True)
class AuthConfig:
    allowed_emails: str = "*"
    org_domains: frozenset[str] = frozenset()
    admins: frozenset[str] = frozenset()
    iap_audience: str = ""
    oidc_audiences: tuple[str, ...] = ()
    firebase_web: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AuthConfig":
        env = os.environ if env is None else env
        on_cloud_run = bool(env.get("K_SERVICE"))
        allowed = env.get("AUTH_ALLOWED_EMAILS")
        public = _origin(env.get("EVERSTATE_PUBLIC_URL", ""))
        return cls(
            allowed_emails=allowed if allowed is not None else ("" if on_cloud_run else "*"),
            org_domains=_csv(env.get("EVERSTATE_ORG_DOMAINS")),
            admins=_csv(env.get("EVERSTATE_ADMINS")),
            iap_audience=env.get("AUTH_IAP_AUDIENCE", "").strip(),
            oidc_audiences=(public,) if public.startswith("https://") else (),
            firebase_web={k: env.get(v, "") for k, v in {
                "apiKey": "FIREBASE_API_KEY", "authDomain": "FIREBASE_AUTH_DOMAIN", "projectId": "FIREBASE_PROJECT_ID",
                "appId": "FIREBASE_APP_ID", "messagingSenderId": "FIREBASE_MESSAGING_SENDER_ID",
                "storageBucket": "FIREBASE_STORAGE_BUCKET"}.items()},
        )

    @property
    def firebase_enabled(self) -> bool:
        return bool(self.firebase_web.get("apiKey") and self.firebase_web.get("projectId"))


def is_email_authorized(email: str, allowed: str) -> bool:
    """Exact email, bare domain, `@domain` or `*`. An empty allowlist allows nobody."""
    if not email or "@" not in email:
        return False
    email = email.strip().lower()
    domain = email.split("@", 1)[1]
    for item in (x.strip().lower() for x in (allowed or "").split(",")):
        if item and (item == "*" or item == email or item == domain or item == f"@{domain}"):
            return True
    return False


def _verify_iap(assertion: str, audience: str) -> str | None:
    from google.auth.transport.requests import Request as AuthRequest
    from google.oauth2 import id_token

    try:
        claims = id_token.verify_token(assertion, AuthRequest(), audience=audience, certs_url=IAP_PUBLIC_KEYS_URL)
    except Exception as exc:  # noqa: BLE001 - fail closed
        log.info("IAP assertion rejected: %s", exc)
        return None
    if claims and claims.get("iss") == IAP_ISSUER and claims.get("email"):
        return str(claims["email"]).strip().lower()
    return None


def _verify_jwt(token: str, cfg: AuthConfig) -> str | None:
    try:
        return fs.verify_firebase_id_token(token).email
    except Exception as exc:  # noqa: BLE001
        log.debug("bearer token is not a Firebase ID token: %s", exc)
    if cfg.oidc_audiences:
        try:
            return fs.verify_google_oidc_token(token, cfg.oidc_audiences).email
        except Exception as exc:  # noqa: BLE001
            log.debug("bearer token is not an OIDC token for this service: %s", exc)
    return None


def _verify_cookie(cookie: str) -> str | None:
    local = fs.verify_local_dev_session(cookie)
    if local:
        return local
    if cookie.count(".") == 2:
        try:
            return fs.verify_firebase_session_cookie(cookie).email
        except Exception as exc:  # noqa: BLE001 - fail closed
            log.info("session cookie rejected: %s", exc)
    return None


async def authenticate(request: Request, engine: Everstate, cfg: AuthConfig) -> tuple[str, str] | None:
    """Return (email, credential type) for a verified caller, or None. Blocking verification
    (certificate fetches, account lookups) runs in a worker thread, never on the event loop."""
    cookie = request.cookies.get(fs.SESSION_COOKIE_NAME)
    if cookie:
        email = await run_in_threadpool(_verify_cookie, cookie)
        if email:
            return email, "dev" if cookie.startswith("local-dev.") else "session"

    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        token = header.split(" ", 1)[1].strip()
        if token.startswith("es_"):
            email = await email_for_api_key(engine, token)
            if email:
                return email, "api_key"
        elif token.count(".") == 2:
            email = await run_in_threadpool(_verify_jwt, token, cfg)
            if email:
                return email, "token"

    if cfg.iap_audience:
        assertion = request.headers.get("x-goog-iap-jwt-assertion")
        if assertion:
            email = await run_in_threadpool(_verify_iap, assertion, cfg.iap_audience)
            if email:
                return email, "iap"
    return None


def is_secure_request(request: Request) -> bool:
    return fs.is_running_on_cloud_run() or request.headers.get("x-forwarded-proto") == "https" \
        or request.url.scheme == "https"


def auth_config_payload(cfg: AuthConfig) -> dict[str, Any]:
    return {**cfg.firebase_web, "firebaseEnabled": cfg.firebase_enabled,
            "isLocalDev": fs.is_local_dev_auth_allowed(), "allowedEmailDomains": cfg.allowed_emails}
