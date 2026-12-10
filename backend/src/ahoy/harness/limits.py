"""Per-user quotas (SPEC -> Limits; T28, Phase 6 decisions P1, P2).

- `quota_exceeded`: the user's `steps` rows (`steered_by`) created since 00:00 UTC (DB clock)
  reach `USER_MAX_DAILY_STEPS`. Session creation needs at least 2 steps left (its Intake and
  its Overview count like any step). Purging sessions drops their rows (P2). Each session
  that is not failed reserves 1 step for a missing Intake step and 1 for a missing Overview
  step (no step of that wedge in any status; none for the Intake once an Overview exists),
  so creates and steers made before those rows exist cannot pass the cap.
- `running_limit` (P1): the user's running steps plus their queued *captain* steps (any wedge
  but `intake` and `overview`) reach `USER_MAX_RUNNING_STEPS`. Queued Intake and Overview
  steps never count, and neither is ever refused for it: they wait `queued` until the owner
  has fewer running steps (the runner's queue).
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
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.config import Settings
from ahoy.store.models import SessionRow, StepRow

QuotaReason = Literal["quota_exceeded", "running_limit", "session_limit"]
QuotaCheck = Callable[[AsyncSession], Awaitable[None]]

# Steps a new session needs left today: its Intake and its Overview.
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


# The steps that start without a steer (SPEC -> Steps and wedges): never refused for the
# running limit, and queued ones never count toward it (P1).
UNSTEERED_WEDGES: Final = ("intake", "overview")


async def reserved_steps(db: AsyncSession, user_id: UUID) -> int:
    """Each of the user's sessions that is not failed holds 1 step of today's quota while it
    has no Overview step (any status), and 1 more while it has no Intake step either (any
    status; a session with an Overview needs no Intake: pre-v6 data). A step in error stops
    reserving: retries are quota-checked by their routes (T49)."""

    def none_of(wedge: str) -> Any:
        return (
            ~select(StepRow.id)
            .where(StepRow.session_id == SessionRow.id, StepRow.wedge == wedge)
            .exists()
        )

    no_overview = none_of("overview")
    missing_intake = case((none_of("intake") & no_overview, 1), else_=0)
    missing_overview = case((no_overview, 1), else_=0)
    stmt = (
        select(func.coalesce(func.sum(missing_intake + missing_overview), 0))
        .select_from(SessionRow)
        .where(SessionRow.owner_id == user_id, SessionRow.status != "failed")
    )
    return int((await db.execute(stmt)).scalar_one())


async def used_today(db: AsyncSession, user_id: UUID) -> int:
    """Today's steps plus the Intake and Overview steps reserved by sessions still without."""
    return await daily_steps(db, user_id) + await reserved_steps(db, user_id)


async def running_steps(db: AsyncSession, user_id: UUID) -> int:
    """Running steps plus queued captain steps of the user (P1)."""
    stmt = select(func.count()).where(
        StepRow.steered_by == user_id,
        or_(
            StepRow.status == "running",
            # A captain step is any wedge but Intake and Overview: a queued one counts.
            (StepRow.status == "queued") & StepRow.wedge.not_in(UNSTEERED_WEDGES),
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
