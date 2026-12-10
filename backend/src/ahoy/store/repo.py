"""Store API (SPEC -> Data model). Every function takes an AsyncSession and returns Pydantic
models from harness/schemas.py, never ORM rows.

Writes commit before they return, so a node is persisted before anyone broadcasts it. On any
error the session is rolled back and the error re-raised. Reads commit right after the read,
so a long-lived session never sits idle in a transaction holding a snapshot. Graph nodes are
only ever inserted (ahoy_app has no UPDATE or DELETE on graph_nodes); whole sessions go
through purge().

Lock order. Node writers (append_node, close_step, mark_interrupted) lock the session row
FOR NO KEY UPDATE first, then the step row. purge_sessions() locks the session rows FOR UPDATE
before deleting, so it simply waits for in-flight writers (and they find the session gone
afterwards) instead of deadlocking against them. A quota-checked insert (create_step or
create_session with `quota_check`) takes the user's advisory xact lock after that session
row lock and before its count and insert; nothing waits on a row lock while holding it,
except the insert's own FK checks.

Branch integrity. A step's nodes hang off the step's parent node (the session root for the
Overview step, whose parent_node_id is NULL) or off an earlier node of the same step. Nothing
can attach to a sibling branch, which keeps each node's root path its only context.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final, NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import Boolean, Row, column, func, insert, literal, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.epistemic.claims import (
    ALIAS_ATTEMPTS,
    DECLARATION_OF_MARK,
    AddedClaim,
    CheckEvent,
    ClaimOnPath,
    IntakeMark,
    KeyPointClaim,
    KeyPointRef,
    OverviewStepSpec,
)
from ahoy.epistemic.status import CHECK_KINDS, derive_status
from ahoy.harness.schemas import (
    GRADING_WEDGES,
    INTAKE_WEDGE,
    QUIZ_WEDGE,
    Claim,
    ClaimEvent,
    ClaimEventKind,
    ClaimEventMethod,
    CommandMode,
    Document,
    DocumentKind,
    GraphNode,
    QuizAnswer,
    Session,
    SessionStatus,
    SourceKind,
    Step,
    StepStatus,
)
from ahoy.store.models import (
    ClaimEventRow,
    ClaimRow,
    DocumentRow,
    GraphNodeRow,
    SessionRow,
    StepDismissalRow,
    StepRow,
    UserRow,
)

# A quota check run inside an insert's transaction (harness/limits.py); raises to refuse.
QuotaCheck = Callable[[AsyncSession], Awaitable[None]]

OPEN_STEP_STATUSES: tuple[StepStatus, ...] = ("queued", "running")
CLOSED_STEP_STATUSES: tuple[StepStatus, ...] = ("done", "error", "interrupted")
FAILED_STEP_STATUSES: tuple[StepStatus, ...] = ("error", "interrupted")
FINAL_NODE_KINDS = ("waypoint", "intake", "error")
INTERRUPTED_ERROR = "interrupted"
DEADLOCK_DETECTED = "40P01"
UNIQUE_VIOLATION = "23505"

_JSONB_FIELDS = ("steer", "tool", "blocked", "intake", "waypoint")
_NODE_ORDER = (GraphNodeRow.created_at, GraphNodeRow.id)


class StoreError(Exception):
    """A store call was refused (missing row, closed step, inconsistent arguments)."""


# Timestamps use clock_timestamp(), not now(): now() is the transaction start, so rows made in
# one transaction would tie and order by their random ids.


class NotFoundError(StoreError):
    pass


class StepStateError(StoreError):
    """The step is not in the state the call needs."""


class StepClosedError(StepStateError):
    pass


class StepHandledError(StepStateError):
    """The failed step is already dismissed (by a Dismiss or an earlier Retry)."""


async def _read[T](db: AsyncSession, work: Callable[[], Awaitable[T]]) -> T:
    """Run a read and end its transaction, so the connection is not left idle in one.

    Commit, not rollback: a caller's own pending work in the same session is kept.
    """
    try:
        result = await work()
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return result


async def _write[T](db: AsyncSession, work: Callable[[], Awaitable[T]]) -> T:
    """Run `work` and commit; roll back and re-raise on any error."""
    try:
        result = await work()
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    return result


def _session(row: Row[Any]) -> Session:
    return Session.model_validate(dict(row._mapping))


def _step(row: Row[Any]) -> Step:
    return Step.model_validate(dict(row._mapping))


def _node(row: Row[Any]) -> GraphNode:
    return GraphNode.model_validate(dict(row._mapping))


async def _all[T](db: AsyncSession, stmt: Any, convert: Callable[[Row[Any]], T]) -> list[T]:
    return [convert(row) for row in (await db.execute(stmt)).all()]


def _node_values(node: GraphNode) -> dict[str, Any]:
    values = node.model_dump()
    for name in _JSONB_FIELDS:
        payload = getattr(node, name)
        values[name] = None if payload is None else payload.model_dump(mode="json")
    return values


async def _insert_node(db: AsyncSession, node: GraphNode) -> GraphNode:
    """Insert `node` and return it as stored. created_at always comes from the DB clock."""
    # The parent FK is satisfied by the row itself, so only this check stops a self-loop
    # (root_path would recurse forever on one).
    if node.parent_id == node.id:
        raise StoreError("a node cannot be its own parent")
    values = _node_values(node) | {"created_at": func.clock_timestamp()}
    stmt = insert(GraphNodeRow).values(values).returning(*GraphNodeRow.__table__.c)
    return _node((await db.execute(stmt)).one())


# --- sessions ------------------------------------------------------------------------


async def create_session(
    db: AsyncSession,
    *,
    owner_id: UUID,
    installation_id: int | None,
    repo_id: int | None,
    repo_full_name: str | None,
    ref: str | None,
    commit_sha: str | None,
    private: bool,
    model: str,
    source_kind: SourceKind = "github_repo",
    status: SessionStatus = "preparing",
    quota_check: QuotaCheck | None = None,
) -> tuple[Session, GraphNode]:
    """Insert the session and its root node (kind "root", no step) in one transaction.

    `model` is recorded on the root node. The repo fields are set iff `source_kind` is
    "github_repo" (a database CHECK refuses anything else). With `quota_check`, the owner's
    advisory lock is taken and the check runs first, in the same transaction (it may raise;
    nothing is written then).
    """
    stmt = (
        insert(SessionRow)
        .values(
            owner_id=owner_id,
            source_kind=source_kind,
            installation_id=installation_id,
            repo_id=repo_id,
            repo_full_name=repo_full_name,
            ref=ref,
            commit_sha=commit_sha,
            private=private,
            status=status,
            created_at=func.clock_timestamp(),
        )
        .returning(*SessionRow.__table__.c)
    )

    async def work() -> tuple[Session, GraphNode]:
        if quota_check is not None:
            await _lock_user(db, owner_id)
            await quota_check(db)
        session = _session((await db.execute(stmt)).one())
        root = GraphNode(
            id=uuid4(),
            session_id=session.id,
            step_id=None,
            parent_id=None,
            kind="root",
            model=model,
            created_at=session.created_at,  # replaced by the DB clock on insert
        )
        return session, await _insert_node(db, root)

    return await _write(db, work)


async def get_session(db: AsyncSession, session_id: UUID) -> Session | None:
    """The session, or None. No access check: callers go through `authz.load_session`."""
    stmt = select(*SessionRow.__table__.c).where(SessionRow.id == session_id)

    async def work() -> Session | None:
        row = (await db.execute(stmt)).one_or_none()
        return None if row is None else _session(row)

    return await _read(db, work)


async def set_session_status(
    db: AsyncSession, session_id: UUID, status: SessionStatus, reason: str | None = None
) -> Session:
    stmt = (
        update(SessionRow)
        .where(SessionRow.id == session_id)
        .values(status=status, status_reason=reason)
        .returning(*SessionRow.__table__.c)
    )

    async def work() -> Session:
        row = (await db.execute(stmt)).one_or_none()
        if row is None:
            raise NotFoundError(f"session {session_id} not found")
        return _session(row)

    return await _write(db, work)


async def set_session_shared(db: AsyncSession, session_id: UUID, shared: bool) -> Session:
    """The owner's sharing toggle (column UPDATE grant on `sessions.shared`).

    Raises NotFoundError when the session is gone (purged meanwhile)."""
    stmt = (
        update(SessionRow)
        .where(SessionRow.id == session_id)
        .values(shared=shared)
        .returning(*SessionRow.__table__.c)
    )

    async def work() -> Session:
        row = (await db.execute(stmt)).one_or_none()
        if row is None:
            raise NotFoundError(f"session {session_id} not found")
        return _session(row)

    return await _write(db, work)


async def list_owned_sessions(db: AsyncSession, owner_id: UUID) -> list[Session]:
    """The owner's sessions, newest first. No access check: callers filter by repo access."""
    stmt = (
        select(*SessionRow.__table__.c)
        .where(SessionRow.owner_id == owner_id)
        .order_by(SessionRow.created_at.desc(), SessionRow.id.desc())
    )
    return await _read(db, lambda: _all(db, stmt, _session))


class DocumentLabel(NamedTuple):
    """The display fields of a document session's `documents` row (never `source_url`)."""

    title: str
    final_url: str | None
    file_name: str | None


async def list_owned_sessions_with_labels(
    db: AsyncSession, owner_id: UUID
) -> list[tuple[Session, DocumentLabel | None]]:
    """`list_owned_sessions` plus each session's document label, in one left join.

    The label is None for repo sessions and for documents not yet extracted.
    """
    labels = (DocumentRow.title, DocumentRow.final_url, DocumentRow.file_name)
    stmt = (
        select(
            *SessionRow.__table__.c,
            *(col.label(f"_doc_{col.key}") for col in labels),
        )
        .outerjoin(DocumentRow, DocumentRow.session_id == SessionRow.id)
        .where(SessionRow.owner_id == owner_id)
        .order_by(SessionRow.created_at.desc(), SessionRow.id.desc())
    )

    def convert(row: Row[Any]) -> tuple[Session, DocumentLabel | None]:
        data = dict(row._mapping)
        title = data.pop("_doc_title")
        final_url = data.pop("_doc_final_url")
        file_name = data.pop("_doc_file_name")
        label = None if title is None else DocumentLabel(title, final_url, file_name)
        return Session.model_validate(data), label

    return await _read(db, lambda: _all(db, stmt, convert))


async def finish_preparing(
    db: AsyncSession, session_id: UUID, status: SessionStatus, reason: str | None = None
) -> bool:
    """Set the preparation outcome only if the session is still `preparing` (it may have
    been marked failed by startup recovery meanwhile). Returns whether it applied."""
    stmt = (
        update(SessionRow)
        .where(SessionRow.id == session_id, SessionRow.status == "preparing")
        .values(status=status, status_reason=reason)
        .returning(SessionRow.id)
    )

    async def work() -> bool:
        return (await db.execute(stmt)).one_or_none() is not None

    return await _write(db, work)


async def fail_preparing_sessions(db: AsyncSession, reason: str) -> int:
    """Mark every session still `preparing` as `failed` with `reason` (startup: the
    preparation task died with the previous process). Returns how many were marked."""
    stmt = (
        update(SessionRow)
        .where(SessionRow.status == "preparing")
        .values(status="failed", status_reason=reason)
        .returning(SessionRow.id)
    )

    async def work() -> int:
        return len((await db.execute(stmt)).all())

    return await _write(db, work)


# --- steps ---------------------------------------------------------------------------


async def create_step(
    db: AsyncSession,
    *,
    session_id: UUID,
    parent_node_id: UUID | None,
    steered_by: UUID,
    wedge: str,
    instruction: str,
    mode: CommandMode,
    provider: str,
    model: str,
    allow_command: str | None = None,
    status: StepStatus = "queued",
    quota_check: QuotaCheck | None = None,
    dismiss_step_id: UUID | None = None,
    answers: Sequence[QuizAnswer] | None = None,
) -> Step:
    """Insert an open step. With `quota_check`, the session row is locked FOR NO KEY UPDATE
    (the store's first lock), then `steered_by`'s advisory lock is taken and the check runs,
    all in the insert's transaction (it may raise; nothing is written then).

    With `dismiss_step_id` (a Retry), the failed step is checked under the session lock and
    before the quota: it must be a step of this session in `error`/`interrupted`
    (StepStateError) that is not dismissed yet (StepHandledError). Its dismissal, by
    `steered_by`, is inserted with the new step in the same transaction, so a refusal or a
    failure writes neither, and two concurrent retries admit exactly one step."""
    if status not in OPEN_STEP_STATUSES:
        raise StoreError(f"a new step must be open, not {status!r}")
    stmt = (
        insert(StepRow)
        .values(
            session_id=session_id,
            parent_node_id=parent_node_id,
            steered_by=steered_by,
            wedge=wedge,
            instruction=instruction,
            allow_command=allow_command,
            answers=(
                None if answers is None else [answer.model_dump(mode="json") for answer in answers]
            ),
            mode=mode,
            provider=provider,
            model=model,
            status=status,
            created_at=func.clock_timestamp(),
            started_at=func.clock_timestamp() if status == "running" else None,
        )
        .returning(*StepRow.__table__.c)
    )

    async def work() -> Step:
        # Same first lock as the node writers, so a purged session is NotFoundError and the
        # order does not hang on which FK trigger fires first.
        await _lock_session(db, session_id)
        if dismiss_step_id is not None:
            await _check_dismissable(db, session_id, dismiss_step_id)
        if quota_check is not None:
            await _lock_user(db, steered_by)
            await quota_check(db)
        try:
            step = _step((await db.execute(stmt)).one())
        except IntegrityError as exc:
            if "uq_steps_one_live_overview" in str(exc.orig):
                raise StoreError(f"session {session_id} already has an Overview step") from exc
            if "uq_steps_one_live_intake" in str(exc.orig):
                raise StoreError(f"session {session_id} already has a live Intake step") from exc
            raise StoreError(
                "the step's parent node, session or user does not exist in that session"
            ) from exc
        if dismiss_step_id is not None:
            await _insert_dismissal(db, session_id, dismiss_step_id, steered_by)
        return step

    return await _write(db, work)


async def _check_failed(db: AsyncSession, session_id: UUID, step_id: UUID) -> None:
    """`step_id` must be a failed step (`error`/`interrupted`) of this session:
    NotFoundError if it is not a step of this session, StepStateError otherwise."""
    stmt = select(StepRow.status).where(StepRow.id == step_id, StepRow.session_id == session_id)
    status = (await db.execute(stmt)).scalar_one_or_none()
    if status is None:
        raise NotFoundError(f"step {step_id} is not a step of session {session_id}")
    if status not in FAILED_STEP_STATUSES:
        raise StepStateError(f"step {step_id} is {status}, not failed")


async def _check_dismissable(db: AsyncSession, session_id: UUID, step_id: UUID) -> None:
    """A Retry's failed step: failed (StepStateError) and not dismissed (StepHandledError)."""
    await _check_failed(db, session_id, step_id)
    stmt = select(literal(1)).where(StepDismissalRow.step_id == step_id)
    if (await db.execute(stmt)).scalar_one_or_none() is not None:
        raise StepHandledError(f"step {step_id} is already dismissed")


async def _insert_dismissal(
    db: AsyncSession, session_id: UUID, step_id: UUID, user_id: UUID
) -> None:
    """Plain INSERT of a Retry's dismissal: a concurrent dismissal of the same step (primary
    key conflict) is StepHandledError, and the whole transaction rolls back."""
    stmt = insert(StepDismissalRow).values(
        session_id=session_id, step_id=step_id, dismissed_by=user_id
    )
    try:
        await db.execute(stmt)
    except IntegrityError as exc:
        if _sqlstate(exc) == UNIQUE_VIOLATION:
            raise StepHandledError(f"step {step_id} is already dismissed") from exc
        raise StoreError(f"cannot dismiss step {step_id}") from exc


async def dismiss_step(db: AsyncSession, session_id: UUID, step_id: UUID, user_id: UUID) -> None:
    """Record that `user_id` dismissed the failed step `step_id` of this session.

    Idempotent (INSERT ... ON CONFLICT DO NOTHING): a step already dismissed, by a Dismiss or
    a Retry, stays as it is. NotFoundError if the session is gone or the step is not one of
    its steps; StepStateError unless the step is in `error` or `interrupted`."""
    stmt = (
        pg_insert(StepDismissalRow)
        .values(session_id=session_id, step_id=step_id, dismissed_by=user_id)
        .on_conflict_do_nothing(index_elements=[StepDismissalRow.step_id])
    )

    async def work() -> None:
        await _lock_session(db, session_id)
        await _check_failed(db, session_id, step_id)
        await db.execute(stmt)

    await _write(db, work)


async def dismissed_step_ids(db: AsyncSession, session_id: UUID) -> set[UUID]:
    """The ids of the session's dismissed steps."""
    stmt = select(StepDismissalRow.step_id).where(StepDismissalRow.session_id == session_id)

    async def work() -> set[UUID]:
        return set((await db.execute(stmt)).scalars().all())

    return await _read(db, work)


async def start_step(
    db: AsyncSession, step_id: UUID, *, frame_claim_ids: Sequence[UUID] = ()
) -> Step:
    """queued -> running, setting started_at and the step's frame snapshot
    (`frame_claim_ids`, the claims listed in its captain's frame) in the same update.
    Refuses a step in any other state, so the snapshot is never changed after the start."""
    stmt = (
        update(StepRow)
        .where(StepRow.id == step_id, StepRow.status == "queued")
        .values(
            status="running",
            started_at=func.clock_timestamp(),
            frame_claim_ids=list(frame_claim_ids),
        )
        .returning(*StepRow.__table__.c)
    )

    async def work() -> Step:
        row = (await db.execute(stmt)).one_or_none()
        if row is not None:
            return _step(row)
        status = (
            await db.execute(select(StepRow.status).where(StepRow.id == step_id))
        ).scalar_one_or_none()
        if status is None:
            raise NotFoundError(f"step {step_id} not found")
        raise StepStateError(f"step {step_id} is {status}, not queued")

    return await _write(db, work)


async def _lock_user(db: AsyncSession, user_id: UUID) -> None:
    """The user's transaction-scoped advisory lock: quota check + insert run one at a time
    per user. Taken after any row lock (a session row FOR NO KEY UPDATE) and before the insert."""
    key = int.from_bytes(user_id.bytes[:8], "big", signed=True)
    await db.execute(select(func.pg_advisory_xact_lock(key)))


async def _lock_session(db: AsyncSession, session_id: UUID) -> None:
    """FOR NO KEY UPDATE on the session row: always the first lock a node writer takes."""
    stmt = select(literal(1)).where(SessionRow.id == session_id).with_for_update(key_share=True)
    if (await db.execute(stmt)).scalar_one_or_none() is None:
        raise NotFoundError(f"session {session_id} not found")


async def _step_session_id(db: AsyncSession, step_id: UUID) -> UUID:
    session_id = (
        await db.execute(select(StepRow.session_id).where(StepRow.id == step_id))
    ).scalar_one_or_none()
    if session_id is None:
        raise NotFoundError(f"step {step_id} not found")
    return session_id


async def _check_parent(db: AsyncSession, step: Step, node: GraphNode) -> None:
    """The parent must be the step's parent node (the root for the Overview step) or a node
    of the same step."""
    parent_id = node.parent_id
    if parent_id == node.id:
        raise StoreError("a node cannot be its own parent")
    if parent_id is None:
        raise StoreError("a step node needs a parent")
    if step.parent_node_id is not None and parent_id == step.parent_node_id:
        return
    stmt = select(GraphNodeRow.step_id, GraphNodeRow.kind).where(
        GraphNodeRow.id == parent_id, GraphNodeRow.session_id == step.session_id
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is not None and (
        row.step_id == step.id or (step.parent_node_id is None and row.kind == "root")
    ):
        return
    raise StoreError("the parent must be the step's parent node or a node of the same step")


async def _lock_open_step(db: AsyncSession, step_id: UUID) -> Step:
    stmt = select(*StepRow.__table__.c).where(StepRow.id == step_id).with_for_update()
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise NotFoundError(f"step {step_id} not found")
    step = _step(row)
    if step.status not in OPEN_STEP_STATUSES:
        raise StepClosedError(f"step {step_id} is already closed ({step.status})")
    return step


async def _finish_step(db: AsyncSession, step_id: UUID, status: StepStatus) -> Step:
    stmt = (
        update(StepRow)
        .where(StepRow.id == step_id, StepRow.status.in_(OPEN_STEP_STATUSES))
        .values(status=status, closed_at=func.clock_timestamp())
        .returning(*StepRow.__table__.c)
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise StepClosedError(f"step {step_id} is already closed")
    return _step(row)


async def _close(
    db: AsyncSession, step_id: UUID, status: StepStatus, node: GraphNode
) -> tuple[Step, GraphNode]:
    if status not in CLOSED_STEP_STATUSES:
        raise StoreError(f"cannot close a step as {status!r}")
    if node.step_id != step_id:
        raise StoreError("the final node belongs to another step")
    if node.kind not in FINAL_NODE_KINDS:
        raise StoreError(f"a step must end in a waypoint, intake or error node, not {node.kind!r}")
    await _lock_session(db, node.session_id)
    step = await _lock_open_step(db, step_id)
    if node.session_id != step.session_id:
        raise StoreError("the final node belongs to another session")
    await _check_parent(db, step, node)
    stored = await _insert_node(db, node)
    return await _finish_step(db, step_id, status), stored


async def close_step(
    db: AsyncSession, step_id: UUID, status: StepStatus, final_node: GraphNode
) -> tuple[Step, GraphNode]:
    """Insert the step's final node and close the step, in one transaction.

    The step may be queued or running. Refuses a step that is already closed
    (StepClosedError); then nothing is written. Returns the closed step and the node as stored.
    """
    return await _write(db, lambda: _close(db, step_id, status, final_node))


async def get_step(db: AsyncSession, step_id: UUID) -> Step | None:
    """The step, or None. No access check: callers authorize through its session."""
    stmt = select(*StepRow.__table__.c).where(StepRow.id == step_id)

    async def work() -> Step | None:
        row = (await db.execute(stmt)).one_or_none()
        return None if row is None else _step(row)

    return await _read(db, work)


async def session_steps(db: AsyncSession, session_id: UUID) -> list[Step]:
    """The session's steps, oldest first."""
    stmt = (
        select(*StepRow.__table__.c)
        .where(StepRow.session_id == session_id)
        .order_by(StepRow.created_at, StepRow.id)
    )
    return await _read(db, lambda: _all(db, stmt, _step))


# Startup recovery starts no Intake step for a session that got one this recently (SPEC ->
# Intake and Overview steps: at most one automatic retry per restart).
INTAKE_RECOVERY_WINDOW: Final = timedelta(minutes=10)
LIVE_OR_DONE_STEP_STATUSES: Final = ("queued", "running", "done")


async def ready_sessions_needing_intake(db: AsyncSession) -> list[Session]:
    """Ready sessions with no Overview step (any status: such a session needs no Intake),
    no Intake step `queued`, `running` or `done` and no Intake step created in the last 10
    minutes (DB clock), oldest first."""
    intake = StepRow.session_id == SessionRow.id, StepRow.wedge == INTAKE_WEDGE
    live_or_done = select(StepRow.id).where(*intake, StepRow.status.in_(LIVE_OR_DONE_STEP_STATUSES))
    recent = select(StepRow.id).where(
        *intake, StepRow.created_at > func.now() - INTAKE_RECOVERY_WINDOW
    )
    overview = select(StepRow.id).where(
        StepRow.session_id == SessionRow.id, StepRow.wedge == OVERVIEW_WEDGE
    )
    stmt = (
        select(*SessionRow.__table__.c)
        .where(
            SessionRow.status == "ready",
            ~live_or_done.exists(),
            ~recent.exists(),
            ~overview.exists(),
        )
        .order_by(SessionRow.created_at, SessionRow.id)
    )
    return await _read(db, lambda: _all(db, stmt, _session))


async def open_steps(db: AsyncSession) -> list[Step]:
    stmt = (
        select(*StepRow.__table__.c)
        .where(StepRow.status.in_(OPEN_STEP_STATUSES))
        .order_by(StepRow.created_at, StepRow.id)
    )
    return await _read(db, lambda: _all(db, stmt, _step))


async def _tip(db: AsyncSession, step: Step) -> UUID | None:
    """Where a step's next node hangs: its latest node, else its parent node, else the root."""
    last = (
        await db.execute(
            select(GraphNodeRow.id)
            .where(GraphNodeRow.step_id == step.id)
            .order_by(*(c.desc() for c in _NODE_ORDER))
            .limit(1)
        )
    ).scalar_one_or_none()
    if last is not None:
        return last
    if step.parent_node_id is not None:
        return step.parent_node_id
    return (  # the Intake step hangs off the root
        await db.execute(
            select(GraphNodeRow.id).where(
                GraphNodeRow.session_id == step.session_id, GraphNodeRow.kind == "root"
            )
        )
    ).scalar_one_or_none()


async def _step_node_count(db: AsyncSession, step_id: UUID) -> int:
    stmt = select(func.count()).select_from(GraphNodeRow).where(GraphNodeRow.step_id == step_id)
    return int((await db.execute(stmt)).scalar_one())


async def close_step_at_tip(
    db: AsyncSession, step_id: UUID, status: StepStatus, final_node: GraphNode
) -> tuple[Step, GraphNode, int]:
    """Like close_step, but the final node hangs off the step's current tip, read inside the
    transaction (`final_node.parent_id` is ignored): the step's latest node, else its parent
    node, else the session root.

    Returns the closed step, the node as stored, and the node's 1-based position among the
    step's nodes (its event seq is twice that; see harness/events.py).
    """

    return await _write(db, lambda: _close_at_tip(db, step_id, status, final_node))


async def _close_at_tip(
    db: AsyncSession, step_id: UUID, status: StepStatus, final_node: GraphNode
) -> tuple[Step, GraphNode, int]:
    """close_step_at_tip inside the caller's transaction; every tip-closing writer (the
    claim composites included) goes through here: session row lock, step row lock, the tip,
    kind and parent checks, the node insert, the step closed, the node's position."""
    await _lock_session(db, await _step_session_id(db, step_id))
    step = await _lock_open_step(db, step_id)
    node = final_node.model_copy(update={"parent_id": await _tip(db, step)})
    closed, stored = await _close(db, step_id, status, node)
    return closed, stored, await _step_node_count(db, step_id)


async def mark_interrupted(db: AsyncSession, step_id: UUID) -> tuple[Step, GraphNode]:
    """Close an open step as interrupted with an error node (startup recovery), atomically.

    Accepts a queued or running step. The error node hangs off the step's latest node, or the
    step's parent node if it has none.
    """

    async def work() -> tuple[Step, GraphNode]:
        await _lock_session(db, await _step_session_id(db, step_id))
        step = await _lock_open_step(db, step_id)
        node = GraphNode(
            id=uuid4(),
            session_id=step.session_id,
            step_id=step.id,
            parent_id=await _tip(db, step),
            kind="error",
            mode=step.mode,
            error=INTERRUPTED_ERROR,
            model=step.model,
            created_at=datetime.now(UTC),  # replaced by the DB clock on insert
        )
        return await _close(db, step_id, "interrupted", node)

    return await _write(db, work)


# --- nodes ---------------------------------------------------------------------------


async def append_node(db: AsyncSession, node: GraphNode) -> GraphNode:
    """Insert one node of a running step and return it as stored.

    Root nodes are refused (create_session makes the only one). The step row is locked
    FOR SHARE, so a concurrent close_step (FOR UPDATE) waits and no node lands after it.
    A caller-supplied created_at is ignored: the DB clock sets it.
    """
    if node.kind == "root" or node.step_id is None:
        raise StoreError("append_node takes step nodes only; create_session makes the root")
    step_id = node.step_id

    async def work() -> GraphNode:
        await _lock_session(db, node.session_id)
        stmt = select(*StepRow.__table__.c).where(StepRow.id == step_id).with_for_update(read=True)
        row = (await db.execute(stmt)).one_or_none()
        if row is None:
            raise NotFoundError(f"step {step_id} not found")
        step = _step(row)
        if step.session_id != node.session_id:
            raise StoreError("the node belongs to another session than its step")
        if step.status != "running":
            raise StepStateError(f"step {step_id} is {step.status}, not running")
        await _check_parent(db, step, node)
        return await _insert_node(db, node)

    return await _write(db, work)


async def load_nodes(db: AsyncSession, session_id: UUID) -> list[GraphNode]:
    stmt = (
        select(*GraphNodeRow.__table__.c)
        .where(GraphNodeRow.session_id == session_id)
        .order_by(*_NODE_ORDER)
    )
    return await _read(db, lambda: _all(db, stmt, _node))


async def get_node(db: AsyncSession, node_id: UUID) -> GraphNode | None:
    """The node, or None. No access check: callers compare its session_id."""
    stmt = select(*GraphNodeRow.__table__.c).where(GraphNodeRow.id == node_id)

    async def work() -> GraphNode | None:
        row = (await db.execute(stmt)).one_or_none()
        return None if row is None else _node(row)

    return await _read(db, work)


async def node_belongs_to_session(db: AsyncSession, session_id: UUID, node_id: UUID) -> bool:
    """Whether `node_id` belongs to `session_id`, without loading its payload."""
    stmt = select(GraphNodeRow.id).where(
        GraphNodeRow.id == node_id, GraphNodeRow.session_id == session_id
    )

    async def work() -> bool:
        return (await db.scalar(stmt)) is not None

    return await _read(db, work)


async def step_nodes(db: AsyncSession, step_id: UUID) -> list[GraphNode]:
    stmt = (
        select(*GraphNodeRow.__table__.c)
        .where(GraphNodeRow.step_id == step_id)
        .order_by(*_NODE_ORDER)
    )
    return await _read(db, lambda: _all(db, stmt, _node))


async def children(db: AsyncSession, node_id: UUID) -> list[GraphNode]:
    stmt = (
        select(*GraphNodeRow.__table__.c)
        .where(GraphNodeRow.parent_id == node_id)
        .order_by(*_NODE_ORDER)
    )
    return await _read(db, lambda: _all(db, stmt, _node))


_NODE_COLUMNS = ", ".join(c.name for c in GraphNodeRow.__table__.c)

# CYCLE marks the first repeated node, so a corrupt parent chain ends the walk instead of
# recursing forever; the parent CHECK and FKs should make that impossible.
# Column names come from the model metadata, never from input: S608 does not apply.
_ROOT_PATH_SQL = text(
    f"""
    WITH RECURSIVE path AS (
        SELECT {_NODE_COLUMNS}, 0 AS depth
        FROM graph_nodes WHERE id = :node_id
      UNION ALL
        SELECT {", ".join(f"p.{c.name}" for c in GraphNodeRow.__table__.c)}, path.depth + 1
        FROM graph_nodes AS p
        JOIN path ON p.id = path.parent_id AND p.session_id = path.session_id
    ) CYCLE id SET is_cycle USING visited
    SELECT {_NODE_COLUMNS}, is_cycle FROM path ORDER BY depth DESC
    """  # noqa: S608
).columns(*GraphNodeRow.__table__.c, column("is_cycle", Boolean))


async def root_path(db: AsyncSession, node_id: UUID) -> list[GraphNode]:
    """The nodes from the root down to `node_id` (inclusive). Empty if the node is unknown.

    Walks parent_id upwards in a recursive CTE, never leaving the node's session, so sibling
    branches can never appear. Raises StoreError if the parent chain has a cycle.
    """

    async def work() -> list[GraphNode]:
        rows = (await db.execute(_ROOT_PATH_SQL, {"node_id": node_id})).all()
        if any(row.is_cycle for row in rows):
            raise StoreError(f"the parent chain of node {node_id} has a cycle")
        return [
            GraphNode.model_validate({k: v for k, v in row._mapping.items() if k != "is_cycle"})
            for row in rows
        ]

    return await _read(db, work)


# --- claims (spec/claims.md) ------------------------------------------------------------
# Claims and claim events are only ever inserted (ahoy_app has no UPDATE or DELETE on them);
# a claim's status is derived per path (epistemic/status.py), never stored. Each call below
# is one transaction and takes the session row lock first, like every node writer.

OVERVIEW_WEDGE = "overview"
_ALIAS_INDEX = "uq_claims_session_id_alias_no"


class IntakeConflictError(StoreError):
    """Intake submission is not possible in the session's state (the API answers 409)."""


class IntakeAlreadySubmitted(IntakeConflictError):
    pass


class IntakeNodeMissing(IntakeConflictError):
    pass


class IntakeValidationError(StoreError):
    """The intake body names a claim that is not this session's intake candidate, or one
    claim twice (the API answers 422)."""


def _claim(row: Row[Any]) -> Claim:
    return Claim.model_validate(dict(row._mapping))


def _claim_event(row: Row[Any]) -> ClaimEvent:
    return ClaimEvent.model_validate(dict(row._mapping))


async def _path_ids(db: AsyncSession, node_id: UUID) -> list[UUID]:
    """The ids on `node_id`'s root path (root first), inside the caller's transaction."""
    rows = (await db.execute(_ROOT_PATH_SQL, {"node_id": node_id})).all()
    if any(row.is_cycle for row in rows):
        raise StoreError(f"the parent chain of node {node_id} has a cycle")
    return [row.id for row in rows]


async def _next_alias_no(db: AsyncSession, session_id: UUID) -> int:
    stmt = select(func.coalesce(func.max(ClaimRow.alias_no), 0) + 1).where(
        ClaimRow.session_id == session_id
    )
    return int((await db.execute(stmt)).scalar_one())


async def _insert_claim(
    db: AsyncSession,
    *,
    session_id: UUID,
    origin: str,
    origin_node_id: UUID,
    text: str,
    kind: str,
    load_bearing: bool,
    key_point_index: int | None = None,
) -> Claim | None:
    """Insert a claim numbered the session's maximum alias_no + 1.

    A lost race on (session_id, alias_no) rolls back to a savepoint and retries with a fresh
    maximum (bounded). A key-point claim whose key point already has one is skipped: None.
    """
    for _ in range(ALIAS_ATTEMPTS):
        stmt = pg_insert(ClaimRow).values(
            session_id=session_id,
            origin=origin,
            origin_node_id=origin_node_id,
            key_point_index=key_point_index,
            alias_no=await _next_alias_no(db, session_id),
            text=text,
            kind=kind,
            load_bearing=load_bearing,
            created_at=func.clock_timestamp(),
        )
        if key_point_index is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=["origin_node_id", "key_point_index"])
        try:
            async with db.begin_nested():
                row = (await db.execute(stmt.returning(*ClaimRow.__table__.c))).one_or_none()
        except IntegrityError as exc:
            if _ALIAS_INDEX not in str(exc.orig):
                raise
            continue
        return None if row is None else _claim(row)
    raise StoreError(f"no free alias number in session {session_id} after {ALIAS_ATTEMPTS} tries")


async def _new_claim(db: AsyncSession, **values: Any) -> Claim:
    claim = await _insert_claim(db, **values)
    if claim is None:  # only key-point inserts can be skipped
        raise StoreError("claim insert was skipped")
    return claim


async def _key_point_claim(db: AsyncSession, session_id: UUID, point: KeyPointClaim) -> Claim:
    """Insert-or-select the one claim of a key point."""
    claim = await _insert_claim(
        db,
        session_id=session_id,
        origin="key_point",
        origin_node_id=point.origin_node_id,
        key_point_index=point.key_point_index,
        text=point.text,
        kind="key_point",
        load_bearing=False,
    )
    if claim is not None:
        return claim
    stmt = select(*ClaimRow.__table__.c).where(
        ClaimRow.session_id == session_id,
        ClaimRow.origin_node_id == point.origin_node_id,
        ClaimRow.key_point_index == point.key_point_index,
    )
    return _claim((await db.execute(stmt)).one())


async def _insert_claim_event(
    db: AsyncSession,
    *,
    session_id: UUID,
    claim_id: UUID,
    node_id: UUID,
    step_id: UUID | None,
    kind: ClaimEventKind,
    method: ClaimEventMethod,
) -> ClaimEvent:
    stmt = (
        insert(ClaimEventRow)
        .values(
            session_id=session_id,
            claim_id=claim_id,
            node_id=node_id,
            step_id=step_id,
            kind=kind,
            method=method,
            actor="captain" if method == "intake" else "model_grader",
            created_at=func.clock_timestamp(),
        )
        .returning(*ClaimEventRow.__table__.c)
    )
    return _claim_event((await db.execute(stmt)).one())


async def _step_wedge(db: AsyncSession, step_id: UUID) -> str:
    wedge = (
        await db.execute(select(StepRow.wedge).where(StepRow.id == step_id))
    ).scalar_one_or_none()
    if wedge is None:
        raise NotFoundError(f"step {step_id} not found")
    return wedge


async def insert_intake_node_with_claims(
    db: AsyncSession, step_id: UUID, final_node: GraphNode
) -> tuple[GraphNode, list[Claim], int]:
    """The Intake step's intake node (at the step's tip, the step closed `done`) and one
    `intake_candidate` claim per candidate, in candidate order, in one transaction.

    Returns the node as stored, the claims, and the node's 1-based position among the step's
    nodes (as close_step_at_tip)."""
    intake = final_node.intake
    if final_node.kind != "intake" or intake is None:
        raise StoreError("an Intake step ends in an intake node")

    async def work() -> tuple[GraphNode, list[Claim], int]:
        if await _step_wedge(db, step_id) != INTAKE_WEDGE:
            raise StoreError(f"step {step_id} is not an Intake step")
        _step_row, node, position = await _close_at_tip(db, step_id, "done", final_node)
        claims = [
            await _new_claim(
                db,
                session_id=node.session_id,
                origin="intake_candidate",
                origin_node_id=node.id,
                text=candidate.text,
                kind=candidate.kind,
                load_bearing=candidate.load_bearing,
            )
            for candidate in intake.claims
        ]
        return node, claims, position

    return await _write(db, work)


async def submit_intake(
    db: AsyncSession,
    *,
    session_id: UUID,
    owner_id: UUID,
    marks: Sequence[IntakeMark],
    added: Sequence[AddedClaim],
    goal: str | None,
    overview: OverviewStepSpec,
    quota_check: QuotaCheck | None = None,
) -> Step:
    """The captain's intake, in one transaction: set-once `goal`/`intake_submitted_at`, one
    declaration event per mark (at the intake node, no step), the `captain_added` claims with
    their own declarations, and the queued Overview step hanging off the intake node.

    Raises NotFoundError (no such session of `owner_id`), IntakeNodeMissing,
    IntakeAlreadySubmitted, or IntakeValidationError (a claim id that is not one of this
    session's intake candidates, or a repeated one); nothing is written then. Empty `marks`
    and `added` is Skip: no events. With `quota_check`, the owner's advisory lock is taken
    and the check runs after the session row lock, before any write.
    """

    async def work() -> Step:
        lock = (
            select(SessionRow.owner_id)
            .where(SessionRow.id == session_id)
            .with_for_update(key_share=True)
        )
        if (await db.execute(lock)).scalar_one_or_none() != owner_id:
            raise NotFoundError(f"session {session_id} not found")
        if quota_check is not None:
            await _lock_user(db, owner_id)
            await quota_check(db)
        intake_node_id = (
            await db.execute(
                select(GraphNodeRow.id)
                .where(GraphNodeRow.session_id == session_id, GraphNodeRow.kind == "intake")
                .order_by(*(c.desc() for c in _NODE_ORDER))
                .limit(1)
            )
        ).scalar_one_or_none()
        if intake_node_id is None:
            raise IntakeNodeMissing(f"session {session_id} has no intake node")
        submitted = (
            await db.execute(
                update(SessionRow)
                .where(SessionRow.id == session_id, SessionRow.intake_submitted_at.is_(None))
                .values(goal=goal, intake_submitted_at=func.clock_timestamp())
                .returning(SessionRow.id)
            )
        ).one_or_none()
        if submitted is None:
            raise IntakeAlreadySubmitted(f"session {session_id} intake is already submitted")

        claim_ids = [mark.claim_id for mark in marks]
        if len(set(claim_ids)) != len(claim_ids):
            raise IntakeValidationError("a claim is marked more than once")
        if claim_ids:
            found = (
                await db.execute(
                    select(ClaimRow.id).where(
                        ClaimRow.session_id == session_id,
                        ClaimRow.origin == "intake_candidate",
                        ClaimRow.id.in_(claim_ids),
                    )
                )
            ).scalars()
            if set(found) != set(claim_ids):
                raise IntakeValidationError("a marked claim is not an intake candidate here")

        async def declare(claim_id: UUID, kind: ClaimEventKind) -> None:
            await _insert_claim_event(
                db,
                session_id=session_id,
                claim_id=claim_id,
                node_id=intake_node_id,
                step_id=None,
                kind=kind,
                method="intake",
            )

        for mark in marks:
            await declare(mark.claim_id, DECLARATION_OF_MARK[mark.mark])
        for claim in added:
            new = await _new_claim(
                db,
                session_id=session_id,
                origin="captain_added",
                origin_node_id=intake_node_id,
                text=claim.text,
                kind="captain",
                load_bearing=False,
            )
            await declare(new.id, DECLARATION_OF_MARK[claim.mark])

        stmt = (
            insert(StepRow)
            .values(
                session_id=session_id,
                parent_node_id=intake_node_id,
                steered_by=owner_id,
                wedge=OVERVIEW_WEDGE,
                instruction=overview.instruction,
                mode=overview.mode,
                provider=overview.provider,
                model=overview.model,
                status="queued",
                created_at=func.clock_timestamp(),
            )
            .returning(*StepRow.__table__.c)
        )
        try:
            async with db.begin_nested():
                return _step((await db.execute(stmt)).one())
        except IntegrityError as exc:
            if "uq_steps_one_live_overview" in str(exc.orig):
                raise IntakeConflictError(
                    f"session {session_id} already has an Overview step"
                ) from exc
            raise StoreError("the Overview step's parent node, session or user is gone") from exc

    return await _write(db, work)


async def insert_grading_node(
    db: AsyncSession,
    step_id: UUID,
    final_node: GraphNode,
    key_point_claims: Sequence[KeyPointClaim],
    events: Sequence[CheckEvent],
    *,
    resolve_node: Callable[[GraphNode, Mapping[KeyPointRef, UUID]], GraphNode] | None = None,
) -> tuple[GraphNode, list[Claim], list[ClaimEvent], int]:
    """A check step's final waypoint, in one transaction: the node at the step's tip (the
    step closed `done`), the key-point claims by insert-or-select on (origin node, key point
    index), and one `check_*` event per entry of `events` at the new node (method = the
    step's wedge, actor `model_grader`).

    Used by Quiz steps too (key-point claims, no events). Every claim must originate on the
    new node's root path; an event names an existing claim by id or a key point listed in
    `key_point_claims`, each claim at most once. A key point's origin must be a waypoint
    node. Returns the node, the key-point claims (deduplicated, in order), the events, and
    the node's 1-based position among the step's nodes (as close_step_at_tip).
    """
    if final_node.kind != "waypoint":
        raise StoreError("a check step ends in a waypoint node")

    async def work() -> tuple[GraphNode, list[Claim], list[ClaimEvent], int]:
        await _lock_session(db, await _step_session_id(db, step_id))
        step = await _lock_open_step(db, step_id)
        wedge = step.wedge
        if wedge not in GRADING_WEDGES and not (wedge == QUIZ_WEDGE and not events):
            raise StoreError(f"a {wedge!r} step cannot end in a grading node with these events")
        if final_node.step_id != step_id or final_node.session_id != step.session_id:
            raise StoreError("the final node belongs to another step or session")
        tip = await _tip(db, step)
        if tip is None:
            raise NotFoundError(f"step {step_id} has no parent node or session root")
        node = final_node.model_copy(update={"parent_id": tip})
        on_path = set(await _path_ids(db, tip))
        origins_of_points = {point.origin_node_id for point in key_point_claims}
        if origins_of_points:
            kinds = (
                await db.execute(
                    select(GraphNodeRow.kind).where(
                        GraphNodeRow.session_id == node.session_id,
                        GraphNodeRow.id.in_(origins_of_points),
                    )
                )
            ).scalars()
            if sum(kind == "waypoint" for kind in kinds) != len(origins_of_points):
                raise StoreError("a key point's origin must be a waypoint node")

        by_ref: dict[KeyPointRef, Claim] = {}
        for point in key_point_claims:
            if point.origin_node_id not in on_path:
                raise StoreError("a key point must belong to a waypoint on the node's path")
            if point.ref not in by_ref:
                by_ref[point.ref] = await _key_point_claim(db, node.session_id, point)

        if resolve_node is not None:
            resolved = resolve_node(node, {ref: claim.id for ref, claim in by_ref.items()})
            if resolved.waypoint is None:
                raise StoreError("the resolved final node must retain its waypoint")
            node = node.model_copy(update={"waypoint": resolved.waypoint})

        claim_ids: list[UUID] = []
        for event in events:
            if event.kind not in CHECK_KINDS:
                raise StoreError(f"not a check event: {event.kind!r}")
            if isinstance(event.claim, KeyPointRef):
                if event.claim not in by_ref:
                    raise StoreError("an event names a key point that is not in this call")
                claim_ids.append(by_ref[event.claim].id)
            else:
                claim_ids.append(event.claim)
        if len(set(claim_ids)) != len(claim_ids):
            raise StoreError("an event names a claim more than once")
        named = {c for c in claim_ids if c not in {k.id for k in by_ref.values()}}
        if named:
            origins = (
                await db.execute(
                    select(ClaimRow.id, ClaimRow.origin_node_id).where(
                        ClaimRow.session_id == node.session_id, ClaimRow.id.in_(named)
                    )
                )
            ).all()
            if len(origins) != len(named) or any(o not in on_path for _, o in origins):
                raise StoreError("an event names a claim that is not on the node's path")

        _closed, node = await _close(db, step_id, "done", node)
        position = await _step_node_count(db, step_id)
        method: ClaimEventMethod = "quiz_answer" if wedge == "quiz_answer" else "explain_back"
        stored_events = [
            await _insert_claim_event(
                db,
                session_id=node.session_id,
                claim_id=claim_id,
                node_id=node.id,
                step_id=step_id,
                kind=event.kind,
                method=method,
            )
            for claim_id, event in zip(claim_ids, events, strict=True)
        ]
        return node, list(by_ref.values()), stored_events, position

    return await _write(db, work)


async def claims_on_path(db: AsyncSession, session_id: UUID, node_id: UUID) -> list[ClaimOnPath]:
    """The claims seen from `node_id`: those whose origin node is on its root path, by
    alias number, each with only its on-path events (oldest first) and the status derived
    from them. Raises NotFoundError if the node is not in the session."""

    async def work() -> list[ClaimOnPath]:
        node_session = (
            await db.execute(select(GraphNodeRow.session_id).where(GraphNodeRow.id == node_id))
        ).scalar_one_or_none()
        if node_session != session_id:
            raise NotFoundError(f"node {node_id} not found in session {session_id}")
        path = await _path_ids(db, node_id)
        claims = await _all(
            db,
            select(*ClaimRow.__table__.c)
            .where(ClaimRow.session_id == session_id, ClaimRow.origin_node_id.in_(path))
            .order_by(ClaimRow.alias_no),
            _claim,
        )
        if not claims:
            return []
        events = await _all(
            db,
            select(*ClaimEventRow.__table__.c)
            .where(
                ClaimEventRow.session_id == session_id,
                ClaimEventRow.claim_id.in_([c.id for c in claims]),
                ClaimEventRow.node_id.in_(path),
            )
            .order_by(ClaimEventRow.created_at, ClaimEventRow.id),
            _claim_event,
        )
        by_claim: dict[UUID, list[ClaimEvent]] = {c.id: [] for c in claims}
        for event in events:
            by_claim[event.claim_id].append(event)
        on_path = set(path)
        return [
            ClaimOnPath(c, by_claim[c.id], derive_status(by_claim[c.id], on_path)) for c in claims
        ]

    return await _read(db, work)


# --- documents (T45) -------------------------------------------------------------------


async def ack_document_notice(db: AsyncSession, user_id: UUID) -> None:
    """Record that the user acknowledged the document notice (DB clock, US20). Idempotent:
    the first acknowledgement's time is kept."""
    stmt = (
        update(UserRow)
        .where(UserRow.id == user_id, UserRow.document_notice_ack_at.is_(None))
        .values(document_notice_ack_at=func.clock_timestamp())
    )

    async def work() -> None:
        await db.execute(stmt)

    await _write(db, work)


async def create_document_session(
    db: AsyncSession,
    *,
    owner_id: UUID,
    source_kind: DocumentKind,
    model: str,
    quota_check: QuotaCheck | None = None,
) -> tuple[Session, GraphNode]:
    """A `preparing` Link or Upload session: no repo fields, private, never shared, and no
    `documents` row yet (its fields are known only after extraction)."""
    return await create_session(
        db,
        owner_id=owner_id,
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        model=model,
        source_kind=source_kind,
        quota_check=quota_check,
    )


async def complete_document(
    db: AsyncSession,
    *,
    session_id: UUID,
    owner_id: UUID,
    kind: DocumentKind,
    source_url: str | None,
    final_url: str | None,
    file_name: str | None,
    content_type: str,
    sha256: str,
    byte_size: int,
    page_count: int | None,
    title: str,
    extractor: str,
    char_count: int,
) -> Document | None:
    """In one transaction: set the session `ready` and insert its complete `documents` row.

    Owner/kind consistency: the session row is updated (and so locked) only if it is still
    `preparing` and has exactly this owner and source kind; the document row takes both
    from that same check. Returns None (nothing written) when the session is gone, no
    longer preparing, or does not match.
    """
    claim = (
        update(SessionRow)
        .where(
            SessionRow.id == session_id,
            SessionRow.status == "preparing",
            SessionRow.owner_id == owner_id,
            SessionRow.source_kind == kind,
        )
        .values(status="ready", status_reason=None)
        .returning(SessionRow.id)
    )
    values = {
        "session_id": session_id,
        "owner_id": owner_id,
        "kind": kind,
        "source_url": source_url,
        "final_url": final_url,
        "file_name": file_name,
        "content_type": content_type,
        "sha256": sha256,
        "byte_size": byte_size,
        "page_count": page_count,
        "title": title,
        "extractor": extractor,
        "char_count": char_count,
        "fetched_at": func.clock_timestamp(),
    }
    stmt = insert(DocumentRow).values(values).returning(*DocumentRow.__table__.c)

    async def work() -> Document | None:
        if (await db.execute(claim)).one_or_none() is None:
            return None
        row = (await db.execute(stmt)).one()
        return Document.model_validate(dict(row._mapping))

    return await _write(db, work)


async def get_document(db: AsyncSession, session_id: UUID) -> Document | None:
    """The session's document, or None. No access check (callers authorize first)."""
    stmt = select(*DocumentRow.__table__.c).where(DocumentRow.session_id == session_id)

    async def work() -> Document | None:
        row = (await db.execute(stmt)).one_or_none()
        return None if row is None else Document.model_validate(dict(row._mapping))

    return await _read(db, work)


async def document_store_keep_ids(db: AsyncSession) -> set[UUID]:
    """Session ids whose store directory the sweep keeps: those with a `documents` row and
    those still `preparing` (their row comes after extraction)."""
    with_document = select(DocumentRow.session_id)
    preparing = select(SessionRow.id).where(
        SessionRow.status == "preparing", SessionRow.source_kind != "github_repo"
    )

    async def work() -> set[UUID]:
        ids = set((await db.execute(with_document)).scalars().all())
        ids.update((await db.execute(preparing)).scalars().all())
        return ids

    return await _read(db, work)


# --- purge ---------------------------------------------------------------------------


async def purge(db: AsyncSession, owner_id: UUID, session_ids: Sequence[UUID]) -> int:
    """Delete whole sessions (nodes, steps, session rows) owned by `owner_id`.

    Goes through purge_sessions(), the only way to remove graph rows. Sessions of another
    owner are left alone. Returns the number of sessions removed.
    """
    stmt = select(
        func.purge_sessions(
            literal(owner_id, PG_UUID()), literal(list(session_ids), ARRAY(PG_UUID()))
        )
    )

    async def work() -> int:
        return int((await db.execute(stmt)).scalar_one())

    try:
        return await _write(db, work)
    except DBAPIError as exc:
        if _sqlstate(exc) != DEADLOCK_DETECTED:
            raise
    # Lock order should prevent this; one retry covers a writer outside the store API.
    return await _write(db, work)


def _sqlstate(exc: DBAPIError) -> str | None:
    for err in (exc.orig, getattr(exc.orig, "__cause__", None)):
        code = getattr(err, "sqlstate", None)
        if isinstance(code, str):
            return code
    return None


__all__ = [
    "CLOSED_STEP_STATUSES",
    "FAILED_STEP_STATUSES",
    "INTERRUPTED_ERROR",
    "OPEN_STEP_STATUSES",
    "OVERVIEW_WEDGE",
    "DocumentLabel",
    "IntakeAlreadySubmitted",
    "IntakeConflictError",
    "IntakeNodeMissing",
    "IntakeValidationError",
    "NotFoundError",
    "StepClosedError",
    "StepHandledError",
    "StepStateError",
    "StoreError",
    "ack_document_notice",
    "append_node",
    "children",
    "claims_on_path",
    "close_step",
    "complete_document",
    "create_document_session",
    "create_session",
    "create_step",
    "dismiss_step",
    "dismissed_step_ids",
    "document_store_keep_ids",
    "fail_preparing_sessions",
    "finish_preparing",
    "get_document",
    "get_node",
    "get_step",
    "insert_grading_node",
    "insert_intake_node_with_claims",
    "list_owned_sessions",
    "list_owned_sessions_with_labels",
    "load_nodes",
    "mark_interrupted",
    "open_steps",
    "purge",
    "ready_sessions_needing_intake",
    "root_path",
    "session_steps",
    "set_session_shared",
    "set_session_status",
    "start_step",
    "step_nodes",
    "submit_intake",
]
