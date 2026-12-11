import asyncio
import itertools
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.auth.deps import github_token
from ahoy.auth.sessions import AuthState, get_auth
from ahoy.github.app_client import GitHubApp
from ahoy.github.http import GitHubError
from ahoy.github.user_client import GitHubUser
from ahoy.harness.schemas import Session, User
from ahoy.store import repo

ACCESS_TTL = timedelta(seconds=300)
MAX_ENTRIES = 10_000

AccessKey = tuple[UUID, int, int]
"""(user_id, repo_id, installation_id)"""


class Action(StrEnum):
    VIEW = "view"
    READ_FILES = "read_files"
    SUBSCRIBE = "subscribe"
    STEER = "steer"
    ALLOW_BLOCKED = "allow_blocked"
    TOGGLE_SHARE = "toggle_share"
    DELETE = "delete"


OWNER_ONLY = frozenset({Action.STEER, Action.ALLOW_BLOCKED, Action.TOGGLE_SHARE, Action.DELETE})


@dataclass(frozen=True)
class _Entry:
    allowed: bool
    expires_at: datetime


class AccessCache:
    def __init__(
        self,
        user_client: GitHubUser,
        app_client: GitHubApp,
        *,
        clock: Callable[[], datetime],
        ttl: timedelta = ACCESS_TTL,
        max_entries: int = MAX_ENTRIES,
    ) -> None:
        self._user = user_client
        self._app = app_client
        self._clock = clock
        self._ttl = ttl
        self._max = max_entries
        self._entries: dict[AccessKey, _Entry] = {}
        self._inflight: dict[AccessKey, asyncio.Future[bool]] = {}
        self._seq = itertools.count()
        self._pending: dict[AccessKey, int] = {}
        self._stamp: dict[AccessKey, int] = {}
        self._user_invalidation_callbacks: list[Callable[[UUID], None]] = []

    def register_user_invalidation(self, callback: Callable[[UUID], None]) -> None:
        if callback not in self._user_invalidation_callbacks:
            self._user_invalidation_callbacks.append(callback)

    def __len__(self) -> int:
        return len(self._entries)

    def cached(self, key: AccessKey) -> bool | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires_at <= self._clock():
            del self._entries[key]
            return None
        return entry.allowed

    async def check(self, key: AccessKey, token: SecretStr, *, fresh: bool = False) -> bool:
        if fresh:
            seq = self._begin(key)
            try:
                return await self._ask_and_store(key, token, seq)
            finally:
                self._end(key)
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(self._ask_and_store(key, token, self._begin(key)))
            self._inflight[key] = task
            task.add_done_callback(partial(self._done, key))
        return await asyncio.shield(task)

    def _begin(self, key: AccessKey) -> int:
        self._pending[key] = self._pending.get(key, 0) + 1
        return next(self._seq)

    def _end(self, key: AccessKey) -> None:
        left = self._pending[key] - 1
        if left:
            self._pending[key] = left
        else:
            del self._pending[key]
            self._stamp.pop(key, None)

    def _done(self, key: AccessKey, task: asyncio.Future[bool]) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        self._end(key)
        with suppress(asyncio.CancelledError):
            task.exception()

    async def _ask_and_store(self, key: AccessKey, token: SecretStr, seq: int) -> bool:
        _user_id, repo_id, installation_id = key
        allowed = await self._user.can_read_repo(token, repo_id) and await self._app.can_mint_for(
            installation_id, repo_id
        )
        if seq > self._stamp.get(key, -1):
            self._stamp[key] = seq
            self._store(key, allowed)
        return allowed

    def _store(self, key: AccessKey, allowed: bool) -> None:
        self._entries.pop(key, None)
        self._entries[key] = _Entry(allowed, self._clock() + self._ttl)
        while len(self._entries) > self._max:
            del self._entries[next(iter(self._entries))]

    def _drop(self, match: Callable[[AccessKey], bool]) -> None:
        for key in [k for k in self._entries if match(k)]:
            del self._entries[key]
        for key in [k for k in self._inflight if match(k)]:
            del self._inflight[key]
        stamp = next(self._seq)
        for key in self._pending:
            if match(key):
                self._stamp[key] = stamp

    def invalidate(self, repo_id: int) -> None:
        self._drop(lambda key: key[1] == repo_id)

    def invalidate_user(self, user_id: UUID) -> None:
        self._drop(lambda key: key[0] == user_id)
        for callback in self._user_invalidation_callbacks:
            callback(user_id)

    def invalidate_installation(self, installation_id: int) -> None:
        self._drop(lambda key: key[2] == installation_id)


def _not_found() -> HTTPException:
    return HTTPException(404, "not found")


def access_cache(auth: AuthState) -> AccessCache:
    if auth.access is None:
        raise HTTPException(503, "authorization is not configured")
    return auth.access


async def has_repo_access(
    auth: AuthState, db: AsyncSession, user: User, session: Session, *, fresh: bool = False
) -> bool:
    if session.source_kind != "github_repo":
        return session.owner_id == user.id
    pin = session.repo_pin()
    return await check_repo_access(auth, db, user, pin.repo_id, pin.installation_id, fresh=fresh)


async def check_repo_access(
    auth: AuthState,
    db: AsyncSession,
    user: User,
    repo_id: int,
    installation_id: int,
    *,
    fresh: bool = False,
) -> bool:
    cache = access_cache(auth)
    key: AccessKey = (user.id, repo_id, installation_id)
    if not fresh:
        hit = cache.cached(key)
        if hit is not None:
            return hit
    token = await github_token(auth, db, user)
    if token is None:
        return False
    try:
        return await cache.check(key, token, fresh=fresh)
    except GitHubError:
        raise HTTPException(503, "GitHub is unavailable, try again") from None


async def authorize(
    auth: AuthState,
    db: AsyncSession,
    user: User,
    session: Session,
    action: Action,
    *,
    fresh: bool = False,
) -> None:
    owner = session.owner_id == user.id
    if session.source_kind != "github_repo":
        if not owner:
            raise _not_found()
        if action is Action.ALLOW_BLOCKED:
            raise HTTPException(422, {"reason": "not_supported_for_documents"})
        return
    if owner and action is Action.DELETE:
        return
    if not owner and not session.shared:
        raise _not_found()
    if not await has_repo_access(auth, db, user, session, fresh=fresh):
        raise _not_found()
    if not owner and action in OWNER_ONLY:
        raise HTTPException(403, "only the session owner can do this")


async def load_session(
    request_or_auth: Request | AuthState,
    db: AsyncSession,
    user: User,
    session_id: UUID,
    action: Action,
    *,
    fresh: bool = False,
) -> Session:
    auth = request_or_auth if isinstance(request_or_auth, AuthState) else get_auth(request_or_auth)
    session = await repo.get_session(db, session_id)
    if session is None:
        raise _not_found()
    await authorize(auth, db, user, session, action, fresh=fresh)
    return session
