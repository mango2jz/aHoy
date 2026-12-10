"""Claim store calls (T42) against the real test database, connected as ahoy_app.

Intake node + candidate claims, intake submission, grading nodes with key-point claims and
check events, per-path claims, and alias numbers. The concurrency tests use two real
connections on committed data, removed afterwards through purge().
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool

from ahoy.epistemic.claims import (
    AddedClaim,
    CheckEvent,
    IntakeMark,
    KeyPointClaim,
    KeyPointRef,
    OverviewStepSpec,
)
from ahoy.harness.schemas import (
    CandidateClaim,
    Claim,
    GraphNode,
    Intake,
    KeyPoint,
    QuizAnswer,
    QuizWaypoint,
    Session,
    Step,
    Waypoint,
)
from ahoy.store import repo
from ahoy.store.db import make_engine, make_sessionmaker
from ahoy.store.models import ClaimEventRow, ClaimRow, SessionRow, StepRow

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
INTAKE = Intake(
    title="t",
    summary="s",
    claims=[
        CandidateClaim(text=f"Claim {i}.", kind="core", load_bearing=i == 0, refs=[])
        for i in range(5)
    ],
)
OVERVIEW = OverviewStepSpec(instruction="overview", mode="read_only", provider="mock", model="m")


def final(step: Step, kind: str = "waypoint") -> GraphNode:
    payload: dict[str, Any] = {"intake": INTAKE} if kind == "intake" else {"waypoint": WAYPOINT}
    return GraphNode.model_validate(
        {
            "id": uuid4(),
            "session_id": step.session_id,
            "step_id": step.id,
            "parent_id": None,  # the store hangs it at the step's tip
            "kind": kind,
            "mode": "read_only",
            "model": "m",
            "created_at": datetime.now(UTC),
            **payload,
        }
    )


async def running_step(db: AsyncSession, session: Session, parent: UUID | None, wedge: str) -> Step:
    return await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent,
        steered_by=session.owner_id,
        wedge=wedge,
        instruction="go",
        mode="read_only",
        provider="mock",
        model="m",
        status="running",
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
        model="m",
        status="ready",
    )


async def with_intake(db: AsyncSession, owner: UUID) -> tuple[Session, GraphNode, list[Claim]]:
    session, _root = await new_session(db, owner)
    step = await running_step(db, session, None, "intake")
    node, claims, position = await repo.insert_intake_node_with_claims(
        db, step.id, final(step, "intake")
    )
    assert position == 1  # the step's first node
    return session, node, claims


async def submit(db: AsyncSession, session: Session, marks: list[IntakeMark], **kw: Any) -> Step:
    return await repo.submit_intake(
        db,
        session_id=session.id,
        owner_id=session.owner_id,
        marks=marks,
        added=kw.pop("added", []),
        goal=kw.pop("goal", None),
        overview=OVERVIEW,
    )


async def counts(db: AsyncSession, session_id: UUID) -> tuple[int, int, int]:
    """(claims, claim events, steps) of the session."""

    async def n(table: Any) -> int:
        stmt = select(func.count()).select_from(table).where(table.session_id == session_id)
        return int((await db.execute(stmt)).scalar_one())

    return await n(ClaimRow), await n(ClaimEventRow), await n(StepRow)


async def submitted_at(db: AsyncSession, session_id: UUID) -> datetime | None:
    stmt = select(SessionRow.intake_submitted_at).where(SessionRow.id == session_id)
    value: datetime | None = (await db.execute(stmt)).scalar_one()
    return value


async def overview_waypoint(
    db: AsyncSession, session: Session, claims: list[Claim]
) -> tuple[GraphNode, Claim]:
    """Submit (first claim known), run the Overview to a waypoint; (waypoint, that claim)."""
    overview = await submit(db, session, [IntakeMark(claims[0].id, "known")])
    await repo.start_step(db, overview.id)
    _step, wp, _k = await repo.close_step_at_tip(db, overview.id, "done", final(overview))
    return wp, claims[0]


async def grade(
    db: AsyncSession,
    session: Session,
    parent: UUID,
    points: list[KeyPointClaim],
    events: list[CheckEvent],
    wedge: str = "quiz_answer",
) -> tuple[GraphNode, list[Claim], Any]:
    step = await running_step(db, session, parent, wedge)
    node, claims, stored, position = await repo.insert_grading_node(
        db, step.id, final(step), points, events
    )
    assert position == len(await repo.step_nodes(db, step.id))
    return node, claims, stored


def status_of(rows: list[Any], claim_id: UUID) -> str:
    return next(r.status for r in rows if r.claim.id == claim_id)


# --- intake ------------------------------------------------------------------------------


async def test_intake_node_writes_candidate_claims(db: AsyncSession, make_user: MakeUser) -> None:
    _session, node, claims = await with_intake(db, await make_user())
    assert node.kind == "intake"
    assert [c.alias_no for c in claims] == [1, 2, 3, 4, 5]
    assert {c.origin for c in claims} == {"intake_candidate"}
    assert {c.origin_node_id for c in claims} == {node.id}
    assert claims[0].load_bearing and not claims[1].load_bearing
    step = await repo.get_step(db, node.step_id or uuid4())
    assert step is not None and step.status == "done"
    assert (await repo.root_path(db, node.id))[0].kind == "root"


async def test_intake_node_needs_an_intake_step(db: AsyncSession, make_user: MakeUser) -> None:
    session, root = await new_session(db, await make_user())
    step = await running_step(db, session, root.id, "explain")
    with pytest.raises(repo.StoreError):
        await repo.insert_intake_node_with_claims(db, step.id, final(step, "intake"))
    assert await counts(db, session.id) == (0, 0, 1)


async def test_submit_intake(db: AsyncSession, make_user: MakeUser) -> None:
    session, node, claims = await with_intake(db, await make_user())
    marks = [IntakeMark(claims[0].id, "known"), IntakeMark(claims[2].id, "unknown")]
    step = await submit(
        db, session, marks, added=[AddedClaim("Mine.", "unsure")], goal="Understand it."
    )
    assert (step.wedge, step.parent_node_id, step.status) == ("overview", node.id, "queued")
    assert step.steered_by == session.owner_id
    stored = await repo.get_session(db, session.id)
    assert stored is not None and stored.goal == "Understand it."
    assert stored.intake_submitted_at is not None

    rows = await repo.claims_on_path(db, session.id, node.id)
    assert [r.claim.alias_no for r in rows] == [1, 2, 3, 4, 5, 6]
    added = rows[-1].claim
    assert (added.origin, added.kind, added.text) == ("captain_added", "captain", "Mine.")
    statuses = [r.status for r in rows]
    assert statuses == [
        "declared_known",
        "unassessed",
        "declared_unknown",
        "unassessed",
        "unassessed",
        "declared_unsure",
    ]
    events = [e for r in rows for e in r.events]
    assert len(events) == 3
    assert {(e.node_id, e.step_id, e.method, e.actor) for e in events} == {
        (node.id, None, "intake", "captain")
    }


async def test_second_submit_conflicts_and_writes_nothing(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, _node, claims = await with_intake(db, await make_user())
    await submit(db, session, [IntakeMark(claims[0].id, "known")], goal="first")
    before = await counts(db, session.id)
    with pytest.raises(repo.IntakeAlreadySubmitted):
        await submit(
            db, session, [IntakeMark(claims[1].id, "known")], added=[AddedClaim("x", "known")]
        )
    assert await counts(db, session.id) == before
    stored = await repo.get_session(db, session.id)
    assert stored is not None and stored.goal == "first"


@pytest.mark.parametrize("bad", ["foreign", "duplicate", "unknown"])
async def test_invalid_claim_ids_write_nothing(
    db: AsyncSession, make_user: MakeUser, bad: str
) -> None:
    owner = await make_user()
    session, _node, claims = await with_intake(db, owner)
    _other, _onode, other_claims = await with_intake(db, owner)
    marks = [IntakeMark(claims[0].id, "known")]
    if bad == "foreign":
        marks.append(IntakeMark(other_claims[0].id, "known"))
    elif bad == "duplicate":
        marks.append(IntakeMark(claims[0].id, "unsure"))
    else:
        marks.append(IntakeMark(uuid4(), "known"))
    before = await counts(db, session.id)
    with pytest.raises(repo.IntakeValidationError):
        await submit(db, session, marks, added=[AddedClaim("x", "known")], goal="g")
    assert await counts(db, session.id) == before
    assert await submitted_at(db, session.id) is None


async def test_another_sessions_captain_added_claim_is_refused(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, node, _claims = await with_intake(db, await make_user())
    await submit(db, session, [], added=[AddedClaim("Mine.", "known")])
    added = (await repo.claims_on_path(db, session.id, node.id))[-1].claim
    assert added.origin == "captain_added"
    # Only intake candidates may be marked; a captain_added claim id is refused.
    second, _n, _c = await with_intake(db, session.owner_id)
    with pytest.raises(repo.IntakeValidationError):
        await submit(db, second, [IntakeMark(added.id, "known")])


async def test_skip_writes_no_events(db: AsyncSession, make_user: MakeUser) -> None:
    session, node, _claims = await with_intake(db, await make_user())
    step = await submit(db, session, [])
    assert step.wedge == "overview" and step.parent_node_id == node.id
    assert await counts(db, session.id) == (5, 0, 2)
    assert await submitted_at(db, session.id) is not None
    assert {r.status for r in await repo.claims_on_path(db, session.id, node.id)} == {"unassessed"}


async def test_submit_needs_the_intake_node(db: AsyncSession, make_user: MakeUser) -> None:
    session, _root = await new_session(db, await make_user())
    with pytest.raises(repo.IntakeNodeMissing):
        await submit(db, session, [])
    assert await submitted_at(db, session.id) is None


async def test_submit_by_another_user_is_not_found(db: AsyncSession, make_user: MakeUser) -> None:
    session, _node, _claims = await with_intake(db, await make_user())
    with pytest.raises(repo.NotFoundError):
        await repo.submit_intake(
            db,
            session_id=session.id,
            owner_id=await make_user(),
            marks=[],
            added=[],
            goal=None,
            overview=OVERVIEW,
        )
    assert await submitted_at(db, session.id) is None


# --- checks and per-path status ----------------------------------------------------------


async def test_path_status_and_sibling_isolation(db: AsyncSession, make_user: MakeUser) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, known = await overview_waypoint(db, session, claims)

    # Branch A: a pass on the declared claim and on the waypoint's key point 0.
    kp0 = KeyPointClaim(wp.id, 0, "a.")
    a1, a1_claims, a1_events = await grade(
        db,
        session,
        wp.id,
        [kp0],
        [CheckEvent(known.id, "check_passed"), CheckEvent(kp0.ref, "check_passed")],
    )
    assert [c.alias_no for c in a1_claims] == [6]
    assert {(e.node_id, e.method, e.actor) for e in a1_events} == {
        (a1.id, "quiz_answer", "model_grader")
    }
    # Deeper in A: a second pass (another step) and a key-point claim of A's own waypoint.
    a2_point = KeyPointClaim(a1.id, 1, "b.")
    a2, _c, _e = await grade(
        db,
        session,
        a1.id,
        [a2_point],
        [CheckEvent(known.id, "check_passed")],
        wedge="explain_back",
    )
    # Branch B: nothing checked.
    b1, _c, _e = await grade(db, session, wp.id, [], [])

    on_a1 = await repo.claims_on_path(db, session.id, a1.id)
    on_a2 = await repo.claims_on_path(db, session.id, a2.id)
    on_b1 = await repo.claims_on_path(db, session.id, b1.id)
    assert status_of(on_a1, known.id) == "passed_once"
    assert status_of(on_a2, known.id) == "validated"
    assert status_of(on_b1, known.id) == "declared_known"
    # B sees only the intake declaration, never A's events.
    assert [e.kind for r in on_b1 if r.claim.id == known.id for e in r.events] == ["declared_known"]
    a2_claim = next(r.claim for r in on_a2 if r.claim.key_point_index == 1)
    assert a2_claim.origin_node_id == a1.id
    assert a2_claim.id not in {r.claim.id for r in on_b1}
    # The waypoint's key-point claim is on B's path too, but unassessed there.
    assert status_of(on_b1, a1_claims[0].id) == "unassessed"
    assert status_of(on_a1, a1_claims[0].id) == "passed_once"

    # A later failure on A's path challenges it.
    a3, _c, _e = await grade(db, session, a2.id, [], [CheckEvent(known.id, "check_failed")])
    assert status_of(await repo.claims_on_path(db, session.id, a3.id), known.id) == "challenged"


async def test_quiz_node_makes_key_point_claims_without_events(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, _known = await overview_waypoint(db, session, claims)
    points = [KeyPointClaim(wp.id, 0, "a."), KeyPointClaim(wp.id, 1, "b.")]
    _quiz, made, events = await grade(db, session, wp.id, points, [], wedge="quiz")
    assert [c.key_point_index for c in made] == [0, 1] and events == []
    # A second quiz on the same waypoint reuses them.
    _quiz2, again, _e = await grade(db, session, wp.id, points[::-1], [], wedge="quiz")
    assert [c.id for c in again] == [made[1].id, made[0].id]
    with pytest.raises(repo.StoreError):
        await grade(db, session, wp.id, [], [CheckEvent(made[0].id, "check_passed")], "quiz")


async def test_quiz_answer_step_persists_answers(db: AsyncSession, make_user: MakeUser) -> None:
    session, _intake, _claims = await with_intake(db, await make_user())
    answers = [QuizAnswer(question_id="q1", text="Because it keeps the branch isolated.")]
    stored = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=None,
        steered_by=session.owner_id,
        wedge="quiz_answer",
        instruction="Grade the captain's answers.",
        answers=answers,
        mode="read_only",
        provider="mock",
        model="m",
    )

    assert stored.answers == answers
    reloaded = await repo.get_step(db, stored.id)
    assert reloaded is not None and reloaded.answers == answers


async def test_grading_resolver_persists_harness_claim_ids_before_insert(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    parent, _known = await overview_waypoint(db, session, claims)
    step = await running_step(db, session, parent.id, "quiz")
    point = KeyPointClaim(parent.id, 0, "a.")
    quiz = QuizWaypoint.model_validate(
        WAYPOINT.model_dump()
        | {"quiz": [{"id": "q1", "target": {"key_point": 0}, "question": "What is first?"}]}
    )

    def resolve_node(node: GraphNode, claims_by_ref: Mapping[KeyPointRef, UUID]) -> GraphNode:
        assert isinstance(node.waypoint, QuizWaypoint)
        question = node.waypoint.quiz[0].model_copy(update={"claim_id": claims_by_ref[point.ref]})
        resolved = node.waypoint.model_copy(update={"quiz": [question]})
        return node.model_copy(update={"waypoint": resolved})

    node, made, events, _position = await repo.insert_grading_node(
        db,
        step.id,
        final(step).model_copy(update={"waypoint": quiz}),
        [point],
        [],
        resolve_node=resolve_node,
    )

    assert not events and len(made) == 1
    assert isinstance(node.waypoint, QuizWaypoint)
    assert node.waypoint.quiz[0].claim_id == made[0].id
    reloaded = await repo.get_node(db, node.id)
    assert reloaded is not None and reloaded.waypoint == node.waypoint


async def test_grading_node_rolls_back_claim_and_node_when_event_insert_fails(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    parent, _known = await overview_waypoint(db, session, claims)
    step = await running_step(db, session, parent.id, "explain_back")
    before = await counts(db, session.id)

    async def fail_event(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("test event insert failure")

    monkeypatch.setattr(repo, "_insert_claim_event", fail_event)

    point = KeyPointClaim(parent.id, 0, "a.")
    with pytest.raises(ValueError, match="event insert"):
        await repo.insert_grading_node(
            db,
            step.id,
            final(step),
            [point],
            [CheckEvent(point.ref, "check_passed")],
        )

    assert await counts(db, session.id) == before
    assert await repo.step_nodes(db, step.id) == []
    reloaded = await repo.get_step(db, step.id)
    assert reloaded is not None and reloaded.status == "running"


async def test_events_must_name_claims_on_the_path(db: AsyncSession, make_user: MakeUser) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, _known = await overview_waypoint(db, session, claims)
    a1, _c, _e = await grade(db, session, wp.id, [], [])
    _a2, a2_claims, _e = await grade(db, session, a1.id, [KeyPointClaim(a1.id, 0, "a.")], [])
    b1, _c, _e = await grade(db, session, wp.id, [], [])
    before = await counts(db, session.id)
    for points, events in (
        ([], [CheckEvent(a2_claims[0].id, "check_passed")]),  # a sibling branch's claim
        ([KeyPointClaim(a1.id, 0, "a.")], []),  # a key point off the path
        ([], [CheckEvent(KeyPointRef(wp.id, 0), "check_passed")]),  # not listed
        ([], [CheckEvent(uuid4(), "check_passed")]),  # no such claim
    ):
        with pytest.raises(repo.StoreError):
            await grade(db, session, b1.id, points, events)
    # Each refused call rolled back whole; only the open steps it created remain.
    claims_n, events_n, steps_n = await counts(db, session.id)
    assert (claims_n, events_n, steps_n) == (before[0], before[1], before[2] + 4)


async def test_alias_retry_after_a_lost_race(
    db: AsyncSession, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, _known = await overview_waypoint(db, session, claims)
    real = repo._next_alias_no
    calls: list[int] = []

    async def stale_first(db: AsyncSession, session_id: UUID) -> int:
        calls.append(1)
        return 1 if len(calls) == 1 else await real(db, session_id)  # 1 is taken

    monkeypatch.setattr(repo, "_next_alias_no", stale_first)
    _node, made, _e = await grade(db, session, wp.id, [KeyPointClaim(wp.id, 0, "a.")], [])
    assert len(calls) == 2 and made[0].alias_no == 6


@pytest.mark.parametrize("origin", ["captain_added", "key_point"])
async def test_only_intake_candidates_can_be_marked(
    db: AsyncSession, make_user: MakeUser, origin: str
) -> None:
    session, node, claims = await with_intake(db, await make_user())
    other = uuid4()
    await db.execute(
        text(
            "INSERT INTO claims (id, session_id, origin, origin_node_id, key_point_index,"
            " alias_no, text, kind, load_bearing)"
            " VALUES (:id, :sid, :origin, :node, :kp, 99, 'x', :kind, false)"
        ),
        {
            "id": other,
            "sid": session.id,
            "origin": origin,
            "node": node.id,
            "kp": 0 if origin == "key_point" else None,
            "kind": "key_point" if origin == "key_point" else "captain",
        },
    )
    await db.commit()
    before = await counts(db, session.id)
    with pytest.raises(repo.IntakeValidationError):
        await submit(db, session, [IntakeMark(claims[0].id, "known"), IntakeMark(other, "known")])
    assert await counts(db, session.id) == before
    assert await submitted_at(db, session.id) is None


async def test_a_claim_is_checked_once_per_grading_node(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, known = await overview_waypoint(db, session, claims)
    kp0 = KeyPointClaim(wp.id, 0, "a.")
    before = await counts(db, session.id)
    for points, events in (
        ([], [CheckEvent(known.id, "check_passed"), CheckEvent(known.id, "check_failed")]),
        ([kp0], [CheckEvent(kp0.ref, "check_passed"), CheckEvent(kp0.ref, "check_partial")]),
    ):
        with pytest.raises(repo.StoreError, match="more than once"):
            await grade(db, session, wp.id, points, events)
    claims_n, events_n, steps_n = await counts(db, session.id)
    assert (claims_n, events_n, steps_n) == (before[0], before[1], before[2] + 2)


async def test_key_points_belong_to_waypoints(db: AsyncSession, make_user: MakeUser) -> None:
    session, intake, claims = await with_intake(db, await make_user())
    wp, _known = await overview_waypoint(db, session, claims)
    before = await counts(db, session.id)
    with pytest.raises(repo.StoreError, match="waypoint"):
        await grade(db, session, wp.id, [KeyPointClaim(intake.id, 0, "a.")], [])
    assert (await counts(db, session.id))[:2] == before[:2]


async def test_close_step_at_tip_and_composites_share_positions(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, _intake, claims = await with_intake(db, await make_user())
    wp, _known = await overview_waypoint(db, session, claims)
    step = await running_step(db, session, wp.id, "quiz")
    tool = GraphNode.model_validate(
        {
            "id": uuid4(),
            "session_id": session.id,
            "step_id": step.id,
            "parent_id": wp.id,
            "kind": "tool",
            "tool": {"name": "list_dir", "args": {"path": "."}, "output": "a"},
            "model": "m",
            "created_at": datetime.now(UTC),
        }
    )
    await repo.append_node(db, tool)
    node, _c, _e, position = await repo.insert_grading_node(db, step.id, final(step), [], [])
    assert position == 2 and node.parent_id == tool.id
    with pytest.raises(repo.StepClosedError):
        await repo.insert_grading_node(db, step.id, final(step), [], [])


# --- concurrency (two real connections, committed data) ----------------------------------


@pytest.fixture
async def sm(test_database: URL) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = make_engine(test_database, poolclass=NullPool)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


@pytest.fixture
async def waypoint(
    sm: async_sessionmaker[AsyncSession],
) -> AsyncIterator[tuple[Session, GraphNode]]:
    """A committed session with an intake node and a done Overview waypoint; purged after."""
    async with sm() as db:
        uid = uuid4()
        await db.execute(
            text(
                "INSERT INTO users (id, github_id, github_login, avatar_url, settings)"
                " VALUES (:id, :g, :l, '', '{}'::jsonb)"
            ),
            {"id": uid, "g": uid.int % 10**12, "l": f"claims-{uid.hex[:8]}"},
        )
        await db.commit()
        session, _node, claims = await with_intake(db, uid)
        wp, _known = await overview_waypoint(db, session, claims)
    yield session, wp
    async with sm() as db:
        await repo.purge(db, uid, [session.id])
        await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
        await db.commit()


async def _grade_on(
    sm: async_sessionmaker[AsyncSession],
    session: Session,
    parent: UUID,
    points: list[KeyPointClaim],
) -> list[Claim]:
    async with sm() as db:
        step = await running_step(db, session, parent, "quiz_answer")
    async with sm() as db:
        _n, made, _e, _k = await repo.insert_grading_node(db, step.id, final(step), points, [])
    return made


async def settle(*tasks: Awaitable[Any]) -> list[Any]:
    return await asyncio.wait_for(asyncio.gather(*tasks), timeout=20)


async def test_concurrent_checks_share_one_claim_per_key_point(
    sm: async_sessionmaker[AsyncSession], waypoint: tuple[Session, GraphNode]
) -> None:
    session, wp = waypoint
    points = [KeyPointClaim(wp.id, 0, "a."), KeyPointClaim(wp.id, 1, "b.")]
    first, second = await settle(
        _grade_on(sm, session, wp.id, points), _grade_on(sm, session, wp.id, points)
    )
    assert [c.id for c in first] == [c.id for c in second]
    async with sm() as db:
        made = (
            await db.execute(
                select(ClaimRow.key_point_index).where(
                    ClaimRow.session_id == session.id, ClaimRow.origin == "key_point"
                )
            )
        ).scalars()
        assert sorted(made) == [0, 1]


async def test_concurrent_inserts_get_distinct_alias_numbers(
    sm: async_sessionmaker[AsyncSession], waypoint: tuple[Session, GraphNode]
) -> None:
    session, wp = waypoint
    results = await settle(
        *(_grade_on(sm, session, wp.id, [KeyPointClaim(wp.id, i, "k.")]) for i in range(4))
    )
    numbers = [made[0].alias_no for made in results]
    assert sorted(numbers) == [6, 7, 8, 9]  # five candidates came first
    async with sm() as db:
        rows = await repo.claims_on_path(db, session.id, wp.id)
    stable = {r.claim.id: r.claim.alias_no for r in rows}
    assert all(stable[made[0].id] == made[0].alias_no for made in results)
