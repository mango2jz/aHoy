import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.auth.sessions import (
    DB,
    Auth,
    AuthState,
    clear_session_cookie_header,
    hash_cookie,
    session_cookie_name,
)
from ahoy.github.http import GitHubAuthError, GitHubError
from ahoy.github.user_client import UserTokens
from ahoy.harness.schemas import User
from ahoy.store import auth as auth_store
from ahoy.store.auth import StoredTokens, TokenCryptoError

REFRESH_MARGIN = timedelta(minutes=5)


def _unauthorized() -> HTTPException:
    return HTTPException(401, "not signed in")


def _unavailable() -> HTTPException:
    return HTTPException(503, "GitHub is unavailable, try again")


async def _read_tokens(
    auth: AuthState, db: AsyncSession, user: User
) -> tuple[StoredTokens | None, bytes | None]:
    try:
        tokens = await auth_store.get_tokens(db, auth.key, user.id)
        return tokens, tokens.refresh_token_nonce if tokens is not None else None
    except TokenCryptoError as exc:
        return None, exc.refresh_token_nonce


def _invalidate_user(auth: AuthState, user_id: UUID) -> None:
    if auth.access is not None:
        auth.access.invalidate_user(user_id)


async def _discard_tokens(
    auth: AuthState, db: AsyncSession, user: User, refresh_token_nonce: bytes | None
) -> None:
    if refresh_token_nonce is not None:
        await auth_store.delete_tokens_if_nonce(db, user.id, refresh_token_nonce)
    _invalidate_user(auth, user.id)


def github_status(
    user: User, tokens: StoredTokens | None, now: datetime
) -> Literal["linked", "reconnect", "none"]:
    if user.github_id is None:
        return "none"
    if tokens is not None and tokens.refresh_expires_at > now:
        return "linked"
    return "reconnect"


async def get_github_status(auth: AuthState, db: AsyncSession, user: User) -> str:
    if user.github_id is None:
        return "none"
    tokens, nonce = await _read_tokens(auth, db, user)
    now = auth.now()
    if tokens is None or tokens.refresh_expires_at <= now:
        await _discard_tokens(auth, db, user, nonce)
        tokens = None
    return github_status(user, tokens, now)


@asynccontextmanager
async def _own_session(auth: AuthState) -> AsyncIterator[AsyncSession]:
    if auth.sessionmaker is None:
        raise HTTPException(503, "database not configured")
    async with auth.sessionmaker() as db:
        yield db


async def _save(
    db: AsyncSession, auth: AuthState, user: User, old_nonce: bytes, fresh: UserTokens
) -> bool:
    try:
        return await auth_store.save_tokens(db, auth.key, user.id, fresh, old_nonce=old_nonce)
    except ValueError:
        raise
    except Exception:
        return await auth_store.save_tokens(db, auth.key, user.id, fresh, old_nonce=old_nonce)


async def _refresh_locked(auth: AuthState, user: User) -> SecretStr | None:
    async with auth.refresh_lock(user.id), _own_session(auth) as db:
        tokens, nonce = await _read_tokens(auth, db, user)
        if tokens is None:
            await _discard_tokens(auth, db, user, nonce)
            return None
        now = auth.now()
        if tokens.refresh_expires_at <= now:
            await _discard_tokens(auth, db, user, tokens.refresh_token_nonce)
            return None
        if tokens.access_expires_at - now > REFRESH_MARGIN:
            return tokens.access_token
        try:
            fresh = await auth.github.refresh(tokens.refresh_token)
        except GitHubAuthError:
            await _discard_tokens(auth, db, user, tokens.refresh_token_nonce)
            return None
        except GitHubError:
            raise _unavailable() from None
        try:
            saved = await _save(db, auth, user, tokens.refresh_token_nonce, fresh)
            if not saved:
                current, _ = await _read_tokens(auth, db, user)
                now = auth.now()
                if (
                    current is not None
                    and current.access_expires_at > now
                    and current.refresh_expires_at > now
                ):
                    return current.access_token
                return None
        except ValueError:
            await _discard_tokens(auth, db, user, tokens.refresh_token_nonce)
            return None
        except Exception:
            raise _unavailable() from None
        return fresh.access_token


def _finished(auth: AuthState) -> Callable[[asyncio.Task[SecretStr | None]], None]:
    def done(task: asyncio.Task[SecretStr | None]) -> None:
        auth.tasks.discard(task)
        if not task.cancelled():
            task.exception()

    return done


async def github_token(auth: AuthState, db: AsyncSession, user: User) -> SecretStr | None:
    tokens, nonce = await _read_tokens(auth, db, user)
    if tokens is None:
        await _discard_tokens(auth, db, user, nonce)
    else:
        now = auth.now()
        if tokens.refresh_expires_at <= now:
            await _discard_tokens(auth, db, user, tokens.refresh_token_nonce)
        elif tokens.access_expires_at - now > REFRESH_MARGIN:
            return tokens.access_token
        else:
            task = asyncio.ensure_future(_refresh_locked(auth, user))
            auth.tasks.add(task)
            task.add_done_callback(_finished(auth))
            token = await asyncio.shield(task)
            if token is not None:
                return token
    if await auth_store.end_if_github_only(db, user.id):
        raise HTTPException(
            401,
            "not signed in",
            headers={"set-cookie": clear_session_cookie_header(auth.settings)},
        )
    return None


async def current_user(request: Request, auth: Auth, db: DB) -> User:
    value = request.cookies.get(session_cookie_name(auth.settings))
    if not value:
        raise _unauthorized()
    try:
        user = await _signed_in(auth, db, value)
    except HTTPException as exc:
        if exc.status_code == 401:
            exc.headers = {
                **(exc.headers or {}),
                "set-cookie": clear_session_cookie_header(auth.settings),
            }
        raise
    request.state.user_id = user.id
    return user


async def _signed_in(auth: AuthState, db: AsyncSession, value: str) -> User:
    id_hash = hash_cookie(value)
    now = auth.db_now()
    session = await auth_store.get_auth_session(db, id_hash, now=now)
    if session is None:
        raise _unauthorized()
    user = await auth_store.get_user(db, session.user_id)
    if user is None:
        raise _unauthorized()
    if user.github_id is not None and user.google_sub is None:
        await github_token(auth, db, user)
    if session.needs_touch:
        await auth_store.touch_auth_session(db, id_hash, now=now)
    return user


CurrentUser = Annotated[User, Depends(current_user)]
