"""`GET /auth/mock/login?user=<alice|bob|mallory>&provider=github|google`.

`create_app` includes this router only with a mock identity provider in dev or test. GitHub
sign-in uses the regular callback completion path. Google sign-in creates only a Google
identity and an aHoy session, and discards the mock token response.
"""

import hmac
import logging
import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

from ahoy.auth import google_oidc, sessions
from ahoy.auth.github_oauth import (
    code_challenge,
    complete_sign_in,
    decode_preauth,
    redirect_uri,
)
from ahoy.auth.google_mock import MockGoogle
from ahoy.auth.sessions import DB, Auth
from ahoy.github.mock import MockGitHub
from ahoy.store import auth as auth_store

router = APIRouter()
_log = logging.getLogger("ahoy.auth")


@router.get("/auth/mock/login")
async def mock_login(
    request: Request, auth: Auth, db: DB, user: str = "", provider: str = "github"
) -> Response:
    if provider == "google":
        google = getattr(request.app.state, "google_oidc", None)
        if not isinstance(google, MockGoogle) or user not in google.users:
            raise HTTPException(400, "unknown mock user")
        verifier = secrets.token_urlsafe(48)
        nonce = secrets.token_urlsafe(32)
        code = google.issue_code(user, code_challenge(verifier), nonce)
        await google.exchange_code(code, verifier, "")
        fixture = google.users[user]
        db_user = await auth_store.upsert_google_user(
            db, fixture.sub, fixture.email, default_model=auth.default_model
        )
        response = await sessions.start(request, db, db_user, github_tokens=None)
        _log.info("sign_in provider=google user_id=%s", db_user.id)
        return response
    if provider != "github":
        raise HTTPException(400, "unknown mock provider")
    github = auth.github
    if not isinstance(github, MockGitHub):  # create_app never registers it otherwise
        raise HTTPException(404)
    if user not in github.users:
        raise HTTPException(400, "unknown mock user")
    verifier = secrets.token_urlsafe(48)
    code = github.issue_code(user, code_challenge(verifier))
    tokens = await github.exchange_code(code, verifier, redirect_uri(auth.settings))
    return await complete_sign_in(request, db, tokens)


@router.get("/auth/mock/authorize")
async def mock_authorize(
    request: Request,
    auth: Auth,
    provider: str = "",
    user: str = "",
    state: str = "",
) -> Response:
    """Play the provider authorize page while exercising the real callback."""
    settings = auth.settings
    if provider == "github" and not isinstance(auth.github, MockGitHub):
        raise HTTPException(404)
    google = getattr(request.app.state, "google_oidc", None)
    if provider == "google" and not isinstance(google, MockGoogle):
        raise HTTPException(404)
    if provider not in ("github", "google"):
        raise HTTPException(404)
    value = request.cookies.get(sessions.preauth_cookie_name(settings))
    preauth = decode_preauth(auth, value, provider)
    try:
        matches = preauth is not None and hmac.compare_digest(
            state.encode("utf-8"), preauth["state"].encode("utf-8")
        )
    except UnicodeError:
        matches = False
    if not matches or preauth is None:
        raise HTTPException(400, "invalid mock authorization")

    if provider == "github":
        github = auth.github
        if not isinstance(github, MockGitHub):
            raise HTTPException(404)
        user = user or "alice"
        if user not in github.users:
            raise HTTPException(400, "unknown mock user")
        code = github.issue_code(user, code_challenge(preauth["verifier"]))
        callback_uri = redirect_uri(settings)
    else:
        if not isinstance(google, MockGoogle):
            raise HTTPException(404)
        user = user or "carol"
        if user not in google.users:
            raise HTTPException(400, "unknown mock user")
        code = google.issue_code(user, code_challenge(preauth["verifier"]), preauth["nonce"])
        callback_uri = settings.app_origin.rstrip("/") + google_oidc.CALLBACK_PATH

    return RedirectResponse(
        f"{callback_uri}?{urlencode({'code': code, 'state': state})}", status_code=302
    )
