"""Per-step event channels (SPEC -> API, `GET /api/steps/{step_id}/events`).

In-process and asyncio-only: one `EventBus` per app (single instance assumed).

Sequence numbers. The k-th persisted node of a step (1-based, ordered by created_at then
id, as the store returns them) has seq 2k; the `tool_started` event that precedes it has
seq 2k - 1. `queued` and `status` events have seq 0. A node event therefore has the same
seq whether it is published live by the step loop or rebuilt from the DB on replay, and a
client can resume from any `Last-Event-ID`.

Channels exist only while someone listens: subscribing creates the step's channel and the
last subscriber leaving removes it, so a step nobody watches costs nothing and finished
steps leave nothing behind. `publish` never blocks: each subscriber has a bounded backlog,
and a subscriber that falls behind is dropped (its stream ends; the client reconnects with
`Last-Event-ID` and replays from the DB).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from ahoy.harness.schemas import (
    BlockedEvent,
    ErrorEvent,
    GraphNode,
    IntakeEvent,
    QueuedEvent,
    StatusEvent,
    StepStatus,
    ToolDoneEvent,
    ToolStartedEvent,
    WaypointEvent,
)

AnyStepEvent = (
    StatusEvent
    | QueuedEvent
    | ToolStartedEvent
    | ToolDoneEvent
    | BlockedEvent
    | WaypointEvent
    | IntakeEvent
    | ErrorEvent
)
NodeEvent = ToolDoneEvent | BlockedEvent | WaypointEvent | IntakeEvent | ErrorEvent

DEFAULT_BACKLOG = 256  # events a subscriber may fall behind before it is dropped
OPEN_STATUSES: Final = frozenset({"queued", "running"})
FINAL_EVENT_TYPES: Final = frozenset({"waypoint", "intake", "error"})


def node_seq(k: int) -> int:
    """Seq of the k-th persisted node of a step (1-based)."""
    if k < 1:
        raise ValueError("k is 1-based")
    return 2 * k


def tool_started_seq(k: int) -> int:
    """Seq of the `tool_started` event that precedes the k-th persisted node."""
    return node_seq(k) - 1


def node_event(node: GraphNode, seq: int) -> NodeEvent:
    """The replayable event for a persisted step node (the same for live and replay)."""
    if node.kind == "tool":
        return ToolDoneEvent(seq=seq, node=node)
    if node.kind == "blocked":
        return BlockedEvent(seq=seq, node=node)
    if node.kind == "waypoint":
        return WaypointEvent(seq=seq, node=node)
    if node.kind == "intake":
        return IntakeEvent(seq=seq, node=node)
    if node.kind == "error":
        return ErrorEvent(seq=seq, node=node)
    raise ValueError(f"no event for a {node.kind} node")


class _Close:
    """Queue sentinel: the stream ends."""


_CLOSE: Final = _Close()


@dataclass(eq=False)
class _Subscriber:
    backlog: int
    session_id: UUID
    user_id: UUID | None = None  # who listens (close_session_streams can keep one user)
    # The bus's revocation epoch when it subscribed: only later revocations apply to it.
    epoch: int = 0
    queue: asyncio.Queue[AnyStepEvent | _Close] = field(default_factory=asyncio.Queue)
    closed: bool = False

    def offer(self, event: AnyStepEvent) -> bool:
        """Queue `event`; False (and closed) if the subscriber is too far behind."""
        if self.closed:
            return False
        if self.queue.qsize() >= self.backlog:
            self.close()
            return False
        self.queue.put_nowait(event)
        return True

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.queue.put_nowait(_CLOSE)  # unbounded queue: never raises


@dataclass(eq=False)
class _Revocations:
    """A session's revocations (`close_session_streams` calls) while any stream of it is
    open. Per kept user only the newest epoch matters (it revokes everything an older one
    with the same kept user did), and a revoke-all replaces them all, so this stays tiny."""

    holders: int = 0  # open streams (generators) of the session
    latest: dict[UUID | None, int] = field(default_factory=dict)  # kept user -> epoch


@dataclass(eq=False)
class _Channel:
    session_id: UUID
    subscribers: set[_Subscriber] = field(default_factory=set)


class EventBus:
    """Per-step fan-out of step events to live subscribers."""

    def __init__(self, *, backlog: int = DEFAULT_BACKLOG) -> None:
        if backlog < 1:
            raise ValueError("backlog must be >= 1")
        self._backlog = backlog
        self._channels: dict[UUID, _Channel] = {}
        # Revocation is recorded per session, not per channel member: a subscriber dropped
        # for its backlog has left its channel but may still be replaying from the DB.
        self._epoch = 0
        self._revocations: dict[UUID, _Revocations] = {}

    # --- introspection (tests, metrics) ---------------------------------------------

    def channel_count(self) -> int:
        return len(self._channels)

    def revocation_count(self) -> int:
        """Sessions with a revocation record (only while a stream of theirs is open)."""
        return len(self._revocations)

    def subscriber_count(self, step_id: UUID) -> int:
        channel = self._channels.get(step_id)
        return 0 if channel is None else len(channel.subscribers)

    # --- publishing -------------------------------------------------------------------

    def publish(self, step_id: UUID, event: AnyStepEvent) -> None:
        """Hand `event` to every live subscriber of the step. Never blocks or raises.

        A subscriber whose backlog is full is dropped. When no subscriber remains, the
        channel is removed.
        """
        channel = self._channels.get(step_id)
        if channel is None:
            return
        for sub in list(channel.subscribers):
            if not sub.offer(event):
                channel.subscribers.discard(sub)
        if not channel.subscribers:
            self._channels.pop(step_id, None)

    def close_session_streams(self, session_id: UUID, *, keep_user: UUID | None = None) -> int:
        """End the streams of every step of `session_id` now, except those of `keep_user`
        (sharing turned off: the viewers' streams end, the owner's stay open). Returns how
        many ended.

        Every open stream of the session that is not `keep_user`'s sends nothing more from
        now on, also one that has already left its channel (dropped for its backlog and
        replaying from the DB) or has events still queued."""
        record = self._revocations.get(session_id)
        if record is not None:
            self._epoch += 1
            if keep_user is None:
                record.latest = {None: self._epoch}
            else:
                record.latest[keep_user] = self._epoch
        ended = 0
        for step_id, channel in list(self._channels.items()):
            if channel.session_id != session_id:
                continue
            for sub in list(channel.subscribers):
                if keep_user is not None and sub.user_id == keep_user:
                    continue
                sub.close()
                channel.subscribers.discard(sub)
                ended += 1
            if not channel.subscribers:
                del self._channels[step_id]
        return ended

    # --- subscribing ------------------------------------------------------------------

    def _subscribe(
        self, step_id: UUID, session_id: UUID, user_id: UUID | None = None
    ) -> _Subscriber:
        channel = self._channels.get(step_id)
        if channel is None:
            channel = self._channels[step_id] = _Channel(session_id=session_id)
        elif channel.session_id != session_id:
            raise ValueError("step belongs to another session")
        sub = _Subscriber(
            backlog=self._backlog, session_id=session_id, user_id=user_id, epoch=self._epoch
        )
        channel.subscribers.add(sub)
        self._revocations.setdefault(session_id, _Revocations()).holders += 1
        return sub

    def _revoked(self, sub: _Subscriber) -> bool:
        """Whether a revocation after `sub` subscribed applies to its user."""
        record = self._revocations.get(sub.session_id)
        if record is None:
            return False
        return any(
            epoch > sub.epoch and (keep is None or sub.user_id != keep)
            for keep, epoch in record.latest.items()
        )

    def _unsubscribe(self, step_id: UUID, sub: _Subscriber) -> None:
        sub.closed = True
        record = self._revocations.get(sub.session_id)
        if record is not None:
            record.holders -= 1
            if record.holders <= 0:
                del self._revocations[sub.session_id]  # no stream left to revoke
        channel = self._channels.get(step_id)
        if channel is None:
            return
        channel.subscribers.discard(sub)
        if not channel.subscribers:
            del self._channels[step_id]

    async def replay_then_live(
        self,
        step_id: UUID,
        last_seq: int,
        *,
        session_id: UUID,
        load_status: Callable[[], Awaitable[StepStatus]],
        load_nodes: Callable[[], Awaitable[list[GraphNode]]],
        user_id: UUID | None = None,
        still_visible: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncGenerator[AnyStepEvent]:
        """A step's event stream for one client, resuming after `last_seq` (0 = from start).

        1. Subscribes first, so nothing published from now on is missed.
        2. Yields `StatusEvent(seq=0)` with the step's status (`load_status`, read before
           the nodes: a closed status guarantees the nodes include the final one, because
           the store closes a step and inserts its final node in one transaction). It is
           sent once both are read, so a revocation during either read sends nothing; a
           subscriber dropped for its backlog meanwhile re-reads the nodes.
        3. Replays the persisted node events (`load_nodes`: the step's nodes in store
           order) with seq > `last_seq`.
        4. Streams live events with seq > the highest seq already sent (so a node that was
           both replayed and published is sent once); seq-0 events (`queued`, `status`)
           always pass, and so does the live final (waypoint/intake/error) event, so a
           `last_seq` beyond the end (stale or bogus Last-Event-ID; clamped to >= 0)
           still ends the stream.

        Ends after a waypoint, intake or error event, right after replay if the step was already
        closed, or when the stream is dropped or closed (`close_session_streams`).
        `user_id` is the listener, so `close_session_streams(keep_user=...)` can spare it.
        `still_visible` is asked right after subscribing, and again before a backlog-dropped
        subscriber re-reads the nodes: False ends the stream at once (an unshare that
        landed between the caller's access check and the subscribe closed the streams
        before this one existed). A `close_session_streams` after the subscribe that does
        not keep this user ends it before anything more is sent: before the status, before
        each replayed node, after the re-read, and before each live event.
        """
        last_seq = max(0, last_seq)
        sub = self._subscribe(step_id, session_id, user_id)
        try:
            if still_visible is not None and not await still_visible():
                return
            # A revocation (unshare, delete) during any await below ends the stream before
            # anything more is sent: both reads finish before the status goes out, and the
            # replay checks again before every event.
            status = await load_status()
            if self._revoked(sub):
                return
            nodes = await load_nodes()
            if self._revoked(sub):
                return
            yield StatusEvent(seq=0, status=status)
            if self._revoked(sub):
                return
            if sub.closed:
                # Dropped for its backlog while the status was out: the live events are
                # gone, so replay what it missed from the DB (if it may still see it).
                if still_visible is not None and not await still_visible():
                    return
                nodes = await load_nodes()
                if self._revoked(sub):
                    return
            sent = last_seq
            for k, node in enumerate(nodes, start=1):
                seq = node_seq(k)
                if seq <= last_seq:
                    continue
                if self._revoked(sub):
                    return
                event = node_event(node, seq)
                yield event
                sent = seq
                if event.type in FINAL_EVENT_TYPES:
                    return
            if status not in OPEN_STATUSES:
                return
            while True:
                item = await sub.queue.get()
                if isinstance(item, _Close) or self._revoked(sub):
                    return
                final = item.type in FINAL_EVENT_TYPES
                if not final and item.seq != 0 and item.seq <= sent:
                    continue
                yield item
                sent = max(sent, item.seq)
                if final:
                    return
        finally:
            self._unsubscribe(step_id, sub)
