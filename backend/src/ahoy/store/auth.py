"""Store functions for users, GitHub user tokens and login sessions (SPEC -> Authentication).

Same conventions as store/repo.py: every call commits (reads too) and rolls back on error,
and timestamps come from the database clock (`clock_timestamp()`). Calls that compare
against "now" take an optional `now`; tests pass one to control time, the app passes None
unless a clock override is installed.

Tokens are stored only AES-256-GCM encrypted with `<user id>:<field>` as associated data; login
sessions are stored only as the SHA-256 of the cookie value.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, SecretStr
from sqlalchemy import DateTime, delete, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.auth import crypto
from ahoy.github.user_client import GitHubUserInfo, UserTokens
from ahoy.harness.schemas import User, UserSettings
from ahoy.store.models import SHA256_BYTES, AuthSessionRow, GitHubTokensRow, UserRow
from ahoy.store.repo import UNIQUE_VIOLATION, _read, _sqlstate, _write

IDLE_TIMEOUT = timedelta(days=7)
ABSOLUTE_LIFETIME = timedelta(days=30)
# last_seen_at is rewritten at most this often, so most requests do not write.
TOUCH_INTERVAL = timedelta(minutes=1)
USER_AGENT_MAX = 512


class AuthSession(BaseModel):
    user_id: UUID
    created_at: AwareDatetime
    last_seen_at: AwareDatetime
    user_agent: str
    checked_at: AwareDatetime  # the "now" of the read that returned this

    @property
    def expired(self) -> bool:
        return (
            self.last_seen_at <= self.checked_at - IDLE_TIMEOUT
            or self.created_at <= self.checked_at - ABSOLUTE_LIFETIME
        )

    @property
    def needs_touch(self) -> bool:
        return self.checked_at - self.last_seen_at >= TOUCH_INTERVAL


class StoredTokens(BaseModel):
    """Decrypted tokens, in memory only."""

    access_token: SecretStr
    access_expires_at: AwareDatetime
    refresh_token: SecretStr
    refresh_expires_at: AwareDatetime
    refresh_token_nonce: bytes


class LinkConflict(Exception):
    """The requested identity slot is already linked on this account."""


class AccountInUse(Exception):
    """The requested identity is already linked to another account."""


class TokenCryptoError(crypto.CryptoError):
    """A token row failed decryption, retaining its version for safe cleanup."""

    def __init__(self, refresh_token_nonce: bytes) -> None:
        super().__init__("token decryption failed")
        self.refresh_token_nonce = refresh_token_nonce


def _now(now: datetime | None) -> Any:
    if now is None:
        return func.clock_timestamp(type_=DateTime(timezone=True))
    return literal(now, DateTime(timezone=True))


def _check_hash(id_hash: bytes) -> None:
    if len(id_hash) != SHA256_BYTES:
        raise ValueError(f"id_hash must be {SHA256_BYTES} bytes")


# --- users ---------------------------------------------------------------------------


async def upsert_user(db: AsyncSession, info: GitHubUserInfo, *, default_model: str) -> User:
    """Insert or update the user keyed by the numeric GitHub id (logins can be renamed).

    A new user gets default settings with `default_model`; an existing one keeps its
    settings and only has login and avatar refreshed.
    """
    avatar = info.avatar_url or ""
    settings = UserSettings(model=default_model).model_dump(mode="json")
    stmt = (
        pg_insert(UserRow)
        .values(
            github_id=info.id,
            github_login=info.login,
            avatar_url=avatar,
            settings=settings,
            created_at=func.clock_timestamp(),
        )
        .on_conflict_do_update(
            index_elements=[UserRow.github_id],
            set_={"github_login": info.login, "avatar_url": avatar},
        )
        .returning(*UserRow.__table__.c)
    )

    async def work() -> User:
        return User.model_validate(dict((await db.execute(stmt)).one()._mapping))

    return await _write(db, work)


async def get_user(db: AsyncSession, user_id: UUID) -> User | None:
    async def work() -> User | None:
        row = (
            await db.execute(select(*UserRow.__table__.c).where(UserRow.id == user_id))
        ).one_or_none()
        return None if row is None else User.model_validate(dict(row._mapping))

    return await _read(db, work)


async def get_user_by_github_id(db: AsyncSession, github_id: int) -> User | None:
    async def work() -> User | None:
        return await user_by_github_id(db, github_id)

    return await _read(db, work)


async def user_by_github_id(db: AsyncSession, github_id: int) -> User | None:
    """The user with this numeric GitHub id. No commit: for use inside a caller's transaction."""
    row = (
        await db.execute(select(*UserRow.__table__.c).where(UserRow.github_id == github_id))
    ).one_or_none()
    return None if row is None else User.model_validate(dict(row._mapping))


async def upsert_google_user(db: AsyncSession, sub: str, email: str, *, default_model: str) -> User:
    """Insert a Google-only user or refresh the email on its stable subject key."""
    settings = UserSettings(model=default_model).model_dump(mode="json")
    stmt = (
        pg_insert(UserRow)
        .values(
            google_sub=sub,
            google_email=email,
            avatar_url=None,
            settings=settings,
            created_at=func.clock_timestamp(),
        )
        .on_conflict_do_update(index_elements=[UserRow.google_sub], set_={"google_email": email})
        .returning(*UserRow.__table__.c)
    )

    async def work() -> User:
        return User.model_validate(dict((await db.execute(stmt)).one()._mapping))

    return await _write(db, work)


async def user_by_google_sub(db: AsyncSession, sub: str) -> User | None:
    """The user with this Google subject. No commit: for use inside a caller's transaction."""
    row = (
        await db.execute(select(*UserRow.__table__.c).where(UserRow.google_sub == sub))
    ).one_or_none()
    return None if row is None else User.model_validate(dict(row._mapping))


async def link_identity(
    db: AsyncSession,
    user_id: UUID,
    provider: str,
    subject: str,
    login_or_email: str,
    avatar: str | None,
) -> None:
    """Fill one empty identity slot without committing the caller's transaction."""
    if provider == "github":
        values = {
            "github_id": int(subject),
            "github_login": login_or_email,
            "avatar_url": avatar or "",
        }
        identity_filter = UserRow.github_id.is_(None)
    elif provider == "google":
        values = {"google_sub": subject, "google_email": login_or_email}
        identity_filter = UserRow.google_sub.is_(None)
    else:
        raise ValueError(f"unsupported identity provider: {provider}")

    async with db.begin_nested():
        try:
            linked_id = (
                await db.execute(
                    update(UserRow)
                    .where(UserRow.id == user_id, identity_filter)
                    .values(**values)
                    .returning(UserRow.id)
                )
            ).scalar_one_or_none()
        except IntegrityError as exc:
            if _sqlstate(exc) == UNIQUE_VIOLATION:
                raise AccountInUse("identity is already linked to an account") from exc
            raise
        if linked_id is None:
            raise LinkConflict("identity slot is already linked")


# --- GitHub user tokens --------------------------------------------------------------


def _encrypted_token_values(key: SecretStr, user_id: UUID, tokens: UserTokens) -> dict[str, Any]:
    if tokens.refresh_token is None or tokens.expires_at is None:
        raise ValueError("GitHub user tokens must expire and come with a refresh token")
    if tokens.refresh_token_expires_at is None:
        raise ValueError("GitHub refresh token has no expiry")
    access_enc, access_nonce = crypto.encrypt(
        key, tokens.access_token.get_secret_value(), crypto.token_aad(user_id, "access")
    )
    refresh_enc, refresh_nonce = crypto.encrypt(
        key, tokens.refresh_token.get_secret_value(), crypto.token_aad(user_id, "refresh")
    )
    return {
        "access_token_enc": access_enc,
        "access_token_nonce": access_nonce,
        "access_expires_at": tokens.expires_at,
        "refresh_token_enc": refresh_enc,
        "refresh_token_nonce": refresh_nonce,
        "refresh_expires_at": tokens.refresh_token_expires_at,
    }


async def save_tokens_rows(
    db: AsyncSession, key: SecretStr, user_id: UUID, tokens: UserTokens
) -> None:
    """Encrypt and upsert tokens without committing the caller's transaction."""
    values = _encrypted_token_values(key, user_id, tokens)
    stmt = pg_insert(GitHubTokensRow).values(user_id=user_id, **values)
    stmt = stmt.on_conflict_do_update(index_elements=[GitHubTokensRow.user_id], set_=values)

    await db.execute(stmt)


async def save_tokens(
    db: AsyncSession,
    key: SecretStr,
    user_id: UUID,
    tokens: UserTokens,
    *,
    old_nonce: bytes | None = None,
) -> bool:
    """Upsert a new pair, or compare-and-swap a refreshed pair."""
    if old_nonce is not None:
        return await refresh_tokens_if_nonce(db, key, user_id, old_nonce, tokens)

    async def work() -> None:
        await save_tokens_rows(db, key, user_id, tokens)

    await _write(db, work)
    return True


async def get_tokens(db: AsyncSession, key: SecretStr, user_id: UUID) -> StoredTokens | None:
    """The user's decrypted tokens, or None. Raises CryptoError if they do not decrypt."""

    async def work() -> Any:
        return (
            await db.execute(
                select(GitHubTokensRow.__table__).where(GitHubTokensRow.user_id == user_id)
            )
        ).one_or_none()

    row = await _read(db, work)
    if row is None:
        return None
    try:
        return StoredTokens(
            access_token=crypto.decrypt(
                key,
                row.access_token_enc,
                row.access_token_nonce,
                crypto.token_aad(user_id, "access"),
            ),
            access_expires_at=row.access_expires_at,
            refresh_token=crypto.decrypt(
                key,
                row.refresh_token_enc,
                row.refresh_token_nonce,
                crypto.token_aad(user_id, "refresh"),
            ),
            refresh_expires_at=row.refresh_expires_at,
            refresh_token_nonce=row.refresh_token_nonce,
        )
    except crypto.CryptoError as exc:
        # Preserve the nonce from the exact row read, so cleanup cannot delete a newer save.
        raise TokenCryptoError(row.refresh_token_nonce) from exc


async def delete_tokens_if_nonce(db: AsyncSession, user_id: UUID, nonce: bytes) -> None:
    """Delete only the token version observed by the caller."""

    async def work() -> None:
        await db.execute(
            delete(GitHubTokensRow).where(
                GitHubTokensRow.user_id == user_id,
                GitHubTokensRow.refresh_token_nonce == nonce,
            )
        )

    await _write(db, work)


async def refresh_tokens_if_nonce(
    db: AsyncSession,
    key: SecretStr,
    user_id: UUID,
    old_nonce: bytes,
    tokens: UserTokens,
) -> bool:
    """Replace a token row only if it still has the nonce read before refresh."""
    values = _encrypted_token_values(key, user_id, tokens)

    async def work() -> bool:
        updated_id = (
            await db.execute(
                update(GitHubTokensRow)
                .where(
                    GitHubTokensRow.user_id == user_id,
                    GitHubTokensRow.refresh_token_nonce == old_nonce,
                )
                .values(**values)
                .returning(GitHubTokensRow.user_id)
            )
        ).scalar_one_or_none()
        return updated_id is not None

    return await _write(db, work)


async def end_if_github_only(
    db: AsyncSession,
    user_id: UUID,
    *,
    end_sessions: bool = True,
) -> bool:
    """Delete unusable tokens and optionally end sessions for a fresh GitHub-only identity."""

    async def work() -> bool:
        google_sub = (
            await db.execute(
                select(UserRow.google_sub).where(UserRow.id == user_id).with_for_update()
            )
        ).scalar_one_or_none()
        if google_sub is not None or not end_sessions:
            return False
        await db.execute(delete(AuthSessionRow).where(AuthSessionRow.user_id == user_id))
        return True

    return await _write(db, work)


# --- login sessions ------------------------------------------------------------------


async def create_auth_session(
    db: AsyncSession,
    id_hash: bytes,
    user_id: UUID,
    *,
    user_agent: str = "",
    now: datetime | None = None,
) -> AuthSession:
    _check_hash(id_hash)
    at = _now(now)
    stmt = (
        pg_insert(AuthSessionRow)
        .values(
            id_hash=id_hash,
            user_id=user_id,
            created_at=at,
            last_seen_at=at,
            user_agent=user_agent[:USER_AGENT_MAX],
        )
        .returning(*AuthSessionRow.__table__.c, AuthSessionRow.created_at.label("checked_at"))
    )

    async def work() -> AuthSession:
        return AuthSession.model_validate(dict((await db.execute(stmt)).one()._mapping))

    return await _write(db, work)


async def get_auth_session(
    db: AsyncSession, id_hash: bytes, *, now: datetime | None = None
) -> AuthSession | None:
    """The live session for `id_hash`, or None. One SELECT; only a row found expired (idle
    7 d or older than 30 d) is deleted. `checked_at` is the "now" the check used."""
    _check_hash(id_hash)
    stmt = select(*AuthSessionRow.__table__.c, _now(now).label("checked_at")).where(
        AuthSessionRow.id_hash == id_hash
    )
    row = await _read(db, lambda: _one_or_none(db, stmt))
    if row is None:
        return None
    session = AuthSession.model_validate(dict(row._mapping))
    if not session.expired:
        return session

    async def work() -> None:
        await db.execute(delete(AuthSessionRow).where(AuthSessionRow.id_hash == id_hash))

    await _write(db, work)
    return None


async def _one_or_none(db: AsyncSession, stmt: Any) -> Any:
    return (await db.execute(stmt)).one_or_none()


async def touch_auth_session(
    db: AsyncSession, id_hash: bytes, *, now: datetime | None = None
) -> None:
    """Set last_seen_at to now. Callers touch only when `AuthSession.needs_touch`."""
    _check_hash(id_hash)
    stmt = update(AuthSessionRow).where(AuthSessionRow.id_hash == id_hash)
    stmt = stmt.values(last_seen_at=_now(now))

    async def work() -> None:
        await db.execute(stmt)

    await _write(db, work)


async def delete_auth_session(db: AsyncSession, id_hash: bytes) -> None:
    _check_hash(id_hash)

    async def work() -> None:
        await db.execute(delete(AuthSessionRow).where(AuthSessionRow.id_hash == id_hash))

    await _write(db, work)


async def delete_user_auth(db: AsyncSession, user_id: UUID) -> None:
    """Sign the user out everywhere: delete their tokens and every login session."""
    await _write(db, lambda: delete_user_auth_rows(db, user_id))


async def delete_user_auth_rows(db: AsyncSession, user_id: UUID) -> None:
    """`delete_user_auth` without the commit: for use inside a caller's transaction."""
    await db.execute(delete(AuthSessionRow).where(AuthSessionRow.user_id == user_id))
    await db.execute(delete(GitHubTokensRow).where(GitHubTokensRow.user_id == user_id))


async def delete_user(db: AsyncSession, user_id: UUID) -> None:
    """Delete the user's login sessions, tokens and the users row (with its settings) in one
    transaction. Their sessions must be purged first (`repo.purge`): no key into sessions
    or steps cascades, so a user who still owns a session cannot be deleted."""

    async def work() -> None:
        await delete_user_auth_rows(db, user_id)
        await db.execute(delete(UserRow).where(UserRow.id == user_id))

    await _write(db, work)


async def set_user_settings(db: AsyncSession, user_id: UUID, new: UserSettings) -> None:
    """Replace the user's settings (column-level UPDATE grant on `users.settings`)."""
    stmt = update(UserRow).where(UserRow.id == user_id).values(settings=new.model_dump(mode="json"))

    async def work() -> None:
        await db.execute(stmt)

    await _write(db, work)


async def ack_private_repo_notice(db: AsyncSession, user_id: UUID) -> None:
    """Record that the user acknowledged the private-repo notice (DB clock). Idempotent:
    the first acknowledgement's time is kept."""
    stmt = (
        update(UserRow)
        .where(UserRow.id == user_id, UserRow.private_repo_notice_ack_at.is_(None))
        .values(private_repo_notice_ack_at=func.clock_timestamp())
    )

    async def work() -> None:
        await db.execute(stmt)

    await _write(db, work)
