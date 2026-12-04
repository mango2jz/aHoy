"""Per-user quotas (SPEC -> Limits; T28, Phase 6 decisions P1, P2).

- `quota_exceeded`: the user's `steps` rows (`steered_by`) created since 00:00 UTC (DB clock)
  reach `USER_MAX_DAILY_STEPS`. Session creation needs at least 2 steps left (the Overview
  and the Intake count like any step). Purging sessions drops their rows (P2). A session
  that is not failed and has no Overview step yet counts as 1 step used today, so creates
  and steers made before its Overview row exists cannot pass the cap.
- `running_limit` (P1): the user's running steps plus their queued *captain* steps reach
  `USER_MAX_RUNNING_STEPS`. Queued Overview steps never count, and an Overview is never
  refused for it.
- `session_limit`: the user owns `USER_MAX_SESSIONS` sessions.

The `*_check` callables run inside the store's insert transaction, after it took the user's
advisory lock (`store.repo.create_step` / `create_session` with `quota_check`), so two
concurrent requests cannot both pass on the same count. They never commit. The `check_*`
functions run the same check on their own (an early answer before slow work) and end their
read transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.config import Settings
from ahoy.store.models import SessionRow, StepRow

QuotaReason = Literal["quota_exceeded", "running_limit", "session_limit"]
QuotaCheck = Callable[[AsyncSession], Awaitable[None]]

# Steps a new session needs left today: its Overview (and, from v6, its Intake).
SESSION_CREATE_STEPS: Final = 2


@dataclass(frozen=True)
class Limits:
    max_concurrent_steps: int = 8
    user_max_running_steps: int = 2
    user_max_daily_steps: int = 200
    user_max_sessions: int = 50

    @classmethod
    def from_settings(cls, settings: Settings) -> Limits:
        return cls(
            max_concurrent_steps=settings.max_concurrent_steps,
            user_max_running_steps=settings.user_max_running_steps,
            user_max_daily_steps=settings.user_max_daily_steps,
            user_max_sessions=settings.user_max_sessions,
        )


class QuotaError(Exception):
    """Over a quota: the API answers 429 with `detail = {reason, message}`."""

    def __init__(self, reason: QuotaReason, message: str) -> None:
        super().__init__(message)
        self.reason: QuotaReason = reason
        self.message = message

    def detail(self) -> dict[str, str]:
        return {"reason": self.reason, "message": self.message}


class Quota(BaseModel):
    """The user's quota as `/api/me` reports it."""

    steps_left_today: int
    running_steps: int  # running steps + queued captain steps (what P1 counts)
    max_running_steps: int
    sessions: int
    max_sessions: int


# --- counts (no commit: they may run inside the caller's transaction) ------------------


async def daily_steps(db: AsyncSession, user_id: UUID) -> int:
    today = func.date_trunc("day", func.now(), "UTC")  # 00:00 UTC today, by the DB clock
    stmt = select(func.count()).where(StepRow.steered_by == user_id, StepRow.created_at >= today)
    return int((await db.execute(stmt)).scalar_one())


async def reserved_steps(db: AsyncSession, user_id: UUID) -> int:
    """The user's sessions not failed that have no Overview step yet (preparing, or ready
    before its insert): each holds 1 step of today's quota for its Overview."""
    overview = select(StepRow.id).where(
        StepRow.session_id == SessionRow.id, StepRow.parent_node_id.is_(None)
    )
    stmt = (
        select(func.count())
        .select_from(SessionRow)
        .where(SessionRow.owner_id == user_id, SessionRow.status != "failed", ~overview.exists())
    )
    return int((await db.execute(stmt)).scalar_one())


async def used_today(db: AsyncSession, user_id: UUID) -> int:
    """Today's steps plus the Overview steps reserved by sessions still without one."""
    return await daily_steps(db, user_id) + await reserved_steps(db, user_id)


async def running_steps(db: AsyncSession, user_id: UUID) -> int:
    """Running steps plus queued captain steps of the user (P1)."""
    stmt = select(func.count()).where(
        StepRow.steered_by == user_id,
        or_(
            StepRow.status == "running",
            # A captain's step steers from a node; the Overview hangs off the root (no
            # parent node), whatever its wedge, so a steer cannot pass as one.
            (StepRow.status == "queued") & StepRow.parent_node_id.is_not(None),
        ),
    )
    return int((await db.execute(stmt)).scalar_one())


async def owned_sessions(db: AsyncSession, user_id: UUID) -> int:
    stmt = select(func.count()).select_from(SessionRow).where(SessionRow.owner_id == user_id)
    return int((await db.execute(stmt)).scalar_one())


# --- checks ------------------------------------------------------------------------------


def steer_check(limits: Limits, user_id: UUID) -> QuotaCheck:
    """A captain steer: the daily quota, then the running limit."""

    async def check(db: AsyncSession) -> None:
        if await used_today(db, user_id) >= limits.user_max_daily_steps:
            raise QuotaError(
                "quota_exceeded",
                f"You have used all {limits.user_max_daily_steps} steps for today. "
                "The count resets at 00:00 UTC.",
            )
        if await running_steps(db, user_id) >= limits.user_max_running_steps:
            raise QuotaError(
                "running_limit",
                f"You already have {limits.user_max_running_steps} steps running. "
                "Steer again when one has finished.",
            )

    return check


def create_session_check(limits: Limits, user_id: UUID) -> QuotaCheck:
    """A new session: the session limit, then at least 2 steps left today."""

    async def check(db: AsyncSession) -> None:
        if await owned_sessions(db, user_id) >= limits.user_max_sessions:
            raise QuotaError(
                "session_limit",
                f"You have {limits.user_max_sessions} sessions, the most allowed. "
                "Delete one to start another.",
            )
        left = limits.user_max_daily_steps - await used_today(db, user_id)
        if left < SESSION_CREATE_STEPS:
            raise QuotaError(
                "quota_exceeded",
                f"A new session needs {SESSION_CREATE_STEPS} steps left today. "
                "The count resets at 00:00 UTC.",
            )

    return check


async def _alone(db: AsyncSession, check: QuotaCheck) -> None:
    """Run `check` and end its read transaction (commit on success, rollback on refusal)."""
    try:
        await check(db)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise


async def check_steer(db: AsyncSession, user_id: UUID, limits: Limits) -> None:
    await _alone(db, steer_check(limits, user_id))


async def check_create_session(db: AsyncSession, user_id: UUID, limits: Limits) -> None:
    await _alone(db, create_session_check(limits, user_id))


async def quota(db: AsyncSession, user_id: UUID, limits: Limits) -> Quota:
    try:
        used = await used_today(db, user_id)
        running = await running_steps(db, user_id)
        sessions = await owned_sessions(db, user_id)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return Quota(
        steps_left_today=max(0, limits.user_max_daily_steps - used),
        running_steps=running,
        max_running_steps=limits.user_max_running_steps,
        sessions=sessions,
        max_sessions=limits.user_max_sessions,
    )
