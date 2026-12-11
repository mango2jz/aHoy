from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.store.auth import delete_user_auth_rows
from ahoy.store.models import GitHubTokensRow, UserRow, WebhookDeliveryRow
from ahoy.store.repo import _write


async def _claim(db: AsyncSession, delivery_id: str) -> bool:
    stmt = (
        pg_insert(WebhookDeliveryRow)
        .values(delivery_id=delivery_id, received_at=func.clock_timestamp())
        .on_conflict_do_nothing(index_elements=[WebhookDeliveryRow.delivery_id])
        .returning(WebhookDeliveryRow.delivery_id)
    )
    return (await db.execute(stmt)).first() is not None


async def record_delivery(db: AsyncSession, delivery_id: str) -> bool:
    return await _write(db, lambda: _claim(db, delivery_id))


@dataclass(frozen=True)
class Revocation:
    new: bool
    user_id: UUID | None


async def record_revocation(db: AsyncSession, delivery_id: str, github_id: int) -> Revocation:

    async def work() -> Revocation:
        if not await _claim(db, delivery_id):
            return Revocation(new=False, user_id=None)
        user = (
            await db.execute(
                select(UserRow.id, UserRow.google_sub)
                .where(UserRow.github_id == github_id)
                .with_for_update()
            )
        ).one_or_none()
        if user is None:
            return Revocation(new=True, user_id=None)
        user_id, google_sub = user
        if google_sub is None:
            await delete_user_auth_rows(db, user_id)
        else:
            await db.execute(delete(GitHubTokensRow).where(GitHubTokensRow.user_id == user_id))
        return Revocation(new=True, user_id=user_id)

    return await _write(db, work)
