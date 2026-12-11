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

DEFAULT_BACKLOG = 256
OPEN_STATUSES: Final = frozenset({"queued", "running"})
FINAL_EVENT_TYPES: Final = frozenset({"waypoint", "intake", "error"})


def node_seq(k: int) -> int:
    if k < 1:
        raise ValueError("k is 1-based")
    return 2 * k


def tool_started_seq(k: int) -> int:
    return node_seq(k) - 1


def node_event(node: GraphNode, seq: int) -> NodeEvent:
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
    pass


_CLOSE: Final = _Close()


@dataclass(eq=False)
class _Subscriber:
    backlog: int
    session_id: UUID
    user_id: UUID | None = None
    epoch: int = 0
    queue: asyncio.Queue[AnyStepEvent | _Close] = field(default_factory=asyncio.Queue)
    closed: bool = False

    def offer(self, event: AnyStepEvent) -> bool:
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
            self.queue.put_nowait(_CLOSE)


@dataclass(eq=False)
class _Revocations:
    holders: int = 0
    latest: dict[UUID | None, int] = field(default_factory=dict)


@dataclass(eq=False)
class _Channel:
    session_id: UUID
    subscribers: set[_Subscriber] = field(default_factory=set)


class EventBus:
    def __init__(self, *, backlog: int = DEFAULT_BACKLOG) -> None:
        if backlog < 1:
            raise ValueError("backlog must be >= 1")
        self._backlog = backlog
        self._channels: dict[UUID, _Channel] = {}
        self._epoch = 0
        self._revocations: dict[UUID, _Revocations] = {}

    def channel_count(self) -> int:
        return len(self._channels)

    def revocation_count(self) -> int:
        return len(self._revocations)

    def subscriber_count(self, step_id: UUID) -> int:
        channel = self._channels.get(step_id)
        return 0 if channel is None else len(channel.subscribers)

    def publish(self, step_id: UUID, event: AnyStepEvent) -> None:
        channel = self._channels.get(step_id)
        if channel is None:
            return
        for sub in list(channel.subscribers):
            if not sub.offer(event):
                channel.subscribers.discard(sub)
        if not channel.subscribers:
            self._channels.pop(step_id, None)

    def close_session_streams(self, session_id: UUID, *, keep_user: UUID | None = None) -> int:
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
                del self._revocations[sub.session_id]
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
        last_seq = max(0, last_seq)
        sub = self._subscribe(step_id, session_id, user_id)
        try:
            if still_visible is not None and not await still_visible():
                return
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
