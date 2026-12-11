"""Confirmed identity linking and its short-lived, process-local pending state."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.auth import crypto, sessions
from ahoy.auth.sessions import DB, LINK_COOKIE_DEV, LINK_COOKIE_PROD, Auth, AuthState
from ahoy.github.mock import MockGitHub
from ahoy.github.user_client import UserTokens
from ahoy.harness.schemas import User
from ahoy.store import auth as auth_store
from ahoy.store.models import UserRow

_log = logging.getLogger("ahoy.auth")
LINK_TTL = timedelta(minutes=10)
LINK_TTL_S = int(LINK_TTL.total_seconds())
LINK_COOKIE_PATH = "/auth/link"
LINK_KEY_INFO = b"ahoy-link-cookie"

router = APIRouter()


class AuthorizeURL(BaseModel):
    authorize_url: str


class PendingLink(BaseModel):
    provider: str
    display: str


async def _link_user(request: Request, auth: Auth, db: DB) -> User:
    user = await session_user(
        auth, db, request.cookies.get(sessions.session_cookie_name(auth.settings))
    )
    if user is None:
        raise HTTPException(401, "not signed in")
    request.state.user_id = user.id
    return user


LinkUser = Depends(_link_user)


def link_cookie_name(auth: AuthState) -> str:
    return LINK_COOKIE_PROD if auth.settings.ahoy_env == "prod" else LINK_COOKIE_DEV


def _link_signature(auth: AuthState, link_id: str) -> str:
    key = crypto.derive_subkey(auth.key, LINK_KEY_INFO)
    return hmac.new(key, link_id.encode("ascii"), hashlib.sha256).hexdigest()


def _decode_link_cookie(auth: AuthState, value: str | None) -> str | None:
    if not value or value.count(".") != 1:
        return None
    link_id, signature = value.split(".")
    if len(link_id) != 43 or not signature:
        return None
    try:
        valid = hmac.compare_digest(signature, _link_signature(auth, link_id))
    except (UnicodeError, ValueError):
        return None
    return link_id if valid else None


def set_link_cookie(response: Response, auth: AuthState, link_id: str) -> None:
    response.set_cookie(
        link_cookie_name(auth),
        f"{link_id}.{_link_signature(auth, link_id)}",
        max_age=LINK_TTL_S,
        path=LINK_COOKIE_PATH,
        secure=auth.settings.ahoy_env == "prod",
        httponly=True,
        samesite="lax",
    )


def clear_link_cookie(response: Response, auth: AuthState) -> None:
    sessions._clear(response, link_cookie_name(auth), auth.settings, path=LINK_COOKIE_PATH)


def _sweep(auth: AuthState) -> None:
    now = auth.now()
    for link_id, entry in list(auth.pending_links.items()):
        expires = entry.get("expires")
        if not expires or expires <= now:
            del auth.pending_links[link_id]


def create_pending_link(
    auth: AuthState,
    *,
    provider: str,
    subject: str,
    login_or_email: str,
    avatar: str | None,
    user_id: UUID,
    github_tokens: UserTokens | None = None,
) -> str:
    _sweep(auth)
    link_id = secrets.token_urlsafe(32)
    auth.pending_links[link_id] = {
        "provider": provider,
        "subject": subject,
        "login_or_email": login_or_email,
        "avatar": avatar,
        "user_id": user_id,
        "github_tokens": github_tokens,
        "expires": auth.now() + LINK_TTL,
    }
    return link_id


async def session_user(auth: AuthState, db: AsyncSession, cookie: str | None) -> User | None:
    return await sessions.read_session_user(auth, db, cookie)


def _mock_provider(request: Request, auth: Auth, provider: str) -> bool:
    if auth.settings.ahoy_env not in {"dev", "test"}:
        return False
    if provider == "github":
        return isinstance(auth.github, MockGitHub)
    from ahoy.auth.google_mock import MockGoogle

    return isinstance(getattr(request.app.state, "google_oidc", None), MockGoogle)


def _start_link(request: Request, auth: Auth, user: User, provider: str) -> Response:
    from ahoy.auth import github_oauth, google_oidc

    settings = auth.settings
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    nonce = secrets.token_urlsafe(32) if provider == "google" else None
    expires = int(auth.now().timestamp()) + github_oauth.PREAUTH_TTL_S
    challenge = github_oauth.code_challenge(verifier)
    if _mock_provider(request, auth, provider):
        mock_user = "dave"
        authorize_url = "/auth/mock/authorize?" + urlencode(
            {"provider": provider, "user": mock_user, "state": state}
        )
    elif provider == "github":
        authorize_url = (
            github_oauth.AUTHORIZE_URL
            + "?"
            + urlencode(
                {
                    "client_id": settings.github_client_id or "",
                    "redirect_uri": github_oauth.redirect_uri(settings),
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        )
    else:
        authorize_url = (
            google_oidc.AUTHORIZE_URL
            + "?"
            + urlencode(
                {
                    "client_id": settings.google_client_id or "",
                    "redirect_uri": google_oidc._redirect_uri(settings),
                    "response_type": "code",
                    "scope": "openid email",
                    "state": state,
                    "nonce": nonce or "",
                    "prompt": "select_account",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                }
            )
        )
    response = JSONResponse({"authorize_url": authorize_url})
    preauth = github_oauth.encode_preauth(
        auth,
        state,
        verifier,
        expires,
        provider=provider,
        nonce=nonce,
        intent="link",
        link_user_id=str(user.id),
    )
    response.set_cookie(
        sessions.preauth_cookie_name(settings),
        preauth,
        max_age=github_oauth.PREAUTH_TTL_S,
        path="/",
        secure=settings.ahoy_env == "prod",
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/auth/github/link", response_model=AuthorizeURL)
async def start_github_link(request: Request, auth: Auth, user: User = LinkUser) -> Response:
    return _start_link(request, auth, user, "github")


@router.post("/auth/google/link", response_model=AuthorizeURL)
async def start_google_link(request: Request, auth: Auth, user: User = LinkUser) -> Response:
    from ahoy.auth import google_oidc

    if not google_oidc._enabled(auth.settings):
        return Response(status_code=404)
    return _start_link(request, auth, user, "google")


def _pending(auth: Auth, request: Request) -> tuple[str, dict[str, Any]] | None:
    _sweep(auth)
    link_id = _decode_link_cookie(auth, request.cookies.get(link_cookie_name(auth)))
    if link_id is None:
        return None
    entry = auth.pending_links.get(link_id)
    return None if entry is None else (link_id, entry)


@router.get("/auth/link/pending", response_model=PendingLink)
async def pending(auth: Auth, request: Request, user: User = LinkUser) -> dict[str, str]:
    found = _pending(auth, request)
    if found is None:
        raise HTTPException(400, "pending link not found")
    entry = found[1]
    if entry["user_id"] != user.id:
        raise HTTPException(404, "pending link not found")
    return {"provider": entry["provider"], "display": entry["login_or_email"]}


def _failure(auth: Auth, reason: str) -> Response:
    response = RedirectResponse(f"/settings?link_error={reason}", status_code=303)
    clear_link_cookie(response, auth)
    return response


@router.post("/auth/link/confirm")
async def confirm(request: Request, auth: Auth, db: DB, user: User = LinkUser) -> Response:
    found = _pending(auth, request)
    if found is None:
        _log.info("link_refused reason=unknown user_id=%s", user.id)
        raise HTTPException(400, "pending link expired")
    link_id, entry = found
    if entry["user_id"] != user.id:
        _log.info(
            "link_refused reason=wrong_user provider=%s user_id=%s", entry["provider"], user.id
        )
        raise HTTPException(400, "pending link invalid")
    auth.pending_links.pop(link_id, None)
    try:
        async with db.begin():
            await db.execute(select(UserRow.id).where(UserRow.id == user.id).with_for_update())
            await auth_store.link_identity(
                db,
                user.id,
                entry["provider"],
                entry["subject"],
                entry["login_or_email"],
                entry["avatar"],
            )
            tokens = entry.get("github_tokens")
            if tokens is not None:
                await auth_store.save_tokens_rows(db, auth.key, user.id, tokens)
    except auth_store.AccountInUse:
        _log.info(
            "link_refused reason=account_in_use provider=%s user_id=%s",
            entry["provider"],
            user.id,
        )
        return _failure(auth, "account_in_use")
    except auth_store.LinkConflict:
        _log.info(
            "link_refused reason=link_conflict provider=%s user_id=%s",
            entry["provider"],
            user.id,
        )
        return _failure(auth, "link_conflict")
    except Exception:
        await db.rollback()
        _log.info(
            "link_refused reason=save_failed provider=%s user_id=%s",
            entry["provider"],
            user.id,
        )
        return _failure(auth, "link_failed")

    response = await sessions.rotate(request, db, user)
    if auth.access is not None:
        auth.access.invalidate_user(user.id)
    repo_list = getattr(request.app.state, "repo_list", None)
    if repo_list is not None:
        repo_list.invalidate_user(user.id)
    clear_link_cookie(response, auth)
    _log.info("identity_linked provider=%s user_id=%s", entry["provider"], user.id)
    return response


@router.post("/auth/link/cancel", status_code=204)
async def cancel(request: Request, auth: Auth, user: User = LinkUser) -> Response:
    found = _pending(auth, request)
    if found is None:
        _log.info("link_refused reason=unknown user_id=%s", user.id)
        response: Response = JSONResponse({"detail": "pending link expired"}, status_code=400)
        clear_link_cookie(response, auth)
        return response
    link_id, entry = found
    if entry["user_id"] != user.id:
        _log.info(
            "link_refused reason=wrong_user provider=%s user_id=%s", entry["provider"], user.id
        )
        response = JSONResponse({"detail": "pending link not found"}, status_code=404)
        clear_link_cookie(response, auth)
        return response
    auth.pending_links.pop(link_id, None)
    response = Response(status_code=204)
    clear_link_cookie(response, auth)
    return response
