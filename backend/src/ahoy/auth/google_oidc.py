"""Google OpenID Connect sign-in with PKCE and a signed, provider-bound pre-auth cookie."""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, SecretStr

from ahoy.auth import github_oauth, linking, sessions
from ahoy.auth.github_oauth import code_challenge
from ahoy.auth.sessions import Auth, preauth_cookie_name
from ahoy.config import Settings
from ahoy.store import auth as auth_store

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_EXCHANGE_ENDPOINT = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
CALLBACK_PATH = "/auth/google/callback"
LOGIN_PATH = "/auth/google/login"
PREAUTH_TTL_S = 600
_STATE_BYTES = 32
_VERIFIER_BYTES = 48
_log = logging.getLogger("ahoy.auth")

router = APIRouter()


class AuthProviders(BaseModel):
    github: bool = True
    google: bool


@router.get("/auth/providers", response_model=AuthProviders)
async def providers(auth: Auth, response: Response) -> AuthProviders:
    response.headers["Cache-Control"] = "max-age=300"
    return AuthProviders(google=_enabled(auth.settings))


class JWKSUnavailable(Exception):
    """Google signing keys could not be fetched, so verification must fail closed."""


class GoogleOIDCClient:
    """HTTP client and bounded JWKS cache for Google's fixed OIDC endpoints."""

    def __init__(self, client_id: str, client_secret: SecretStr) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self._keys: dict[str, dict[str, Any]] = {}
        self._expires_at = 0.0

    async def exchange_code(self, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.post(
                GOOGLE_EXCHANGE_ENDPOINT,
                data={
                    "code": code,
                    "client_id": self.client_id,
                    "client_secret": self.client_secret.get_secret_value(),
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                    "code_verifier": verifier,
                },
            )
            response.raise_for_status()
            result = response.json()
        if not isinstance(result, dict) or not isinstance(result.get("id_token"), str):
            raise ValueError("invalid token response")
        return result

    async def jwks(self) -> tuple[list[dict[str, Any]], str]:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.get(JWKS_URL)
            response.raise_for_status()
            result = response.json()
        keys = result.get("keys") if isinstance(result, dict) else None
        if not isinstance(keys, list) or any(not isinstance(key, dict) for key in keys):
            raise ValueError("invalid jwks")
        return keys, response.headers.get("cache-control", "")

    async def signing_key(self, kid: str, *, force: bool = False) -> Any | None:
        now = time.monotonic()
        if force or now >= self._expires_at:
            try:
                keys, cache_control = await self.jwks()
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise JWKSUnavailable from exc
            self._keys = {
                key_id: key
                for key in keys
                if isinstance((key_id := key.get("kid")), str)
                and key.get("kty") == "RSA"
                and key.get("use", "sig") == "sig"
            }
            match = re.search(r"(?:^|,)\s*max-age=(\d+)", cache_control, re.I)
            max_age = min(int(match.group(1)), 24 * 60 * 60) if match else 0
            if re.search(r"(?:^|,)\s*(?:no-cache|no-store)\b", cache_control, re.I):
                max_age = 0
            self._expires_at = now + max_age
        key = self._keys.get(kid)
        if key is None and not force:
            return await self.signing_key(kid, force=True)
        if key is None:
            return None
        try:
            return jwt.PyJWK.from_dict(key, algorithm="RS256").key
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            raise JWKSUnavailable from exc


def _enabled(settings: Settings) -> bool:
    return bool(
        (settings.google_client_id or "").strip()
        and settings.google_client_secret is not None
        and settings.google_client_secret.get_secret_value().strip()
    )


def _redirect_uri(settings: Settings) -> str:
    return settings.app_origin.rstrip("/") + CALLBACK_PATH


def _failed(settings: Settings, status: int = 400) -> Response:
    return github_oauth._failed(settings, status)


def _claims(token: str, signing_key: Any, client_id: str) -> dict[str, Any]:
    claims = jwt.decode(
        token,
        signing_key,
        algorithms=["RS256"],
        audience=client_id,
        issuer=("https://accounts.google.com", "accounts.google.com"),
        options={
            "strict_aud": True,
            "require": ["iss", "aud", "exp", "iat", "sub", "email", "nonce", "email_verified"],
        },
        leeway=60,
    )
    if claims.get("azp", client_id) != client_id:
        raise ValueError("authorized_party")
    if claims.get("email_verified") is not True:
        raise ValueError("email_unverified")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise ValueError("subject")
    if not isinstance(claims.get("email"), str) or not claims["email"]:
        raise ValueError("email")
    return claims


def _nonce_matches(actual: Any, expected: str) -> bool:
    if not isinstance(actual, str):
        return False
    try:
        return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeError:
        return False


def _state_matches(actual: str, expected: str) -> bool:
    try:
        return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeError:
        return False


@router.get(LOGIN_PATH)
async def login(auth: Auth) -> Response:
    settings = auth.settings
    if not _enabled(settings):
        return Response(status_code=404)
    state = secrets.token_urlsafe(_STATE_BYTES)
    verifier = secrets.token_urlsafe(_VERIFIER_BYTES)
    nonce = secrets.token_urlsafe(_STATE_BYTES)
    exp = int(auth.now().timestamp()) + PREAUTH_TTL_S
    query = urlencode(
        {
            "client_id": settings.google_client_id or "",
            "redirect_uri": _redirect_uri(settings),
            "response_type": "code",
            "scope": "openid email",
            "state": state,
            "nonce": nonce,
            "prompt": "select_account",
            "code_challenge": code_challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    response = RedirectResponse(f"{AUTHORIZE_URL}?{query}", status_code=302)
    response.set_cookie(
        preauth_cookie_name(settings),
        github_oauth.encode_preauth(auth, state, verifier, exp, provider="google", nonce=nonce),
        max_age=PREAUTH_TTL_S,
        path="/",
        secure=settings.ahoy_env == "prod",
        httponly=True,
        samesite="lax",
    )
    return response


@router.get(CALLBACK_PATH)
async def callback(
    request: Request,
    auth: Auth,
    code: str | None = None,
    state: str | None = None,
) -> Response:
    settings = auth.settings
    if not _enabled(settings):
        return Response(status_code=404)
    preauth = github_oauth.decode_preauth(
        auth, request.cookies.get(preauth_cookie_name(settings)), "google"
    )
    if preauth is None or not state or not code:
        _log.info("id_token_rejected reason=preauth")
        return _failed(settings)
    if not _state_matches(state, preauth["state"]):
        _log.info("id_token_rejected reason=state")
        return _failed(settings)
    if auth.sessionmaker is None:
        return _failed(settings, 503)
    link_user = None
    if preauth["intent"] == "link":
        cookie = request.cookies.get(sessions.session_cookie_name(settings))
        try:
            link_user_id = UUID(preauth["link_user_id"])
        except (TypeError, ValueError):
            link_user_id = None
        async with auth.sessionmaker() as db:
            link_user = await linking.session_user(auth, db, cookie) if cookie else None
        if link_user is None or link_user.id != link_user_id:
            _log.info("link_refused reason=session_mismatch")
            return _failed(settings)
    client: Any = getattr(request.app.state, "google_oidc", None)
    if client is None:
        return _failed(settings, 503)
    try:
        token_response = await client.exchange_code(
            code, preauth["verifier"], _redirect_uri(settings)
        )
    except (httpx.HTTPError, ValueError, TypeError):
        _log.info("id_token_rejected reason=code_exchange")
        return _failed(settings)
    token = token_response.get("id_token") if isinstance(token_response, dict) else None
    if not isinstance(token, str) or not token:
        _log.info("id_token_rejected reason=missing_token")
        return _failed(settings)
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise ValueError("header")
        key = await client.signing_key(kid)
        if key is None:
            raise ValueError("unknown_key")
        claims = _claims(token, key, settings.google_client_id or "")
        if not _nonce_matches(claims.get("nonce"), preauth.get("nonce") or ""):
            raise ValueError("nonce")
    except JWKSUnavailable:
        _log.info("id_token_rejected reason=jwks_unavailable")
        return _failed(settings, 503)
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, KeyError):
        _log.info("id_token_rejected reason=claims")
        return _failed(settings)
    if preauth["intent"] == "link":
        if link_user is None:
            _log.info("link_refused reason=session_mismatch")
            return _failed(settings)
        link_id = linking.create_pending_link(
            auth,
            provider="google",
            subject=claims["sub"],
            login_or_email=claims["email"],
            avatar=None,
            user_id=link_user.id,
        )
        response: Response = RedirectResponse("/settings/link", status_code=303)
        linking.set_link_cookie(response, auth, link_id)
        github_oauth._clear_preauth(response, settings)
        return response
    if preauth["intent"] != "login":
        return _failed(settings)
    async with auth.sessionmaker() as db:
        user = await auth_store.upsert_google_user(
            db, claims["sub"], claims["email"], default_model=auth.default_model
        )
        response = await sessions.start(request, db, user, github_tokens=None)
    _log.info("sign_in provider=google user_id=%s", user.id)
    return response
