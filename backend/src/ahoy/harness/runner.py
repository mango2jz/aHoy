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

INTAKE_INSTRUCTION: Final = "List the claims this source relies on or makes."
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

_GONE: Final = (StoreError,)


class SessionDeletedError(NotFoundError):
    pass


@dataclass(frozen=True)
class _Queued:
    step: Step
    session: Session
    owner: User

    @property
    def order(self) -> tuple[datetime, UUID]:
        return (self.step.created_at, self.step.id)


class StepRunner:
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
        self._sessionmaker = sessionmaker
        self.bus = bus
        self.cache = cache
        self.snapshot_fetch = snapshot_fetch
        self.provider_for = provider_for
        self.provider_name = provider_name
        self.shell = shell
        self.doc_store_dir = doc_store_dir
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._by_session: dict[UUID, set[UUID]] = {}
        self._deleting: dict[UUID, int] = {}
        self._deleting_users: dict[UUID, int] = {}
        self.limits = limits or Limits()
        self._queue: list[_Queued] = []
        self._running: dict[UUID, int] = {}

    def tasks(self, session_id: UUID | None = None) -> list[asyncio.Task[None]]:
        if session_id is None:
            return list(self._tasks.values())
        return [self._tasks[s] for s in self._by_session.get(session_id, ()) if s in self._tasks]

    def queued(self, session_id: UUID | None = None) -> list[UUID]:
        return [q.step.id for q in self._queue if session_id in (None, q.session.id)]

    async def drain(self) -> None:
        while True:
            if not self._tasks:
                self._pump()
                if not self._tasks:
                    return
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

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
        self._refuse_deleting(session.id)
        self.bus.publish(step.id, QueuedEvent(seq=0))
        self.submit(step, session, owner)
        return step

    def _refuse_deleting(self, session_id: UUID) -> None:
        if session_id in self._deleting:
            raise SessionDeletedError(f"session {session_id} is being deleted")

    def begin_delete(self, session_id: UUID) -> None:
        self._deleting[session_id] = self._deleting.get(session_id, 0) + 1

    def begin_user_delete(self, user_id: UUID) -> None:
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
        left = self._deleting.get(session_id, 0) - 1
        if left > 0:
            self._deleting[session_id] = left
        else:
            self._deleting.pop(session_id, None)
        self._pump()

    def submit(self, step: Step, session: Session, owner: User) -> bool:
        if step.id in self._tasks or any(q.step.id == step.id for q in self._queue):
            return False
        item = _Queued(step, session, owner)
        bisect.insort(self._queue, item, key=lambda q: q.order)
        self._pump()
        return True

    def _pump(self) -> None:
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
        self._pump()

    def _take_queued(self, session_id: UUID | None) -> list[_Queued]:
        taken = [q for q in self._queue if session_id in (None, q.session.id)]
        self._queue = [q for q in self._queue if session_id not in (None, q.session.id)]
        return taken

    async def _close_queued(self, items: list[_Queued]) -> None:
        maker = self._sessionmaker()
        if maker is None:
            return
        for item in items:
            await self._close_shielded(maker, item.step, ERR_CANCELLED)

    async def cancel_session(self, session_id: UUID) -> None:
        await self._close_queued(self._take_queued(session_id))
        await _cancel_all(self.tasks(session_id))
        self.bus.close_session_streams(session_id)

    async def shutdown(self) -> None:
        await self._close_queued(self._take_queued(None))
        await _cancel_all(self.tasks())

    async def recover(self) -> int:
        maker = self._sessionmaker()
        if maker is None:
            return 0
        count = 0
        async with maker() as db:
            for step in await store.open_steps(db):
                try:
                    await store.mark_interrupted(db, step.id)
                    count += 1
                except StoreError as exc:
                    log.info("step %s not interrupted (%s)", step.id, type(exc).__name__)
            if count:
                log.info("marked %d interrupted step(s)", count)
            for session in await store.ready_sessions_needing_intake(db):
                owner = await auth_store.get_user(db, session.owner_id)
                if owner is not None:
                    await self.start_intake(db, session, owner)
        return count

    async def start_intake(self, db: AsyncSession, session: Session, owner: User) -> None:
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
        except StoreError as exc:
            log.info("session %s: Intake not started (%s)", session.id, type(exc).__name__)

    async def submit_existing(self, db: AsyncSession, step_id: UUID) -> Step:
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
        if self.submit(step, session, owner):
            self.bus.publish(step.id, QueuedEvent(seq=0))
        return step

    async def _run(self, step: Step, session: Session, owner: User) -> None:
        maker = self._sessionmaker()
        if maker is None:
            log.error("step %s: no database", step.id)
            return
        started = False
        try:
            if is_document(session):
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
        base = self.doc_store_dir if self.doc_store_dir is not None else Path(".")
        return base / str(session.id)

    def _context(self, step: Step, session: Session, owner: User, root: Path) -> StepContext:
        document = is_document(session)
        return StepContext(
            step=step,
            session=session,
            mode=step.mode,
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
        task = asyncio.ensure_future(self._close(maker, step, text))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait({task})
            raise

    async def _close(self, maker: async_sessionmaker[AsyncSession], step: Step, text: str) -> None:
        draft = GraphNode(
            id=uuid4(),
            session_id=step.session_id,
            step_id=step.id,
            parent_id=None,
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
            created_at=datetime.now(UTC),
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
    return "read_only" if is_document(session) else owner.settings.mode


def pre_authorized(step: Step) -> frozenset[str]:
    if step.wedge == ALLOW_BLOCKED_WEDGE and step.allow_command is not None:
        return frozenset({step.allow_command})
    return frozenset()


async def _cancel_all(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
