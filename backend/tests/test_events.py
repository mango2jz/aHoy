"""Per-step event channels (T6): seq scheme, replay then live, resume, cleanup."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.api import events as events_api
from ahoy.app import create_app
from ahoy.auth import crypto, sessions
from ahoy.config import Settings
from ahoy.harness.events import EventBus, node_event, node_seq, tool_started_seq
from ahoy.harness.loop import StepContext, run_step
from ahoy.harness.schemas import (
    AnswerTurn,
    GraphNode,
    KeyPoint,
    QueuedEvent,
    StatusEvent,
    StepStatus,
    ToolCall,
    ToolStartedEvent,
    ToolTurn,
    TurnSchema,
    Waypoint,
)
from ahoy.providers.base import Message
from ahoy.store import repo
from ahoy.store.models import StepRow
from conftest import SameSession

MakeUser = Callable[[], Awaitable[UUID]]
NOW = datetime(2026, 1, 1, tzinfo=UTC)


# --- helpers -------------------------------------------------------------------------------


def tool_node(step_id: UUID, session_id: UUID) -> GraphNode:
    return GraphNode(
        id=uuid4(),
        session_id=session_id,
        step_id=step_id,
        parent_id=uuid4(),
        kind="tool",
        tool=ToolCall(name="list_dir", args={}, output="x"),
        model="m",
        created_at=NOW,
    )


def error_node(step_id: UUID, session_id: UUID) -> GraphNode:
    return GraphNode(
        id=uuid4(),
        session_id=session_id,
        step_id=step_id,
        parent_id=uuid4(),
        kind="error",
        error="boom",
        model="m",
        created_at=NOW,
    )


def started(k: int) -> ToolStartedEvent:
    return ToolStartedEvent(seq=tool_started_seq(k), name="list_dir", args={}, why="w")


def fixed(status: StepStatus, nodes: list[GraphNode]) -> dict[str, Any]:
    async def load_status() -> StepStatus:
        return status

    async def load_nodes() -> list[GraphNode]:
        return nodes

    return {"load_status": load_status, "load_nodes": load_nodes}


TIMEOUT = 5  # every await on a stream is bounded: a stream that never ends fails, not hangs


async def _drain(it: AsyncIterator[Any]) -> list[Any]:
    return [e async for e in it]


async def collect(it: AsyncIterator[Any]) -> list[Any]:
    return await asyncio.wait_for(_drain(it), TIMEOUT)


async def nxt(it: AsyncIterator[Any]) -> Any:
    return await asyncio.wait_for(anext(it), TIMEOUT)


async def within(aw: Awaitable[Any]) -> Any:
    return await asyncio.wait_for(aw, TIMEOUT)


def seqs(events: list[Any]) -> list[tuple[str, int]]:
    return [(e.type, e.seq) for e in events]


# --- pure bus ------------------------------------------------------------------------------


def test_seq_scheme() -> None:
    assert [node_seq(k) for k in (1, 2, 3)] == [2, 4, 6]
    assert [tool_started_seq(k) for k in (1, 2, 3)] == [1, 3, 5]
    with pytest.raises(ValueError, match="1-based"):
        node_seq(0)


async def test_closed_step_replays_and_ends_without_transients() -> None:
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    nodes = [tool_node(step, sess), tool_node(step, sess), error_node(step, sess)]
    events = await collect(bus.replay_then_live(step, 0, session_id=sess, **fixed("error", nodes)))
    assert seqs(events) == [("status", 0), ("tool_done", 2), ("tool_done", 4), ("error", 6)]
    assert bus.channel_count() == 0


async def test_last_event_id_resume_on_closed_step() -> None:
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    nodes = [tool_node(step, sess), tool_node(step, sess), error_node(step, sess)]
    events = await collect(bus.replay_then_live(step, 4, session_id=sess, **fixed("error", nodes)))
    assert seqs(events) == [("status", 0), ("error", 6)]
    events = await collect(bus.replay_then_live(step, 6, session_id=sess, **fixed("error", nodes)))
    assert seqs(events) == [("status", 0)]  # nothing left; the step is closed


async def test_node_published_during_db_read_is_sent_once() -> None:
    """Committed before the read, published after the subscribe: replayed, live copy dropped."""
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    first = tool_node(step, sess)

    async def load_status() -> StepStatus:
        return "running"

    async def load_nodes() -> list[GraphNode]:
        bus.publish(step, started(1))
        bus.publish(step, node_event(first, node_seq(1)))
        return [first]

    it = bus.replay_then_live(
        step, 0, session_id=sess, load_status=load_status, load_nodes=load_nodes
    )
    got = [await nxt(it), await nxt(it)]
    bus.publish(step, started(2))
    final = error_node(step, sess)
    bus.publish(step, node_event(final, node_seq(2)))
    got += await collect(it)
    assert seqs(got) == [("status", 0), ("tool_done", 2), ("tool_started", 3), ("error", 4)]
    assert bus.channel_count() == 0


async def test_seq_zero_events_pass_live() -> None:
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    it = bus.replay_then_live(step, 0, session_id=sess, **fixed("queued", []))
    assert seqs([await nxt(it)]) == [("status", 0)]
    pending = asyncio.ensure_future(anext(it))
    await asyncio.sleep(0)
    bus.publish(step, StatusEvent(seq=0, status="running"))
    assert seqs([await within(pending)]) == [("status", 0)]
    bus.publish(step, QueuedEvent(seq=0))
    assert (await nxt(it)).type == "queued"
    await it.aclose()
    assert bus.channel_count() == 0


async def test_close_session_streams() -> None:
    bus = EventBus()
    sess_a, sess_b = uuid4(), uuid4()
    steps_a, step_b = [uuid4(), uuid4()], uuid4()
    streams = [
        bus.replay_then_live(s, 0, session_id=sess_a, **fixed("running", [])) for s in steps_a
    ]
    other = bus.replay_then_live(step_b, 0, session_id=sess_b, **fixed("running", []))
    for it in [*streams, other]:
        await nxt(it)  # status; now subscribed and waiting live
    waits = [asyncio.ensure_future(anext(it)) for it in streams]
    other_wait = asyncio.ensure_future(anext(other))
    await asyncio.sleep(0)
    assert bus.close_session_streams(sess_a) == 2
    for w in waits:
        with pytest.raises(StopAsyncIteration):
            await within(w)
    assert bus.channel_count() == 1 and bus.subscriber_count(step_b) == 1
    bus.publish(step_b, started(1))
    assert (await within(other_wait)).type == "tool_started"
    await other.aclose()
    assert bus.channel_count() == 0


async def test_close_session_streams_keeps_one_user() -> None:
    """Sharing off (P4): the viewers' streams end, the owner's stay open."""
    bus = EventBus()
    sess, step = uuid4(), uuid4()
    owner, viewer = uuid4(), uuid4()
    mine = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("running", []))
    theirs = [
        bus.replay_then_live(step, 0, session_id=sess, user_id=u, **fixed("running", []))
        for u in (viewer, None)
    ]
    for it in [mine, *theirs]:
        await nxt(it)
    mine_wait = asyncio.ensure_future(anext(mine))
    waits = [asyncio.ensure_future(anext(it)) for it in theirs]
    await asyncio.sleep(0)
    assert bus.close_session_streams(sess, keep_user=owner) == 2
    for w in waits:
        with pytest.raises(StopAsyncIteration):
            await within(w)
    assert bus.channel_count() == 1 and bus.subscriber_count(step) == 1
    bus.publish(step, started(1))
    assert (await within(mine_wait)).type == "tool_started"
    assert bus.close_session_streams(sess, keep_user=owner) == 0
    assert bus.close_session_streams(sess) == 1
    with pytest.raises(StopAsyncIteration):
        await within(anext(mine))
    assert bus.channel_count() == 0


def visible_while(flag: dict[str, bool]) -> Callable[[], Awaitable[bool]]:
    async def still_visible() -> bool:
        return flag["visible"]

    return still_visible


async def test_revoked_live_viewer_gets_none_of_its_queued_events() -> None:
    """Events already queued when the viewer is revoked are not sent (review A)."""
    bus = EventBus()
    step, sess, owner, viewer = uuid4(), uuid4(), uuid4(), uuid4()
    theirs = bus.replay_then_live(step, 0, session_id=sess, user_id=viewer, **fixed("running", []))
    mine = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("running", []))
    for it in (theirs, mine):
        await nxt(it)  # status
    bus.publish(step, started(1))
    assert (await nxt(theirs)).seq == 1  # suspended in the live loop (a slow SSE client)
    bus.publish(step, started(2))
    bus.publish(step, started(3))
    bus.close_session_streams(sess, keep_user=owner)
    assert await collect(theirs) == []
    assert [(await nxt(mine)).seq for _ in range(3)] == [1, 3, 5]  # the owner keeps them
    await mine.aclose()
    assert bus.channel_count() == 0 and bus.revocation_count() == 0


async def test_unshare_after_a_backlog_drop_stops_the_replay() -> None:
    """A subscriber dropped for its backlog has left its channel; an unshare still stops
    its replay before the next node (review B)."""
    bus = EventBus(backlog=1)
    step, sess, owner, viewer = uuid4(), uuid4(), uuid4(), uuid4()
    nodes = [tool_node(step, sess) for _ in range(3)]
    flag = {"visible": True}
    it = bus.replay_then_live(
        step,
        0,
        session_id=sess,
        user_id=viewer,
        still_visible=visible_while(flag),
        **fixed("running", nodes),
    )
    assert (await nxt(it)).type == "status"
    assert (await nxt(it)).seq == node_seq(1)
    bus.publish(step, started(10))
    bus.publish(step, started(11))  # dropped for its backlog: no longer in the channel
    assert bus.subscriber_count(step) == 0
    flag["visible"] = False
    bus.close_session_streams(sess, keep_user=owner)  # unshare
    assert await collect(it) == []
    assert bus.revocation_count() == 0


async def test_delete_then_unshare_keeps_a_dropped_owner_stream_revoked() -> None:
    """A delete revokes everyone; a later unshare that keeps the owner must not lift it,
    also for an owner stream that has left its channel (dropped for its backlog)."""
    bus = EventBus(backlog=1)
    step, sess, owner = uuid4(), uuid4(), uuid4()
    nodes = [tool_node(step, sess) for _ in range(3)]
    it = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("running", nodes))
    assert (await nxt(it)).type == "status"
    assert (await nxt(it)).seq == node_seq(1)
    bus.publish(step, started(10))
    bus.publish(step, started(11))  # dropped for its backlog: no longer in the channel
    assert bus.subscriber_count(step) == 0
    bus.close_session_streams(sess)  # delete: revokes everyone
    bus.close_session_streams(sess, keep_user=owner)  # an unshare racing it
    assert await collect(it) == []
    assert bus.revocation_count() == 0


async def test_viewer_subscribing_after_unshare_and_reshare_is_not_revoked() -> None:
    """Sharing off then on while the owner streams: a viewer who subscribes afterwards is
    not hit by the earlier revocation."""
    bus = EventBus()
    step, sess, owner, viewer = uuid4(), uuid4(), uuid4(), uuid4()
    mine = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("running", []))
    await nxt(mine)
    bus.close_session_streams(sess, keep_user=owner)  # sharing off; then on again
    theirs = bus.replay_then_live(step, 0, session_id=sess, user_id=viewer, **fixed("running", []))
    assert (await nxt(theirs)).type == "status"
    bus.publish(step, started(1))
    assert (await nxt(theirs)).seq == 1
    assert (await nxt(mine)).seq == 1
    await theirs.aclose()
    await mine.aclose()
    assert bus.channel_count() == 0 and bus.revocation_count() == 0


async def test_unshare_during_the_backlog_reread_sends_nothing_more() -> None:
    """The unshare lands while a dropped subscriber re-reads the nodes (review C)."""
    bus = EventBus(backlog=1)
    step, sess, owner, viewer = uuid4(), uuid4(), uuid4(), uuid4()
    nodes = [tool_node(step, sess)]
    calls = 0

    async def load_status() -> StepStatus:
        return "running"

    async def load_nodes() -> list[GraphNode]:
        nonlocal calls
        calls += 1
        if calls == 1:
            bus.publish(step, started(10))
            bus.publish(step, started(11))  # dropped for its backlog
        else:
            bus.close_session_streams(sess, keep_user=owner)  # unshare mid re-read
        return nodes

    async def still_visible() -> bool:
        return calls < 2

    it = bus.replay_then_live(
        step,
        0,
        session_id=sess,
        user_id=viewer,
        load_status=load_status,
        load_nodes=load_nodes,
        still_visible=still_visible,
    )
    assert [e.type for e in await collect(it)] == ["status"]
    assert calls == 2 and bus.revocation_count() == 0


async def test_backlog_dropped_subscriber_rechecks_visibility_before_rereading() -> None:
    """Without any bus close, a dropped subscriber that may no longer see the session
    gets nothing from the re-read."""
    bus = EventBus(backlog=1)
    step, sess, viewer = uuid4(), uuid4(), uuid4()
    reads = 0
    nodes = [tool_node(step, sess), tool_node(step, sess)]

    async def load_nodes() -> list[GraphNode]:
        nonlocal reads
        reads += 1
        return nodes if reads > 1 else []

    async def load_status() -> StepStatus:
        return "running"

    flag = {"visible": True}
    it = bus.replay_then_live(
        step,
        0,
        session_id=sess,
        user_id=viewer,
        load_status=load_status,
        load_nodes=load_nodes,
        still_visible=visible_while(flag),
    )
    assert (await nxt(it)).type == "status"
    bus.publish(step, started(1))
    bus.publish(step, started(2))  # dropped for its backlog while the status was out
    flag["visible"] = False
    assert await collect(it) == []
    assert reads == 1  # never re-read


async def test_revocation_record_stays_small_and_goes_with_the_streams() -> None:
    bus = EventBus()
    step, sess, owner = uuid4(), uuid4(), uuid4()
    mine = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("running", []))
    await nxt(mine)
    bus.close_session_streams(uuid4())  # another session, nobody listening: nothing kept
    assert bus.revocation_count() == 1
    for _ in range(100):  # sharing toggled off again and again while the owner watches
        bus.close_session_streams(sess, keep_user=owner)
    assert len(bus._revocations[sess].latest) == 1
    bus.publish(step, started(1))
    assert (await nxt(mine)).seq == 1  # never revoked
    bus.close_session_streams(sess)  # delete: revokes everyone
    assert await collect(mine) == []
    assert bus.revocation_count() == 0
    later = bus.replay_then_live(step, 0, session_id=sess, user_id=owner, **fixed("done", []))
    assert [e.type for e in await collect(later)] == ["status"]  # an old revocation never applies


async def test_slow_subscriber_is_dropped_and_never_blocks() -> None:
    bus = EventBus(backlog=3)
    step, sess = uuid4(), uuid4()
    slow = bus.replay_then_live(step, 0, session_id=sess, **fixed("running", []))
    await nxt(slow)
    fast = bus.replay_then_live(step, 0, session_id=sess, **fixed("running", []))
    await nxt(fast)
    fast_got: list[Any] = []

    async def drain() -> None:
        async for e in fast:
            fast_got.append(e)

    reader = asyncio.create_task(drain())
    for k in range(1, 11):
        bus.publish(step, started(k))  # synchronous: returns without waiting for anyone
        await asyncio.sleep(0)  # the fast reader keeps up; the slow one never reads
    assert bus.subscriber_count(step) == 1
    bus.publish(step, node_event(error_node(step, sess), node_seq(11)))
    await within(reader)
    assert len(fast_got) == 11 and fast_got[-1].type == "error"
    # The slow stream gets its backlog, then ends (the client resumes by Last-Event-ID).
    rest = await collect(slow)
    assert [e.seq for e in rest] == [1, 3, 5]
    assert bus.channel_count() == 0


async def test_last_event_id_beyond_the_end_still_ends_a_live_stream() -> None:
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    it = bus.replay_then_live(step, 10**9, session_id=sess, **fixed("running", []))
    assert seqs([await nxt(it)]) == [("status", 0)]
    pending = asyncio.ensure_future(anext(it))
    await asyncio.sleep(0)
    bus.publish(step, started(1))  # deduped: below last_seq
    bus.publish(step, node_event(error_node(step, sess), node_seq(1)))  # final: always passes
    assert seqs([await within(pending)]) == [("error", 2)]
    with pytest.raises(StopAsyncIteration):
        await nxt(it)
    assert bus.channel_count() == 0


async def test_negative_last_event_id_is_clamped() -> None:
    bus = EventBus()
    step, sess = uuid4(), uuid4()
    nodes = [tool_node(step, sess), error_node(step, sess)]
    events = await collect(bus.replay_then_live(step, -5, session_id=sess, **fixed("error", nodes)))
    assert seqs(events) == [("status", 0), ("tool_done", 2), ("error", 4)]


async def test_publish_without_subscribers_is_a_noop() -> None:
    bus = EventBus()
    bus.publish(uuid4(), started(1))
    assert bus.channel_count() == 0


async def test_session_mismatch_is_refused() -> None:
    bus = EventBus()
    step = uuid4()
    first = bus.replay_then_live(step, 0, session_id=uuid4(), **fixed("running", []))
    await nxt(first)
    second = bus.replay_then_live(step, 0, session_id=uuid4(), **fixed("running", []))
    with pytest.raises(ValueError, match="another session"):
        await nxt(second)
    await first.aclose()
    assert bus.channel_count() == 0


# --- against a real step -----------------------------------------------------------------


class Scripted:
    name = "scripted"
    model = "scripted"

    def __init__(self) -> None:
        self.turns: asyncio.Queue[Any] = asyncio.Queue()
        self.waiting: asyncio.Queue[TurnSchema] = asyncio.Queue()

    async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
        self.waiting.put_nowait(schema)
        return await self.turns.get()


ANSWER = AnswerTurn(
    action="answer",
    answer=Waypoint(
        title="Overview",
        summary="It is a demo.",
        key_points=[KeyPoint(text="one"), KeyPoint(text="two")],
        refs=[],
        next_moves=[],
        confidence="medium",
    ),
)


def list_dir() -> ToolTurn:
    return ToolTurn(action="tool", tool="list_dir", args={"path": "."}, why="look")


async def setup_step(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> tuple[StepContext, Scripted]:
    owner = await make_user()
    session, _root = await repo.create_session(
        db,
        owner_id=owner,
        installation_id=1,
        repo_id=4243,
        repo_full_name="fixture/demo",
        ref="main",
        commit_sha="b" * 40,
        private=False,
        model="mock",
        status="ready",
    )
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=None,
        steered_by=owner,
        wedge="explain",
        instruction="overview",
        mode="safe",
        provider="mock",
        model="mock",
    )
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "a.txt").write_text("a\n")
    provider = Scripted()
    ctx = StepContext(
        step=step,
        session=session,
        mode="safe",
        allowlist=(),
        model="mock",
        provider=provider,
        snapshot_root=snap,
    )
    return ctx, provider


def db_loaders(db: AsyncSession, step_id: UUID) -> dict[str, Any]:
    async def load_status() -> StepStatus:
        status = (
            await db.execute(select(StepRow.status).where(StepRow.id == step_id))
        ).scalar_one()
        await db.commit()
        return status  # type: ignore[no-any-return]

    async def load_nodes() -> list[GraphNode]:
        return await repo.step_nodes(db, step_id)

    return {"load_status": load_status, "load_nodes": load_nodes}


async def test_mid_step_subscriber_gets_replay_then_live(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    ctx, provider = await setup_step(db, make_user, tmp_path)
    step_id, sess_id = ctx.step.id, ctx.session.id
    bus = EventBus()
    # An early subscriber sees everything live (its "DB read" is fixed: the test has one
    # DB session, which must not be used concurrently with the step).
    early = bus.replay_then_live(step_id, 0, session_id=sess_id, **fixed("queued", []))
    assert seqs([await nxt(early)]) == [("status", 0)]
    early_got: list[Any] = []

    async def drain_early() -> None:
        async for e in early:
            early_got.append(e)

    task = asyncio.create_task(run_step(SameSession(db).maker(), ctx, bus))
    early_reader = asyncio.create_task(drain_early())
    await provider.waiting.get()
    provider.turns.put_nowait(list_dir())
    await provider.waiting.get()  # node 1 committed and published; the loop is idle

    # A late subscriber joins mid-step (the DB is idle while the loop waits on the model).
    late = bus.replay_then_live(step_id, 0, session_id=sess_id, **db_loaders(db, step_id))
    late_got = [await nxt(late), await nxt(late)]
    assert seqs(late_got) == [("status", 0), ("tool_done", 2)]
    assert late_got[0].status == "running"

    provider.turns.put_nowait(list_dir())
    await provider.waiting.get()
    provider.turns.put_nowait(ANSWER)
    final = await within(task)
    late_got += await collect(late)
    await within(early_reader)

    assert seqs(late_got) == [
        ("status", 0),
        ("tool_done", 2),
        ("tool_started", 3),
        ("tool_done", 4),
        ("waypoint", 6),
    ]
    assert seqs(early_got) == [
        ("tool_started", 1),
        ("tool_done", 2),
        ("tool_started", 3),
        ("tool_done", 4),
        ("waypoint", 6),
    ]
    assert late_got[-1].node.id == final.id
    assert bus.channel_count() == 0

    # Replay after the fact: identical seq and payload for every node event.
    replay = await collect(
        bus.replay_then_live(step_id, 0, session_id=sess_id, **db_loaders(db, step_id))
    )
    assert replay[0] == StatusEvent(seq=0, status="done")
    live_nodes = [e for e in early_got if e.type != "tool_started"]
    assert [e.model_dump() for e in replay[1:]] == [e.model_dump() for e in live_nodes]

    # Last-Event-ID resume.
    resumed = await collect(
        bus.replay_then_live(step_id, 3, session_id=sess_id, **db_loaders(db, step_id))
    )
    assert seqs(resumed) == [("status", 0), ("tool_done", 4), ("waypoint", 6)]


async def test_slow_subscriber_does_not_block_a_step(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    ctx, provider = await setup_step(db, make_user, tmp_path)
    bus = EventBus(backlog=1)
    slow = bus.replay_then_live(
        ctx.step.id, 0, session_id=ctx.session.id, **db_loaders(db, ctx.step.id)
    )
    await nxt(slow)  # subscribed; it reads nothing more during the step
    for turn in (list_dir(), list_dir(), ANSWER):
        provider.turns.put_nowait(turn)
    final = await asyncio.wait_for(run_step(SameSession(db).maker(), ctx, bus), timeout=10)
    assert final.kind == "waypoint"
    assert bus.subscriber_count(ctx.step.id) == 0
    # Dropped after one queued live event; resuming its read replays the rest from the DB.
    assert [e.seq for e in await collect(slow)] == [2, 4, 6]
    assert bus.channel_count() == 0


# --- SSE access re-check on a document session (T46) --------------------------------------


@pytest.mark.db
async def test_document_owner_stream_survives_access_rechecks(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream re-checks access (`fresh=True`) every `sse_recheck_s`: on a document
    session the owner passes every re-check, without asking GitHub."""
    app = create_app(
        Settings(
            _env_file=None,
            ahoy_env="test",
            database_url=None,
            app_origin="http://127.0.0.1:5173",
            token_encryption_key=crypto.generate_key(),
            repo_cache_dir=str(tmp_path / "cache"),
        ),
        "mock",
        "mock",
    )

    async def same_db() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[sessions.get_db] = same_db
    app.state.auth.sessionmaker = SameSession(db).maker()
    interval = 0.02
    app.state.sse_recheck_s = interval
    github_calls = 0
    gh = app.state.github_user
    for name in ("can_read_repo", "can_mint_for", "refresh"):
        real = getattr(gh, name)

        async def counted(*args: Any, _real: Any = real) -> Any:
            nonlocal github_calls
            github_calls += 1
            return await _real(*args)

        monkeypatch.setattr(gh, name, counted)
    checks = 0
    real_load = events_api.load_session

    async def counting_load(*args: Any, **kw: Any) -> Any:
        nonlocal checks
        checks += 1
        return await real_load(*args, **kw)

    monkeypatch.setattr(events_api, "load_session", counting_load)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as alice:
        assert (await alice.get("/auth/mock/login", params={"user": "alice"})).status_code == 303
        owner = UUID((await alice.get("/api/me")).json()["id"])
        session, _root = await repo.create_session(
            db,
            owner_id=owner,
            installation_id=None,
            repo_id=None,
            repo_full_name=None,
            ref=None,
            commit_sha=None,
            private=True,
            model="mock",
            source_kind="web_url",
            status="ready",
        )
        step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=None,
            steered_by=owner,
            wedge="overview",
            instruction="overview",
            mode="read_only",
            provider="mock",
            model="mock",
        )  # queued: its stream stays open until the step closes or the stream is revoked
        stream = asyncio.create_task(alice.get(f"/api/steps/{step.id}/events"))
        loop = asyncio.get_running_loop()
        start = loop.time()
        while checks < 3 and loop.time() - start < 5:  # the route's check + two re-checks
            await asyncio.sleep(interval / 2)
        assert checks >= 3
        await asyncio.sleep(interval * 2)
        assert not stream.done()  # every re-check passed
        app.state.bus.close_session_streams(session.id)
        resp = await asyncio.wait_for(stream, 5)
    assert resp.status_code == 200
    assert "event: status" in resp.text
    assert github_calls == 0
