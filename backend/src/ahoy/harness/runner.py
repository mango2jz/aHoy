"""Runs admitted steps in the background (SPEC -> Agent step; T7).

`StepRunner.submit` starts exactly one asyncio task per step. The task leases the session's
snapshot for the whole `run_step` call (the shielded close included), builds the
`StepContext` from what was captured at admission (the step row and the owner's settings),
and runs the step with the app's sessionmaker, never a request's DB session.

A step always ends in exactly one waypoint or error node. If the snapshot cannot be leased
before `run_step` starts, the runner closes the step itself with an error node and
publishes it. Store errors raised because someone else already closed or removed the step
(startup recovery, a purge) are logged by type only.

Scheduling (T28, P3; single process): `submit` puts the step in a FIFO queue ordered by
`created_at`, and a pump starts every queued step it may: fewer than `MAX_CONCURRENT_STEPS`
tasks in all and fewer than `USER_MAX_RUNNING_STEPS` for the session's owner. A step whose
owner is at the limit is skipped, so it never holds up another user's later step. A task that
ends frees its slot and pumps again. Until it starts, a step stays a `queued` row. `admit`
runs the captain's quota check (harness/limits.py) inside the insert's transaction; the
Intake step skips it (session creation reserved its daily steps; P1 never refuses it), and so
does the Overview step, which `POST /intake` inserts and quota-checks and `submit_existing`
queues. Intake and Overview steps simply wait `queued` until the owner has a free slot.

Document sessions (every source kind but `github_repo`) have no snapshot and no shell: their
steps are recorded `read_only`, lease nothing, get no sandbox client, and read
`${DOC_STORE_DIR}/<session_id>/extracted.json` through the loop's document tools.

Tasks are tracked per session: `cancel_session` closes the session's queued steps, cancels
and awaits its tasks and then ends its SSE streams (session deletion); `begin_delete` (until
`end_delete`) makes `admit` refuse the session with `SessionDeletedError`, so a steer racing
a delete starts nothing, and its queued steps are not started; `shutdown` does the same for
every step (lifespan shutdown, before the DB engine closes). `recover` marks the steps a previous
process left `queued` or `running` as interrupted, then starts one new Intake step for each
ready session that needs one (startup; single process assumed).
"""

from __future__ import annotations

import asyncio
import bisect
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ahoy.github.http import GitHubError
from ahoy.github.repo_cache import Fetch, RepoCache
from ahoy.harness.events import EventBus, node_event, node_seq
from ahoy.harness.limits import Limits, steer_check
from ahoy.harness.loop import ERR_CANCELLED, ERR_GITHUB, ERR_INTERNAL, StepContext, run_step
from ahoy.harness.schemas import (
    INTAKE_WEDGE,
    CommandMode,
    GraphNode,
    QueuedEvent,
    QuizAnswer,
    Session,
    SourceKind,
    Steer,
    Step,
    User,
)
from ahoy.providers.base import Provider
from ahoy.store import auth as auth_store
from ahoy.store import repo as store
from ahoy.store.repo import NotFoundError, StepStateError, StoreError
from ahoy.tools.shell import ShellClient

log = logging.getLogger("ahoy.runner")

# The steer of the Intake step (SPEC -> Steps and wedges), recorded like a captain's steer.
INTAKE_INSTRUCTION: Final = "List the claims this source relies on or makes."
# The Overview step (started by `POST /intake`, T49).
OVERVIEW_WEDGE: Final = "overview"
OVERVIEW_INSTRUCTION: Final = (
    "Give an overview of this repo: what it is, its main parts, and where to start reading."
)
OVERVIEW_DOCUMENT_INSTRUCTION: Final = (
    "Give an overview of this document: what it is about, its main argument or findings, "
    "how it is organised, and where to start reading."
)
ALLOW_BLOCKED_WEDGE: Final = "allow_blocked"

ProviderFor = Callable[[Step], Provider]
SnapshotFetch = Callable[[Session], Fetch]

# Raised by run_step or by a close when the step was closed or removed by someone else.
_GONE: Final = (StoreError,)  # StepClosedError, StepStateError, NotFoundError are StoreErrors


class SessionDeletedError(NotFoundError):
    """The session is being deleted: no new step is admitted (the API answers 404)."""


@dataclass(frozen=True)
class _Queued:
    step: Step
    session: Session
    owner: User

    @property
    def order(self) -> tuple[datetime, UUID]:
        return (self.step.created_at, self.step.id)


class StepRunner:
    """Background step tasks: one per step, tracked per session, started from a FIFO queue."""

    def __init__(
        self,
        *,
        sessionmaker: Callable[[], async_sessionmaker[AsyncSession] | None],
        bus: EventBus,
        cache: RepoCache,
        snapshot_fetch: SnapshotFetch,
        provider_for: ProviderFor,
        provider_name: str,
        shell: ShellClient | None = None,
        limits: Limits | None = None,
        doc_store_dir: Path | None = None,
    ) -> None:
        # A callable, so a sessionmaker installed later (tests) is picked up.
        self._sessionmaker = sessionmaker
        self.bus = bus
        self.cache = cache
        self.snapshot_fetch = snapshot_fetch
        self.provider_for = provider_for
        self.provider_name = provider_name  # recorded on each step row
        self.shell = shell  # the sandbox runner client; None fails shell calls closed
        self.doc_store_dir = doc_store_dir  # `${DOC_STORE_DIR}` (document sessions)
        self._tasks: dict[UUID, asyncio.Task[None]] = {}  # step id -> task
        self._by_session: dict[UUID, set[UUID]] = {}  # session id -> step ids
        self._deleting: dict[UUID, int] = {}  # session id -> deletes in progress
        self._deleting_users: dict[UUID, int] = {}  # user id -> account deletes in progress
        self.limits = limits or Limits()
        self._queue: list[_Queued] = []  # not started yet, ordered by (created_at, id)
        self._running: dict[UUID, int] = {}  # owner id -> started tasks

    # --- introspection ----------------------------------------------------------------

    def tasks(self, session_id: UUID | None = None) -> list[asyncio.Task[None]]:
        if session_id is None:
            return list(self._tasks.values())
        return [self._tasks[s] for s in self._by_session.get(session_id, ()) if s in self._tasks]

    def queued(self, session_id: UUID | None = None) -> list[UUID]:
        """Ids of the steps waiting to start, in start order."""
        return [q.step.id for q in self._queue if session_id in (None, q.session.id)]

    async def drain(self) -> None:
        """Wait until no step task is left and nothing queued can start (tests)."""
        while True:
            if not self._tasks:
                self._pump()
                if not self._tasks:
                    return
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    # --- lifecycle --------------------------------------------------------------------

    async def admit(
        self,
        db: AsyncSession,
        session: Session,
        owner: User,
        *,
        parent_node_id: UUID | None,
        wedge: str,
        instruction: str,
        allow_command: str | None = None,
        answers: Sequence[QuizAnswer] | None = None,
        quota: bool = True,
        dismiss_step_id: UUID | None = None,
    ) -> Step:
        """Insert the `queued` step (owner's mode and model), announce it, queue it.

        With `quota` (every captain steer), the owner's daily and running limits are checked
        in the insert's transaction: QuotaError, and nothing is written. With
        `dismiss_step_id` (a Retry), that failed step's dismissal is written in the same
        transaction (StepStateError / StepHandledError from the store refuse it). Raises
        SessionDeletedError while the session is being deleted, also when the delete began
        during the insert (the purge then removes the row; nothing is started)."""
        self._refuse_deleting(session.id)
        step = await store.create_step(
            db,
            session_id=session.id,
            parent_node_id=parent_node_id,
            steered_by=owner.id,
            wedge=wedge,
            instruction=instruction,
            allow_command=allow_command,
            answers=answers,
            mode=step_mode(session, owner),
            provider=self.provider_name,
            model=owner.settings.model,
            quota_check=steer_check(self.limits, owner.id) if quota else None,
            dismiss_step_id=dismiss_step_id,
        )
        # No await from here to submit: either the task exists before a delete's
        # cancel_session collects the session's tasks, or the step is never started.
        self._refuse_deleting(session.id)
        self.bus.publish(step.id, QueuedEvent(seq=0))
        self.submit(step, session, owner)
        return step

    def _refuse_deleting(self, session_id: UUID) -> None:
        if session_id in self._deleting:
            raise SessionDeletedError(f"session {session_id} is being deleted")

    def begin_delete(self, session_id: UUID) -> None:
        """From now until `end_delete`, `admit` refuses this session."""
        self._deleting[session_id] = self._deleting.get(session_id, 0) + 1

    def begin_user_delete(self, user_id: UUID) -> None:
        """From now until `end_user_delete`, the user may not create sessions."""
        self._deleting_users[user_id] = self._deleting_users.get(user_id, 0) + 1

    def end_user_delete(self, user_id: UUID) -> None:
        left = self._deleting_users.get(user_id, 0) - 1
        if left > 0:
            self._deleting_users[user_id] = left
        else:
            self._deleting_users.pop(user_id, None)
        self._pump()

    def user_deleting(self, user_id: UUID) -> bool:
        return user_id in self._deleting_users

    def end_delete(self, session_id: UUID) -> None:
        """The delete finished (purged, or failed and the session still exists)."""
        left = self._deleting.get(session_id, 0) - 1
        if left > 0:
            self._deleting[session_id] = left
        else:
            self._deleting.pop(session_id, None)
        self._pump()  # a failed delete leaves the session's queued steps to start

    def submit(self, step: Step, session: Session, owner: User) -> bool:
        """Queue the step and start whatever may start now, unless it is already queued or
        running (False). A step submitted again after its task ended is refused by the store
        (start_step takes only a queued step) and logged, never run twice."""
        if step.id in self._tasks or any(q.step.id == step.id for q in self._queue):
            return False
        item = _Queued(step, session, owner)
        bisect.insort(self._queue, item, key=lambda q: q.order)
        self._pump()
        return True

    def _pump(self) -> None:
        """Start queued steps in FIFO order while slots are free (P3). A step whose owner
        is at the running limit, or whose session is being deleted, is skipped and stays."""
        i = 0
        while i < len(self._queue) and len(self._tasks) < self.limits.max_concurrent_steps:
            item = self._queue[i]
            owner_id = item.session.owner_id
            if (
                self._running.get(owner_id, 0) >= self.limits.user_max_running_steps
                or item.session.id in self._deleting
            ):
                i += 1
                continue
            del self._queue[i]
            self._start(item)

    def _start(self, item: _Queued) -> None:
        step, session, owner = item.step, item.session, item.owner
        owner_id = session.owner_id
        task = asyncio.create_task(self._run(step, session, owner), name=f"step-{step.id}")
        self._tasks[step.id] = task
        self._by_session.setdefault(session.id, set()).add(step.id)
        self._running[owner_id] = self._running.get(owner_id, 0) + 1
        task.add_done_callback(lambda _t: self._finished(step.id, session.id, owner_id))

    def _finished(self, step_id: UUID, session_id: UUID, owner_id: UUID) -> None:
        self._tasks.pop(step_id, None)
        ids = self._by_session.get(session_id)
        if ids is not None:
            ids.discard(step_id)
            if not ids:
                del self._by_session[session_id]
        left = self._running.get(owner_id, 0) - 1
        if left > 0:
            self._running[owner_id] = left
        else:
            self._running.pop(owner_id, None)
        self._pump()  # the freed slot

    def _take_queued(self, session_id: UUID | None) -> list[_Queued]:
        """Remove (and return) the queued steps of a session, or all of them."""
        taken = [q for q in self._queue if session_id in (None, q.session.id)]
        self._queue = [q for q in self._queue if session_id not in (None, q.session.id)]
        return taken

    async def _close_queued(self, items: list[_Queued]) -> None:
        """Close never-started steps as cancelled, like a task cancelled before run_step."""
        maker = self._sessionmaker()
        if maker is None:
            return
        for item in items:
            await self._close_shielded(maker, item.step, ERR_CANCELLED)

    async def cancel_session(self, session_id: UUID) -> None:
        """Close the session's queued steps, cancel and await its step tasks, then end its
        event streams."""
        await self._close_queued(self._take_queued(session_id))
        await _cancel_all(self.tasks(session_id))
        self.bus.close_session_streams(session_id)

    async def shutdown(self) -> None:
        """Close every queued step, cancel and await every step task (each closes its step
        with an error node)."""
        await self._close_queued(self._take_queued(None))
        await _cancel_all(self.tasks())

    async def recover(self) -> int:
        """Startup: every step left queued or running gets an interrupted error node, then
        every ready session with no Intake step queued, running or done and none created in
        the last 10 minutes gets one new Intake step (one automatic retry per restart; an
        interrupted Overview waits for `/overview/retry`). Returns the interrupted count."""
        maker = self._sessionmaker()
        if maker is None:
            return 0
        count = 0
        async with maker() as db:
            for step in await store.open_steps(db):
                try:
                    await store.mark_interrupted(db, step.id)
                    count += 1
                except StoreError as exc:  # closed or purged meanwhile
                    log.info("step %s not interrupted (%s)", step.id, type(exc).__name__)
            if count:
                log.info("marked %d interrupted step(s)", count)
            for session in await store.ready_sessions_needing_intake(db):
                owner = await auth_store.get_user(db, session.owner_id)
                if owner is not None:
                    await self.start_intake(db, session, owner)
        return count

    async def start_intake(self, db: AsyncSession, session: Session, owner: User) -> None:
        """Admit and start the session's Intake step (no parent node: it hangs off the root).
        Never quota-checked: session creation reserved it, and the running limit never
        refuses it (it waits `queued`). A second live one is refused by the one-live-Intake
        index and only logged."""
        try:
            await self.admit(
                db,
                session,
                owner,
                parent_node_id=None,
                wedge=INTAKE_WEDGE,
                instruction=INTAKE_INSTRUCTION,
                quota=False,
            )
        except StoreError as exc:  # a live Intake exists already, or the session is gone
            log.info("session %s: Intake not started (%s)", session.id, type(exc).__name__)

    async def submit_existing(self, db: AsyncSession, step_id: UUID) -> Step:
        """Queue a `queued` step another writer committed (the Overview step that
        `store.submit_intake` inserts, or an Intake step; T49): submit it and, if this call
        queued it, announce it. Raises NotFoundError if the step, its session or its owner is
        gone, SessionDeletedError while the session is being deleted, and StepStateError if
        the step is no longer queued or is not an Intake or Overview step."""
        step = await store.get_step(db, step_id)
        if step is None:
            raise NotFoundError(f"step {step_id} not found")
        session = await store.get_session(db, step.session_id)
        owner = await auth_store.get_user(db, session.owner_id) if session else None
        if session is None or owner is None:
            raise NotFoundError(f"step {step_id}: session or owner not found")
        if step.wedge not in (INTAKE_WEDGE, OVERVIEW_WEDGE):
            raise StepStateError(f"step {step_id} is a {step.wedge!r} step")
        if step.status != "queued":
            raise StepStateError(f"step {step_id} is {step.status}, not queued")
        self._refuse_deleting(session.id)
        # No await between submit and publish: the task cannot run before the event.
        if self.submit(step, session, owner):
            self.bus.publish(step.id, QueuedEvent(seq=0))
        return step

    # --- one step ---------------------------------------------------------------------

    async def _run(self, step: Step, session: Session, owner: User) -> None:
        maker = self._sessionmaker()
        if maker is None:
            log.error("step %s: no database", step.id)
            return
        started = False  # run_step owns the step's close from here on
        try:
            if is_document(session):
                # No snapshot and no sandbox: the loop reads the extracted document.
                ctx = self._context(step, session, owner, self._doc_dir(session))
                started = True
                await run_step(maker, ctx, self.bus)
                return
            fetch = self.snapshot_fetch(session)
            pin = session.repo_pin()
            async with self.cache.lease(pin.repo_id, pin.commit_sha, fetch) as root:
                ctx = self._context(step, session, owner, root)
                started = True
                await run_step(maker, ctx, self.bus)
        except asyncio.CancelledError:
            if not started:
                await self._close_shielded(maker, step, ERR_CANCELLED)
            raise
        except _GONE as exc:
            log.info("step %s ended elsewhere (%s)", step.id, type(exc).__name__)
        except Exception as exc:
            if started:
                log.error("step %s runner failed (%s)", step.id, type(exc).__name__)
                return
            log.warning("step %s: snapshot unavailable (%s)", step.id, type(exc).__name__)
            text = ERR_GITHUB if isinstance(exc, GitHubError) else ERR_INTERNAL
            await self._close_shielded(maker, step, text)

    def _doc_dir(self, session: Session) -> Path:
        """The document session's own folder (only a placeholder snapshot root: document
        steps never touch it as a repo)."""
        base = self.doc_store_dir if self.doc_store_dir is not None else Path(".")
        return base / str(session.id)

    def _context(self, step: Step, session: Session, owner: User, root: Path) -> StepContext:
        document = is_document(session)
        return StepContext(
            step=step,
            session=session,
            mode=step.mode,  # the owner's mode, captured on the step row at admission
            allowlist=tuple(owner.settings.allowlist),
            model=step.model,
            provider=self.provider_for(step),
            snapshot_root=root,
            shell=None if document else self.shell,
            pre_authorized=pre_authorized(step),
            doc_store_dir=self.doc_store_dir if document else None,
        )

    async def _close_shielded(
        self, maker: async_sessionmaker[AsyncSession], step: Step, text: str
    ) -> None:
        """Close a step that never reached run_step with one error node, and publish it."""
        task = asyncio.ensure_future(self._close(maker, step, text))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait({task})  # a second cancel: still let the close land
            raise

    async def _close(self, maker: async_sessionmaker[AsyncSession], step: Step, text: str) -> None:
        draft = GraphNode(
            id=uuid4(),
            session_id=step.session_id,
            step_id=step.id,
            parent_id=None,  # close_step_at_tip hangs it off the step's tip
            kind="error",
            error=text,
            steer=Steer(
                wedge=step.wedge,
                instruction=step.instruction,
                allow_command=step.allow_command,
                answers=step.answers,
                steered_by=step.steered_by,
            ),
            mode=step.mode,
            model=step.model,
            created_at=datetime.now(UTC),  # replaced by the DB clock on insert
        )
        try:
            async with maker() as db:
                _closed, stored, k = await store.close_step_at_tip(db, step.id, "error", draft)
        except _GONE as exc:
            log.info("step %s already closed (%s)", step.id, type(exc).__name__)
            return
        except Exception as exc:
            log.error("closing step %s failed (%s)", step.id, type(exc).__name__)
            return
        self.bus.publish(step.id, node_event(stored, node_seq(k)))


def is_document(session: Session) -> bool:
    return session.source_kind != "github_repo"


def overview_instruction(source_kind: SourceKind) -> str:
    return OVERVIEW_DOCUMENT_INSTRUCTION if source_kind != "github_repo" else OVERVIEW_INSTRUCTION


def step_mode(session: Session, owner: User) -> CommandMode:
    """The mode recorded on a new step: the owner's, but always `read_only` for documents."""
    return "read_only" if is_document(session) else owner.settings.mode


def pre_authorized(step: Step) -> frozenset[str]:
    """The step's "Allow blocked…" command (the steer API checked it), else nothing."""
    if step.wedge == ALLOW_BLOCKED_WEDGE and step.allow_command is not None:
        return frozenset({step.allow_command})
    return frozenset()


async def _cancel_all(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
