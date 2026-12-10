"""Intake submission and the dedicated Intake and Overview retry routes."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.epistemic.claims import AddedClaim, IntakeMark, Mark, OverviewStepSpec
from ahoy.harness.limits import QuotaCheck, QuotaError, used_today
from ahoy.harness.runner import (
    INTAKE_INSTRUCTION,
    OVERVIEW_WEDGE,
    StepRunner,
    overview_instruction,
    step_mode,
)
from ahoy.harness.schemas import INTAKE_WEDGE, Step
from ahoy.store import repo
from ahoy.store.models import SessionRow, StepRow
from ahoy.store.repo import (
    IntakeConflictError,
    IntakeValidationError,
    NotFoundError,
    StoreError,
)

router = APIRouter(prefix="/api")


class IntakeMarkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_id: UUID
    mark: Mark


class AddedClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=300)
    mark: Mark


class IntakeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marks: list[IntakeMarkIn] = Field(default_factory=list)
    added: list[AddedClaimIn] = Field(default_factory=list, max_length=10)
    goal: str | None = Field(default=None, max_length=300)


EMPTY_INTAKE = IntakeIn()


class IntakeStepOut(BaseModel):
    step_id: UUID


def _runner(request: Request) -> StepRunner:
    runner: StepRunner = request.app.state.runner
    return runner


def _step_out(step: Step) -> IntakeStepOut:
    return IntakeStepOut(step_id=step.id)


def _daily_quota(
    runner: StepRunner, user_id: UUID, *, session_id: UUID | None = None
) -> QuotaCheck:
    async def check(db: AsyncSession) -> None:
        used = await used_today(db, user_id)
        if session_id is not None:
            has_overview = await db.scalar(
                select(StepRow.id)
                .where(StepRow.session_id == session_id, StepRow.wedge == OVERVIEW_WEDGE)
                .limit(1)
            )
            if has_overview is None:
                used -= 1
        if used >= runner.limits.user_max_daily_steps:
            raise QuotaError(
                "quota_exceeded",
                f"You have used all {runner.limits.user_max_daily_steps} steps for today. "
                "The count resets at 00:00 UTC.",
            )

    return check


def _retry_target(steps: list[Step], wedge: str) -> Step | None:
    matching = [step for step in steps if step.wedge == wedge]
    return matching[-1] if matching else None


def _retry_state_check(session_id: UUID, wedge: str, target: Step | None) -> QuotaCheck:
    async def check(db: AsyncSession) -> None:
        rows = (
            await db.execute(
                select(StepRow.id, StepRow.status)
                .where(StepRow.session_id == session_id, StepRow.wedge == wedge)
                .order_by(StepRow.created_at, StepRow.id)
            )
        ).all()
        if any(row.status in ("queued", "running", "done") for row in rows):
            raise StoreError(f"{wedge} is not retryable")
        # A competing retry can fail before this transaction acquires the session lock.
        if (
            target is None
            or not rows
            or rows[-1].id != target.id
            or rows[-1].status not in ("error", "interrupted")
        ):
            raise StoreError(f"{wedge} retry target changed")

    return check


@router.post("/sessions/{id}/intake", status_code=201)
async def submit(
    id: UUID,
    request: Request,
    user: CurrentUser,
    db: DB,
    body: IntakeIn = EMPTY_INTAKE,
) -> IntakeStepOut:
    session = await load_session(request, db, user, id, Action.STEER)
    if session.status != "ready":
        raise HTTPException(409, {"reason": "session_not_ready"})
    runner = _runner(request)
    check = _daily_quota(runner, user.id, session_id=session.id)
    try:
        step = await repo.submit_intake(
            db,
            session_id=session.id,
            owner_id=user.id,
            marks=[IntakeMark(mark.claim_id, mark.mark) for mark in body.marks],
            added=[AddedClaim(claim.text, claim.mark) for claim in body.added],
            goal=body.goal,
            overview=OverviewStepSpec(
                overview_instruction(session.source_kind),
                step_mode(session, user),
                runner.provider_name,
                user.settings.model,
            ),
            quota_check=check,
        )
    except QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    except IntakeConflictError as exc:
        raise HTTPException(409, {"reason": "intake_conflict"}) from exc
    except IntakeValidationError as exc:
        raise HTTPException(422, {"reason": "invalid_intake"}) from exc
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    except StoreError as exc:
        raise HTTPException(409, {"reason": "intake_conflict"}) from exc
    try:
        await runner.submit_existing(db, step.id)
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    return _step_out(step)


@router.post("/sessions/{id}/intake/retry", status_code=201)
async def retry_intake(id: UUID, request: Request, user: CurrentUser, db: DB) -> IntakeStepOut:
    session = await load_session(request, db, user, id, Action.STEER)
    runner = _runner(request)
    check = _daily_quota(runner, user.id)
    target = _retry_target(await repo.session_steps(db, session.id), INTAKE_WEDGE)
    state_check = _retry_state_check(session.id, INTAKE_WEDGE, target)

    async def quota_and_state(db: AsyncSession) -> None:
        await check(db)
        await state_check(db)

    try:
        step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=None,
            steered_by=user.id,
            wedge=INTAKE_WEDGE,
            instruction=INTAKE_INSTRUCTION,
            mode=step_mode(session, user),
            provider=runner.provider_name,
            model=user.settings.model,
            quota_check=quota_and_state,
        )
    except QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    except StoreError as exc:
        raise HTTPException(409, {"reason": "step_not_retryable"}) from exc
    try:
        await runner.submit_existing(db, step.id)
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    return _step_out(step)


@router.post("/sessions/{id}/overview/retry", status_code=201)
async def retry_overview(id: UUID, request: Request, user: CurrentUser, db: DB) -> IntakeStepOut:
    session = await load_session(request, db, user, id, Action.STEER)
    runner = _runner(request)
    check = _daily_quota(runner, user.id)
    target = _retry_target(await repo.session_steps(db, session.id), OVERVIEW_WEDGE)
    state_check = _retry_state_check(session.id, OVERVIEW_WEDGE, target)

    async def quota_and_state(db: AsyncSession) -> None:
        await check(db)
        intake_submitted_at = await db.scalar(
            select(SessionRow.intake_submitted_at).where(SessionRow.id == session.id)
        )
        if intake_submitted_at is None:
            raise HTTPException(409, {"reason": "intake_not_submitted"})
        await state_check(db)

    try:
        step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=target.parent_node_id if target is not None else None,
            steered_by=user.id,
            wedge=OVERVIEW_WEDGE,
            instruction=overview_instruction(session.source_kind),
            mode=step_mode(session, user),
            provider=runner.provider_name,
            model=user.settings.model,
            quota_check=quota_and_state,
        )
    except QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    except StoreError as exc:
        raise HTTPException(409, {"reason": "step_not_retryable"}) from exc
    try:
        await runner.submit_existing(db, step.id)
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    return _step_out(step)
