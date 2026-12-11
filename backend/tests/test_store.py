"""Store API against the real test database, connected as ahoy_app (T36)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import CheckConstraint, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from ahoy.harness.schemas import (
    Claim,
    ClaimEvent,
    Document,
    GraphNode,
    KeyPoint,
    Session,
    Steer,
    Step,
    ToolCall,
    User,
    Waypoint,
)
from ahoy.store import auth as auth_store
from ahoy.store import repo
from ahoy.store.db import make_engine, make_sessionmaker
from ahoy.store.models import (
    Base,
    ClaimEventRow,
    ClaimRow,
    DocumentRow,
    GraphNodeRow,
    SessionRow,
    StepRow,
    UserRow,
)

pytestmark = pytest.mark.db

MakeUser = Callable[[], Awaitable[UUID]]

WAYPOINT = Waypoint(
    title="t",
    summary="s",
    key_points=[KeyPoint(text="a."), KeyPoint(text="b.")],
    refs=[],
    next_moves=[],
    confidence="low",
)

# What callers put in created_at; the store must replace it with the DB clock.
CALLER_CLOCK = datetime(2001, 1, 1, tzinfo=UTC)


def node(
    session_id: UUID,
    step_id: UUID | None,
    parent_id: UUID | None,
    kind: str,
    **kw: Any,
) -> GraphNode:
    payload: dict[str, Any] = {}
    if kind == "tool":
        payload["tool"] = ToolCall(name="list_dir", args={"path": "."}, output="a\nb")
    elif kind == "waypoint":
        payload["waypoint"] = WAYPOINT
        payload["mode"] = "safe"
    elif kind == "error":
        payload["error"] = "boom"
    return GraphNode.model_validate(
        {
            "id": uuid4(),
            "session_id": session_id,
            "step_id": step_id,
            "parent_id": parent_id,
            "kind": kind,
            "model": "mock/m",
            "created_at": CALLER_CLOCK,
            **payload,
            **kw,
        }
    )


async def new_session(db: AsyncSession, owner: UUID) -> tuple[Session, GraphNode]:
    return await repo.create_session(
        db,
        owner_id=owner,
        installation_id=7,
        repo_id=42,
        repo_full_name="fixture/demo",
        ref="main",
        commit_sha="a" * 40,
        private=False,
        model="mock/m",
    )


async def new_step(
    db: AsyncSession,
    session: Session,
    parent: UUID | None,
    *,
    start: bool = True,
    wedge: str = "explain",
) -> Step:
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent,
        steered_by=session.owner_id,
        wedge=wedge,
        instruction="go",
        mode="safe",
        provider="mock",
        model="mock/m",
    )
    return await repo.start_step(db, step.id) if start else step


async def with_root(db: AsyncSession, make_user: MakeUser) -> tuple[Session, GraphNode]:
    return await new_session(db, await make_user())


async def db_now(db: AsyncSession) -> datetime:
    value: datetime = (await db.execute(text("SELECT clock_timestamp()"))).scalar_one()
    return value


async def test_google_user_upsert_and_lookup(db: AsyncSession) -> None:
    first = await auth_store.upsert_google_user(
        db, "google-subject", "first@example.test", default_model="m1"
    )
    assert (first.github_id, first.github_login, first.avatar_url) == (None, None, None)
    assert first.handle == "first@example.test"
    assert await auth_store.user_by_google_sub(db, "google-subject") == first

    refreshed = await auth_store.upsert_google_user(
        db, "google-subject", "second@example.test", default_model="m2"
    )
    assert refreshed.id == first.id
    assert refreshed.google_email == "second@example.test"
    assert refreshed.settings == first.settings


async def test_link_identity_is_set_once_and_leaves_transaction_open(db: AsyncSession) -> None:
    user_id = uuid4()
    await db.execute(
        text(
            "INSERT INTO users (id, google_sub, google_email, settings)"
            " VALUES (:id, :sub, :email, '{}'::jsonb)"
        ),
        {"id": user_id, "sub": "google-before", "email": "before@example.test"},
    )
    transaction = db.get_transaction()
    await auth_store.link_identity(
        db, user_id, "github", "567890", "linked-github", "https://avatar.test/u"
    )

    assert db.get_transaction() is transaction
    row = (
        await db.execute(
            text("SELECT github_id, github_login FROM users WHERE id=:id"), {"id": user_id}
        )
    ).one()
    assert (row.github_id, row.github_login) == (567890, "linked-github")
    with pytest.raises(auth_store.LinkConflict):
        await auth_store.link_identity(db, user_id, "github", "2", "other", None)


async def test_link_identity_maps_unique_conflict_and_keeps_session_usable(
    db: AsyncSession,
) -> None:
    first = await auth_store.upsert_google_user(
        db, "first-subject", "first@example.test", default_model="m"
    )
    second = await auth_store.upsert_google_user(
        db, "second-subject", "second@example.test", default_model="m"
    )
    await db.execute(
        text(
            "INSERT INTO users (github_id, github_login, avatar_url, settings)"
            " VALUES (567890, 'already-linked', '', '{}'::jsonb)"
        )
    )

    with pytest.raises(auth_store.AccountInUse):
        await auth_store.link_identity(db, second.id, "github", "567890", "another-login", None)

    assert await auth_store.user_by_google_sub(db, "first-subject") == first
    assert await auth_store.user_by_google_sub(db, "second-subject") == second


# --- field-set parity ----------------------------------------------------------------


def _columns(row: type[Any]) -> set[str]:
    return set(row.__table__.columns.keys())


def test_graph_node_fields_match_columns() -> None:
    assert _columns(GraphNodeRow) == set(GraphNode.model_fields)


def test_step_fields_match_columns() -> None:
    assert _columns(StepRow) == set(Step.model_fields)


def test_session_fields_match_columns() -> None:
    assert _columns(SessionRow) == set(Session.model_fields)


def test_user_fields_match_columns() -> None:
    assert _columns(UserRow) == set(User.model_fields)


@pytest.mark.parametrize(
    "row, model",
    [(DocumentRow, Document), (ClaimRow, Claim), (ClaimEventRow, ClaimEvent)],
)
def test_v6_fields_match_columns(row: type[Any], model: type[Any]) -> None:
    assert _columns(row) == set(model.model_fields)


# --- sessions ------------------------------------------------------------------------


async def test_create_session_and_set_status(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session, _ = await new_session(db, owner)
    assert isinstance(session, Session)
    assert (session.owner_id, session.status, session.shared) == (owner, "preparing", False)
    assert session.created_at.tzinfo is not None

    failed = await repo.set_session_status(db, session.id, "failed", "too large")
    assert (failed.id, failed.status, failed.status_reason) == (session.id, "failed", "too large")
    ready = await repo.set_session_status(db, session.id, "ready")
    assert (ready.status, ready.status_reason) == ("ready", None)


async def test_create_session_inserts_the_root(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await new_session(db, await make_user())
    assert isinstance(root, GraphNode)
    assert (root.kind, root.step_id, root.parent_id, root.session_id, root.model) == (
        "root",
        None,
        None,
        session.id,
        "mock/m",
    )
    assert await repo.load_nodes(db, session.id) == [root]


async def test_create_session_is_atomic_with_its_root(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await make_user()

    async def fail(*_: object) -> GraphNode:
        raise RuntimeError("crash before the root insert")

    monkeypatch.setattr(repo, "_insert_node", fail)
    with pytest.raises(RuntimeError):
        await new_session(db, owner)
    count = (
        await db.execute(text("SELECT count(*) FROM sessions WHERE owner_id = :o"), {"o": owner})
    ).scalar_one()
    assert count == 0


async def test_set_session_status_unknown_session(db: AsyncSession) -> None:
    with pytest.raises(repo.NotFoundError):
        await repo.set_session_status(db, uuid4(), "ready")


# --- steps ---------------------------------------------------------------------------


async def test_create_step_and_open_steps(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    first = await new_step(db, session, None, start=False)
    second = await new_step(db, session, root.id)
    assert isinstance(first, Step)
    assert (first.status, first.parent_node_id, first.started_at) == ("queued", None, None)
    assert second.parent_node_id == root.id

    assert [s.id for s in await repo.open_steps(db)] == [first.id, second.id]
    await repo.close_step(db, first.id, "done", node(session.id, first.id, root.id, "waypoint"))
    assert [s.id for s in await repo.open_steps(db)] == [second.id]


async def test_create_step_must_be_open(db: AsyncSession, make_user: MakeUser) -> None:
    session, _ = await with_root(db, make_user)
    with pytest.raises(repo.StoreError):
        await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=None,
            steered_by=session.owner_id,
            wedge="w",
            instruction="i",
            mode="safe",
            provider="mock",
            model="m",
            status="done",
        )


async def test_start_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    queued = await new_step(db, session, root.id, start=False)
    before = await db_now(db)
    running = await repo.start_step(db, queued.id)
    assert running.status == "running"
    assert running.started_at is not None and running.started_at >= before

    with pytest.raises(repo.StepStateError, match="running"):
        await repo.start_step(db, queued.id)
    await repo.close_step(db, queued.id, "done", node(session.id, queued.id, root.id, "waypoint"))
    with pytest.raises(repo.StepStateError, match="done"):
        await repo.start_step(db, queued.id)
    with pytest.raises(repo.NotFoundError):
        await repo.start_step(db, uuid4())


async def test_close_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    final = node(session.id, step.id, root.id, "waypoint")

    closed, stored = await repo.close_step(db, step.id, "done", final)
    assert (closed.status, closed.closed_at is not None) == ("done", True)
    assert stored.id == final.id
    assert stored.created_at != CALLER_CLOCK
    assert await repo.step_nodes(db, step.id) == [stored]


async def test_close_step_accepts_a_queued_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id, start=False)
    closed, _ = await repo.close_step(
        db, step.id, "error", node(session.id, step.id, root.id, "error")
    )
    assert closed.status == "error"


async def test_close_step_refuses_closed_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    await repo.close_step(db, step.id, "done", node(session.id, step.id, root.id, "waypoint"))

    again = node(session.id, step.id, root.id, "error")
    with pytest.raises(repo.StepClosedError):
        await repo.close_step(db, step.id, "error", again)
    assert again.id not in {n.id for n in await repo.load_nodes(db, session.id)}


async def test_close_step_is_atomic(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    final = node(session.id, step.id, root.id, "waypoint")

    async def fail(*_: object) -> Step:
        raise RuntimeError("crash after the node insert")

    # The node is inserted, then closing the step fails.
    monkeypatch.setattr(repo, "_finish_step", fail)
    with pytest.raises(RuntimeError):
        await repo.close_step(db, step.id, "done", final)

    assert await repo.step_nodes(db, step.id) == []
    assert [s.id for s in await repo.open_steps(db)] == [step.id]


async def test_close_step_rejects_inconsistent_node(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    other = await new_step(db, session, root.id)
    with pytest.raises(repo.StoreError):  # another step's node
        await repo.close_step(db, step.id, "done", node(session.id, other.id, root.id, "waypoint"))
    with pytest.raises(repo.StoreError):  # a tool node cannot end a step
        await repo.close_step(db, step.id, "done", node(session.id, step.id, root.id, "tool"))
    with pytest.raises(repo.StoreError):  # not a closed status
        await repo.close_step(
            db, step.id, "running", node(session.id, step.id, root.id, "waypoint")
        )
    assert await repo.step_nodes(db, step.id) == []


async def test_mark_interrupted(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    tool = await repo.append_node(db, node(session.id, step.id, root.id, "tool"))

    closed, err = await repo.mark_interrupted(db, step.id)
    assert (closed.id, closed.status, closed.closed_at is not None) == (
        step.id,
        "interrupted",
        True,
    )
    assert (err.kind, err.error, err.parent_id, err.mode) == (
        "error",
        "interrupted",
        tool.id,
        "safe",
    )
    assert [n.id for n in await repo.step_nodes(db, step.id)] == [tool.id, err.id]
    assert await repo.open_steps(db) == []
    with pytest.raises(repo.StepClosedError):
        await repo.mark_interrupted(db, step.id)


async def test_mark_interrupted_queued_step_hangs_off_parent(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id, start=False)
    closed, err = await repo.mark_interrupted(db, step.id)
    assert closed.status == "interrupted"
    assert err.parent_id == root.id


# --- dismissals ----------------------------------------------------------------------


async def failed(db: AsyncSession, session: Session, parent: UUID | None) -> Step:
    step = await new_step(db, session, parent, start=False)
    closed, _ = await repo.mark_interrupted(db, step.id)
    return closed


def retry_kw(session: Session, parent: UUID, dismiss: UUID) -> dict[str, Any]:
    return {
        "session_id": session.id,
        "parent_node_id": parent,
        "steered_by": session.owner_id,
        "wedge": "explain",
        "instruction": "again",
        "mode": "safe",
        "provider": "mock",
        "model": "mock/m",
        "dismiss_step_id": dismiss,
    }


async def test_dismiss_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    other, other_root = await with_root(db, make_user)
    step = await failed(db, session, root.id)
    done = await new_step(db, session, root.id)
    await repo.close_step(db, done.id, "done", node(session.id, done.id, root.id, "waypoint"))
    foreign = await failed(db, other, other_root.id)

    for _ in range(2):  # idempotent
        await repo.dismiss_step(db, session.id, step.id, session.owner_id)
    assert await repo.dismissed_step_ids(db, session.id) == {step.id}
    with pytest.raises(repo.StepStateError):
        await repo.dismiss_step(db, session.id, done.id, session.owner_id)
    for step_id in (foreign.id, uuid4()):
        with pytest.raises(repo.NotFoundError):
            await repo.dismiss_step(db, session.id, step_id, session.owner_id)
    assert await repo.dismissed_step_ids(db, other.id) == set()


async def test_create_step_with_dismissal(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await failed(db, session, root.id)
    new = await repo.create_step(db, **retry_kw(session, root.id, step.id))
    assert new.status == "queued"
    assert await repo.dismissed_step_ids(db, session.id) == {step.id}
    with pytest.raises(repo.StepHandledError):
        await repo.create_step(db, **retry_kw(session, root.id, step.id))
    with pytest.raises(repo.StepStateError) as refused:  # queued, not failed
        await repo.create_step(db, **retry_kw(session, root.id, new.id))
    assert not isinstance(refused.value, repo.StepHandledError)
    assert [s.id for s in await repo.session_steps(db, session.id)] == [step.id, new.id]


async def test_dismissed_step_cannot_be_retried(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await failed(db, session, root.id)
    await repo.dismiss_step(db, session.id, step.id, session.owner_id)
    with pytest.raises(repo.StepHandledError):
        await repo.create_step(db, **retry_kw(session, root.id, step.id))
    assert [s.id for s in await repo.session_steps(db, session.id)] == [step.id]


async def test_retry_quota_refusal_writes_no_dismissal(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, root = await with_root(db, make_user)
    step = await failed(db, session, root.id)
    checked: list[bool] = []

    async def refuse(_db: AsyncSession) -> None:
        # The failed step was checked under the session lock before the quota.
        checked.append(True)
        raise RuntimeError("over quota")

    with pytest.raises(RuntimeError):
        await repo.create_step(db, **retry_kw(session, root.id, step.id), quota_check=refuse)
    assert checked == [True]
    assert await repo.dismissed_step_ids(db, session.id) == set()
    assert [s.id for s in await repo.session_steps(db, session.id)] == [step.id]


async def test_retry_is_atomic(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, root = await with_root(db, make_user)
    step = await failed(db, session, root.id)
    insert_dismissal = repo._insert_dismissal

    async def fail(*args: Any) -> None:
        await insert_dismissal(*args)
        raise RuntimeError("crash after the dismissal insert")

    monkeypatch.setattr(repo, "_insert_dismissal", fail)
    with pytest.raises(RuntimeError):
        await repo.create_step(db, **retry_kw(session, root.id, step.id))
    assert await repo.dismissed_step_ids(db, session.id) == set()
    assert [s.id for s in await repo.session_steps(db, session.id)] == [step.id]


# --- nodes ---------------------------------------------------------------------------


async def test_append_and_load_nodes(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    steer = Steer(wedge="explain", instruction="go", steered_by=session.owner_id)
    tool = await repo.append_node(db, node(session.id, step.id, root.id, "tool", steer=steer))
    assert isinstance(tool, GraphNode)
    assert tool.steer == steer

    other_session, other_root = await with_root(db, make_user)
    assert [n.id for n in await repo.load_nodes(db, session.id)] == [root.id, tool.id]
    assert [n.id for n in await repo.load_nodes(db, other_session.id)] == [other_root.id]


async def test_node_created_at_comes_from_the_db_clock(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    before = await db_now(db)
    appended = [
        await repo.append_node(db, node(session.id, step.id, root.id, "tool")) for _ in range(3)
    ]
    assert all(n.created_at >= before for n in appended)
    stamps = [n.created_at for n in appended]
    assert stamps == sorted(stamps) and len(set(stamps)) == 3
    assert [n.id for n in await repo.load_nodes(db, session.id)] == [
        root.id,
        *(n.id for n in appended),
    ]


async def test_append_node_refuses_root(db: AsyncSession, make_user: MakeUser) -> None:
    session, _ = await with_root(db, make_user)
    with pytest.raises(repo.StoreError, match="root"):
        await repo.append_node(db, node(session.id, None, None, "root"))
    bad = node(session.id, uuid4(), None, "tool").model_copy(update={"step_id": None})
    with pytest.raises(repo.StoreError):
        await repo.append_node(db, bad)
    # The unique index stays as the backstop against a second root.
    with pytest.raises(IntegrityError, match="uq_graph_nodes_one_root"):
        async with db.begin_nested():
            await db.execute(
                text(
                    "INSERT INTO graph_nodes (session_id, kind, model) VALUES (:sid, 'root', 'm')"
                ),
                {"sid": session.id},
            )


async def test_append_node_needs_a_running_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    queued = await new_step(db, session, root.id, start=False)
    with pytest.raises(repo.StepStateError, match="queued"):
        await repo.append_node(db, node(session.id, queued.id, root.id, "tool"))

    done = await new_step(db, session, root.id)
    await repo.close_step(db, done.id, "done", node(session.id, done.id, root.id, "waypoint"))
    with pytest.raises(repo.StepStateError, match="done"):
        await repo.append_node(db, node(session.id, done.id, root.id, "tool"))

    with pytest.raises(repo.NotFoundError):
        await repo.append_node(db, node(session.id, uuid4(), root.id, "tool"))

    other, _ = await with_root(db, make_user)
    running = await new_step(db, session, root.id)
    with pytest.raises(repo.StoreError, match="another session"):
        await repo.append_node(db, node(other.id, running.id, None, "tool"))
    assert [n.id for n in await repo.load_nodes(db, session.id)] == [
        root.id,
        *(n.id for n in await repo.step_nodes(db, done.id)),
    ]


async def test_a_node_cannot_be_its_own_parent(db: AsyncSession, make_user: MakeUser) -> None:
    # The parent FK accepts a self-reference, and root_path would loop on it.
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    for kind, call in (
        ("tool", lambda n: repo.append_node(db, n)),
        ("waypoint", lambda n: repo.close_step(db, step.id, "done", n)),
    ):
        loop = node(session.id, step.id, None, kind)
        loop = loop.model_copy(update={"parent_id": loop.id})
        with pytest.raises(repo.StoreError, match="own parent"):
            await call(loop)
    assert await repo.step_nodes(db, step.id) == []


async def test_step_nodes_and_children(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    a = await new_step(db, session, root.id)
    b = await new_step(db, session, root.id)
    a1 = await repo.append_node(db, node(session.id, a.id, root.id, "tool"))
    b1 = await repo.append_node(db, node(session.id, b.id, root.id, "tool"))
    a2 = await repo.append_node(db, node(session.id, a.id, a1.id, "tool"))

    assert [n.id for n in await repo.step_nodes(db, a.id)] == [a1.id, a2.id]
    assert [n.id for n in await repo.step_nodes(db, b.id)] == [b1.id]
    assert [n.id for n in await repo.children(db, root.id)] == [a1.id, b1.id]
    assert [n.id for n in await repo.children(db, a1.id)] == [a2.id]
    assert await repo.children(db, a2.id) == []


async def test_root_path_excludes_sibling_branches(db: AsyncSession, make_user: MakeUser) -> None:
    # root -> w1 -> {left: l1 -> l2, right: r1 -> r2}
    session, root = await with_root(db, make_user)
    s1 = await new_step(db, session, root.id)
    w1 = node(session.id, s1.id, root.id, "waypoint")
    await repo.close_step(db, s1.id, "done", w1)

    left = await new_step(db, session, w1.id)
    right = await new_step(db, session, w1.id)
    l1 = await repo.append_node(db, node(session.id, left.id, w1.id, "tool"))
    r1 = await repo.append_node(db, node(session.id, right.id, w1.id, "tool"))
    l2 = node(session.id, left.id, l1.id, "waypoint")
    r2 = node(session.id, right.id, r1.id, "waypoint")
    await repo.close_step(db, left.id, "done", l2)
    await repo.close_step(db, right.id, "done", r2)

    assert [n.id for n in await repo.root_path(db, l2.id)] == [root.id, w1.id, l1.id, l2.id]
    assert [n.id for n in await repo.root_path(db, r2.id)] == [root.id, w1.id, r1.id, r2.id]
    assert [n.id for n in await repo.root_path(db, w1.id)] == [root.id, w1.id]
    assert [n.id for n in await repo.root_path(db, root.id)] == [root.id]
    assert await repo.root_path(db, uuid4()) == []


# --- purge ---------------------------------------------------------------------------


async def test_purge(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    await repo.close_step(db, step.id, "done", node(session.id, step.id, root.id, "waypoint"))
    keep, keep_root = await with_root(db, make_user)

    assert await repo.purge(db, keep.owner_id, [session.id]) == 0  # not that owner's
    assert await repo.purge(db, session.owner_id, [session.id, keep.id]) == 1
    assert await repo.load_nodes(db, session.id) == []
    assert await repo.open_steps(db) == []
    assert [n.id for n in await repo.load_nodes(db, keep.id)] == [keep_root.id]
    assert await repo.purge(db, session.owner_id, []) == 0
    # A steer racing a purge finds the session gone (not a raw FK error).
    with pytest.raises(repo.NotFoundError, match="session"):
        await new_step(db, session, None, start=False)


# --- branch integrity ----------------------------------------------------------------


async def test_nodes_attach_only_to_their_own_branch(db: AsyncSession, make_user: MakeUser) -> None:
    # root -> w1 (step s1); two sibling steps off w1.
    session, root = await with_root(db, make_user)
    s1 = await new_step(db, session, root.id)
    _, w1 = await repo.close_step(db, s1.id, "done", node(session.id, s1.id, root.id, "waypoint"))
    left = await new_step(db, session, w1.id)
    right = await new_step(db, session, w1.id)
    l1 = await repo.append_node(db, node(session.id, left.id, w1.id, "tool"))
    await repo.append_node(db, node(session.id, left.id, l1.id, "tool"))  # same step: fine

    refused = "parent must be"
    with pytest.raises(repo.StoreError, match=refused):  # a sibling branch's node
        await repo.append_node(db, node(session.id, right.id, l1.id, "tool"))
    with pytest.raises(repo.StoreError, match=refused):  # the root, but the step is off w1
        await repo.append_node(db, node(session.id, right.id, root.id, "tool"))
    with pytest.raises(repo.StoreError, match="needs a parent"):
        await repo.append_node(db, node(session.id, right.id, None, "tool"))
    with pytest.raises(repo.StoreError, match=refused):  # final node on a sibling branch
        await repo.close_step(db, right.id, "done", node(session.id, right.id, l1.id, "waypoint"))
    with pytest.raises(repo.StoreError, match=refused):  # an unknown node
        await repo.append_node(db, node(session.id, right.id, uuid4(), "tool"))
    assert await repo.step_nodes(db, right.id) == []


async def test_overview_step_hangs_off_the_root(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    overview = await new_step(db, session, None)
    first = await repo.append_node(db, node(session.id, overview.id, root.id, "tool"))
    assert first.parent_id == root.id

    _, err = await repo.mark_interrupted(db, overview.id)
    assert err.parent_id == first.id

    # An Overview step with no nodes yet: the error node hangs off the root.
    other, other_root = await with_root(db, make_user)
    queued = await new_step(db, other, None, start=False)
    _, err = await repo.mark_interrupted(db, queued.id)
    assert err.parent_id == other_root.id


async def test_one_overview_step_per_session(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    first = await new_step(db, session, None, wedge="overview")
    with pytest.raises(repo.StoreError, match="already has an Overview step"):
        await new_step(db, session, None, wedge="overview")
    await new_step(db, session, root.id)  # other wedges are not limited
    other, _ = await with_root(db, make_user)
    await new_step(db, other, None, wedge="overview")  # one per session, not one in total
    assert len(await repo.open_steps(db)) == 3
    # An errored Overview no longer counts: it may be retried.
    await repo.close_step(db, first.id, "error", node(session.id, first.id, root.id, "error"))
    await new_step(db, session, None, wedge="overview")


async def test_create_step_parent_in_another_session(db: AsyncSession, make_user: MakeUser) -> None:
    session, _ = await with_root(db, make_user)
    _, other_root = await with_root(db, make_user)
    with pytest.raises(repo.StoreError, match="does not exist in that session"):
        await new_step(db, session, other_root.id)
    with pytest.raises(repo.StoreError, match="does not exist in that session"):
        await new_step(db, session, uuid4())
    assert await repo.open_steps(db) == []


# --- cycles --------------------------------------------------------------------------


async def _insert_raw(db: AsyncSession, sql: str, **params: Any) -> None:
    async with db.begin_nested():
        await db.execute(text(sql), params)


async def test_self_parent_is_refused_by_the_database(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    nid = uuid4()
    with pytest.raises(IntegrityError, match="ck_graph_nodes_parent_not_self"):
        await _insert_raw(
            db,
            "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, error, model)"
            " VALUES (:id, :sid, :st, :id, 'error', 'x', 'm')",
            id=nid,
            sid=session.id,
            st=step.id,
        )


async def test_root_path_detects_a_cycle(db: AsyncSession, make_user: MakeUser) -> None:
    # One multi-row INSERT as ahoy_app: the FKs are checked at the end of the statement, so
    # a -> b -> a is accepted by the database. root_path must stop and refuse it.
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    a, b = uuid4(), uuid4()
    await _insert_raw(
        db,
        "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, error, model)"
        " VALUES (:a, :sid, :st, :b, 'error', 'x', 'm'), (:b, :sid, :st, :a, 'error', 'x', 'm')",
        a=a,
        b=b,
        sid=session.id,
        st=step.id,
    )
    with pytest.raises(repo.StoreError, match="cycle"):
        await repo.root_path(db, a)


# --- read transactions ---------------------------------------------------------------


async def test_reads_end_their_transaction(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await with_root(db, make_user)
    step = await new_step(db, session, root.id)
    for read in (
        repo.open_steps(db),
        repo.load_nodes(db, session.id),
        repo.step_nodes(db, step.id),
        repo.children(db, root.id),
        repo.root_path(db, root.id),
    ):
        await read
        assert not db.in_transaction()


async def test_reads_leave_the_connection_idle(test_database: URL) -> None:
    # A real pooled connection outside the test transaction, watched from a second engine.
    # One pooled connection, so the session gets the same backend for every transaction.
    engine = make_engine(test_database, pool_size=1, max_overflow=0)
    watch = make_engine(test_database, poolclass=NullPool)
    try:
        async with make_sessionmaker(engine)() as reader:
            pid = (await reader.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            await reader.commit()
            await repo.load_nodes(reader, uuid4())
            assert (await reader.execute(text("SELECT pg_backend_pid()"))).scalar_one() == pid
            await reader.commit()
            await repo.root_path(reader, uuid4())
            async with watch.connect() as watcher:
                state = (
                    await watcher.execute(
                        text("SELECT state FROM pg_stat_activity WHERE pid = :p"), {"p": pid}
                    )
                ).scalar_one()
            assert state == "idle"
    finally:
        await engine.dispose()
        await watch.dispose()


# --- purge retry ---------------------------------------------------------------------


class _Deadlock(Exception):
    sqlstate = repo.DEADLOCK_DETECTED


async def test_purge_retries_once_on_deadlock(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _ = await with_root(db, make_user)
    write = repo._write
    calls = {"n": 0}

    async def flaky(db_: AsyncSession, work: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise DBAPIError("SELECT purge_sessions(...)", None, _Deadlock())
        return await write(db_, work)

    monkeypatch.setattr(repo, "_write", flaky)
    assert await repo.purge(db, session.owner_id, [session.id]) == 1
    assert calls["n"] == 2


async def test_purge_does_not_retry_other_errors(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    async def failing(db_: AsyncSession, work: Any) -> Any:
        calls["n"] += 1
        raise DBAPIError("SELECT purge_sessions(...)", None, Exception("other"))

    monkeypatch.setattr(repo, "_write", failing)
    with pytest.raises(DBAPIError):
        await repo.purge(db, uuid4(), [uuid4()])
    assert calls["n"] == 1


async def test_check_constraint_names_match_the_migration(db: AsyncSession) -> None:
    rows = await db.execute(
        text(
            "SELECT conrelid::regclass::text, conname FROM pg_constraint"
            " WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
        )
    )
    in_db = {(table, name) for table, name in rows.all()}

    def full(table: str, name: str) -> str:  # the "ck" naming convention, once applied
        prefix = f"ck_{table}_"
        return name if name.startswith(prefix) else prefix + name

    in_models = {
        (table.name, full(table.name, str(c.name)))
        for table in Base.metadata.tables.values()
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    }
    assert in_models == in_db
    assert ("graph_nodes", "ck_graph_nodes_parent_not_self") in in_db
