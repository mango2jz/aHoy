"""T28/T48: per-user quotas (429 before anything is written) and the FIFO step queue (P1-P3),
with the Intake and Overview steps that start without a steer.

Runs on committed rows with the real sessionmaker (the `env` fixture of test_api_steer),
because requests and the runner run concurrently; the concurrent-steer test needs two real
connections to Postgres. Small limits are set on the runner (`env.runner.limits`).
"""

import asyncio
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

import test_api_steer
from ahoy.config import Settings
from ahoy.epistemic.claims import OverviewStepSpec
from ahoy.harness import limits
from ahoy.harness.limits import Limits
from ahoy.harness.loop import ERR_CANCELLED
from ahoy.harness.runner import OVERVIEW_INSTRUCTION
from ahoy.harness.schemas import GraphNode, Session, Step, User
from ahoy.store import repo
from ahoy.store.models import GraphNodeRow, SessionRow, StepRow
from test_api_steer import (
    CSRF,
    PUBLIC,
    WAIT,
    Env,
    Gate,
    answer,
    steer,
    until,
)

pytestmark = pytest.mark.db

sm = test_api_steer.sm
env = test_api_steer.env


# --- helpers ----------------------------------------------------------------------------


async def count(env: Env, model: Any, *where: Any) -> int:
    async with env.sm() as db:
        return int(
            (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
        )


async def user_rows(env: Env, user: User) -> tuple[int, int, int]:
    """(sessions owned, steps steered, nodes in owned sessions)."""
    owned = select(SessionRow.id).where(SessionRow.owner_id == user.id)
    return (
        await count(env, SessionRow, SessionRow.owner_id == user.id),
        await count(env, StepRow, StepRow.steered_by == user.id),
        await count(env, GraphNodeRow, GraphNodeRow.session_id.in_(owned)),
    )


YESTERDAY = "date_trunc('day', now(), 'UTC') - interval '1 second'"
FILLER_SQL = (
    "INSERT INTO steps (session_id, parent_node_id, steered_by, wedge, instruction,"
    " mode, provider, model, status, created_at)"
    " SELECT :sid, n.id, :uid, 'deeper', 'filler', 'safe', 'mock', 'mock', 'done', {when}"
    " FROM generate_series(1, :n), graph_nodes n WHERE n.session_id = :sid AND n.kind = 'root'"
)


async def filler_steps(env: Env, session: Session, n: int, *, yesterday: bool = False) -> None:
    """`n` closed steps of the session's owner, created today or just before 00:00 UTC."""
    when = YESTERDAY if yesterday else "clock_timestamp()"
    sql = FILLER_SQL.replace("{when}", when)  # one of two constants, never input
    async with env.sm() as db:
        await db.execute(text(sql), {"sid": session.id, "uid": session.owner_id, "n": n})
        await db.commit()


async def hold(env: Env, client: Any, session: Session, parent: GraphNode, name: str) -> Gate:
    """Steer a step that waits at a gate once it runs; returns the gate (not yet reached)."""
    gate = Gate()
    env.providers.add(name, gate, answer(name))
    resp = await steer(client, session.id, parent.id, name)
    assert resp.status_code == 201, resp.text
    return gate


async def reached(*gates: Gate) -> None:
    for gate in gates:
        await asyncio.wait_for(gate.reached.wait(), WAIT)


async def get_step(env: Env, step_id: UUID) -> Step:
    return await env.step(step_id)


def record_starts(env: Env) -> list[str]:
    """The instructions of the steps, in the order their provider was built (= started)."""
    order: list[str] = []
    inner = env.runner.provider_for

    def provider_for(step: Step) -> Any:
        order.append(step.instruction)
        return inner(step)

    env.runner.provider_for = provider_for
    return order


async def setup(env: Env, name: str = "alice") -> tuple[Any, User, Session, GraphNode]:
    """A ready session with its Intake and Overview steps done (2 steps today)."""
    client = await env.client(name)
    user = await env.user(client)
    session = await env.session(user)
    overview = await env.intake_then_overview(session, user)
    return client, user, session, overview


async def start_intake(env: Env, owner: User) -> Session:
    session = await env.session(owner)
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    return session


async def wedge_step(env: Env, session: Session, wedge: str) -> Step:
    async with env.sm() as db:
        row = (
            await db.execute(
                select(StepRow.id).where(StepRow.session_id == session.id, StepRow.wedge == wedge)
            )
        ).scalar_one()
    return await env.step(row)


async def submit_overview(env: Env, session: Session, owner: User) -> Step:
    """What `POST /intake` (T49) does: insert the Overview step, then queue it."""
    async with env.sm() as db:
        step = await repo.submit_intake(
            db,
            session_id=session.id,
            owner_id=owner.id,
            marks=[],
            added=[],
            goal=None,
            overview=OverviewStepSpec(OVERVIEW_INSTRUCTION, "safe", "mock", "mock"),
        )
        await env.runner.submit_existing(db, step.id)
    return step


# --- quotas -----------------------------------------------------------------------------


def test_limits_come_from_settings() -> None:
    settings = Settings(
        _env_file=None,
        max_concurrent_steps=3,
        user_max_running_steps=4,
        user_max_daily_steps=5,
        user_max_sessions=6,
    )
    assert Limits.from_settings(settings) == Limits(3, 4, 5, 6)


async def test_third_concurrent_steer_is_429_and_creates_nothing(env: Env) -> None:
    alice, owner, session, overview = await setup(env)
    gates = [await hold(env, alice, session, overview, f"hold {i}") for i in range(2)]
    await reached(*gates)
    before = await user_rows(env, owner)

    resp = await steer(alice, session.id, overview.id, "third")
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "running_limit"
    assert resp.json()["detail"]["message"]
    assert await user_rows(env, owner) == before
    for gate in gates:
        gate.release.set()
    await env.runner.drain()
    assert (await steer(alice, session.id, overview.id, "after")).status_code == 201


async def test_201st_daily_steer_is_429_yesterday_does_not_count(env: Env) -> None:
    alice, owner, session, overview = await setup(env)  # Intake + Overview: 2 steps today
    await filler_steps(env, session, 300, yesterday=True)
    await filler_steps(env, session, 197)  # 199 today
    assert (await steer(alice, session.id, overview.id, "200th")).status_code == 201
    await env.runner.drain()
    before = await user_rows(env, owner)

    resp = await steer(alice, session.id, overview.id, "201st")
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "quota_exceeded"
    assert await user_rows(env, owner) == before


async def test_session_creation_needs_two_steps_left(env: Env) -> None:
    alice, owner, session, _overview = await setup(env)  # Intake + Overview: 2 steps today
    await filler_steps(env, session, 197)  # 1 left
    before = await user_rows(env, owner)

    resp = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "quota_exceeded"
    assert await user_rows(env, owner) == before

    env.runner.limits = Limits(user_max_daily_steps=201)  # 2 left
    resp = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert resp.status_code == 201, resp.text


async def test_sessions_without_intake_and_overview_reserve_two_steps(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session still preparing has no Intake or Overview row yet; it holds 2 steps of
    today's quota, so a second create or a steer cannot spend them."""
    alice, owner, session, overview = await setup(env)  # 2 steps today
    await filler_steps(env, session, 195)  # 197 used, 3 left
    monkeypatch.setattr(env.app.state.preparer, "start", lambda _s: None)  # stays preparing
    first = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert first.status_code == 201, first.text  # 197 used + 2 reserved: 1 left
    before = await user_rows(env, owner)
    second = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert second.status_code == 429
    assert second.json()["detail"]["reason"] == "quota_exceeded"
    assert await user_rows(env, owner) == before

    await filler_steps(env, session, 1)  # 198 used + 2 reserved
    before = await user_rows(env, owner)
    resp = await steer(alice, session.id, overview.id, "over")
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "quota_exceeded"
    assert await user_rows(env, owner) == before
    assert (await alice.get("/api/me")).json()["quota"]["steps_left_today"] == 0


async def test_51st_session_is_429(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    for _ in range(50):
        await env.session(owner)
    before = await user_rows(env, owner)

    resp = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "session_limit"
    assert await user_rows(env, owner) == before


async def test_two_concurrent_steers_at_count_one_admit_exactly_one(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two admissions on two connections, in two sessions of one user, both count 1 running
    step unless the user's lock serializes check + insert; the delay after the count lets
    the other slip in if it could. (Two steps of one session are already serialized by the
    session row lock, so the sessions differ.)"""
    alice, owner, session, overview = await setup(env)
    other = await env.session(owner)
    other_overview = await env.intake_then_overview(other, owner)
    gate = await hold(env, alice, session, overview, "running")
    await reached(gate)
    real = limits.running_steps
    counted: list[int] = []

    async def slow_running_steps(db: AsyncSession, user_id: UUID) -> int:
        n = await real(db, user_id)
        counted.append(n)
        await asyncio.sleep(0.3)
        return n

    monkeypatch.setattr(limits, "running_steps", slow_running_steps)

    async def admit(name: str, session: Session, parent: GraphNode) -> str:
        env.providers.add(name, answer(name))
        async with env.sm() as db:
            try:
                await env.runner.admit(
                    db, session, owner, parent_node_id=parent.id, wedge="deeper", instruction=name
                )
            except limits.QuotaError as exc:
                return exc.reason
        return "admitted"

    results = await asyncio.gather(admit("a", session, overview), admit("b", other, other_overview))
    assert sorted(results) == ["admitted", "running_limit"]
    assert sorted(counted) == [1, 2]  # the second count saw the first one's step
    gate.release.set()
    await env.runner.drain()
    # 2 Intakes + 2 Overviews + 2
    assert await count(env, StepRow, StepRow.steered_by == owner.id) == 6


# --- the queue --------------------------------------------------------------------------


@pytest.mark.parametrize("wedge", ["intake", "overview"])
async def test_unsteered_step_at_running_limit_is_queued_then_starts(env: Env, wedge: str) -> None:
    """Intake and Overview steps are never refused for the running limit: they wait queued
    and start when the owner has a free slot."""
    alice, owner, session, overview = await setup(env)
    second = await env.session(owner)
    if wedge == "overview":
        await env.intake(second, owner)  # its intake node, before the limit is reached
    gates = [await hold(env, alice, session, overview, f"hold {i}") for i in range(2)]
    await reached(*gates)

    if wedge == "intake":
        async with env.sm() as db:
            await env.runner.start_intake(db, second, owner)  # not refused
    else:
        await submit_overview(env, second, owner)  # not refused
    step = await wedge_step(env, second, wedge)
    assert step.status == "queued"
    assert env.runner.queued(second.id) == [step.id]
    assert env.runner.tasks(second.id) == []
    assert (await alice.get("/api/me")).json()["quota"]["running_steps"] == 2  # not 3

    gates[0].release.set()
    await until(lambda: env.runner.queued(second.id) == [])
    gates[1].release.set()
    await env.runner.drain()
    assert (await get_step(env, step.id)).status == "done"


async def test_queued_captain_steps_count_toward_the_running_limit(env: Env) -> None:
    """P1: a queued captain step counts (one global slot: the second steer waits), so the
    third steer is refused; a queued Intake step of the same owner does not count."""
    alice, owner, session, overview = await setup(env)
    env.runner.limits = Limits(max_concurrent_steps=1)
    gate = await hold(env, alice, session, overview, "running")
    await reached(gate)
    env.providers.add("waiting", answer("waiting"))
    assert (await steer(alice, session.id, overview.id, "waiting")).status_code == 201
    assert len(env.runner.queued()) == 1

    resp = await steer(alice, session.id, overview.id, "third")
    assert resp.status_code == 429
    assert resp.json()["detail"]["reason"] == "running_limit"
    async with env.sm() as db:
        assert await limits.running_steps(db, owner.id) == 2

    await start_intake(env, owner)  # queued behind the global slot, not counted
    async with env.sm() as db:
        assert await limits.running_steps(db, owner.id) == 2
        await db.commit()
    gate.release.set()
    await env.runner.drain()


async def test_reservation_counts_missing_intake_and_overview(env: Env) -> None:
    """Per non-failed session: 1 step while it has no Overview step, plus 1 while it has no
    Intake step either (any status); a failed session reserves nothing."""
    alice = await env.client("alice")
    owner = await env.user(alice)

    async def reserved() -> int:
        async with env.sm() as db:
            n = await limits.reserved_steps(db, owner.id)
            await db.commit()
        return n

    session = await env.session(owner, status="preparing")
    assert await reserved() == 2
    await env.session(owner, status="failed")
    assert await reserved() == 2
    await env.intake(session, owner)  # done
    assert await reserved() == 1
    step = await submit_overview(env, session, owner)
    assert await reserved() == 0  # queued counts as present
    await env.runner.drain()
    assert (await get_step(env, step.id)).status == "done"
    assert await reserved() == 0

    failed_intake = await env.session(owner)
    env.providers.add("List the claims this source relies on or makes.", answer("wrong kind"))
    await env.intake(failed_intake, owner)  # a waypoint answer for an Intake: error node
    assert await reserved() == 1  # only its Overview: a retry is quota-checked (T49)

    pre_v6 = await env.session(owner)
    await env.overview(pre_v6, owner)  # an Overview and no Intake: needs neither
    assert await reserved() == 1


async def test_fifo_with_one_global_slot(env: Env) -> None:
    alice, owner, session, overview = await setup(env)
    env.runner.limits = Limits(max_concurrent_steps=1, user_max_running_steps=5)
    order = record_starts(env)
    first = await hold(env, alice, session, overview, "first")
    await reached(first)
    for name in ("second", "third", "fourth"):
        env.providers.add(name, answer(name))
        assert (await steer(alice, session.id, overview.id, name)).status_code == 201
    assert len(env.runner.queued()) == 3
    assert len(env.runner.tasks()) == 1

    first.release.set()
    await env.runner.drain()
    assert order == ["first", "second", "third", "fourth"]
    async with env.sm() as db:
        rows = await db.execute(
            select(StepRow.instruction, StepRow.started_at).where(StepRow.steered_by == owner.id)
        )
        steps = {name: started for name, started in rows.all()}  # noqa: C416
    assert steps["second"] < steps["third"] < steps["fourth"]


async def test_owner_at_limit_does_not_block_a_later_step(env: Env) -> None:
    """P3 skip-over: alice's queued Intake waits for her slot; bob's later steer starts."""
    alice, a_owner, a_session, a_overview = await setup(env, "alice")
    bob, _b_owner, b_session, b_overview = await setup(env, "bob")
    env.runner.limits = Limits(max_concurrent_steps=2, user_max_running_steps=1)
    a_gate = await hold(env, alice, a_session, a_overview, "alice holds")
    await reached(a_gate)
    a_second = await start_intake(env, a_owner)  # queued: alice is at her limit
    queued = await wedge_step(env, a_second, "intake")

    b_gate = await hold(env, bob, b_session, b_overview, "bob steers")
    await reached(b_gate)  # started although alice's older step is still queued
    assert env.runner.queued() == [queued.id]

    b_gate.release.set()
    a_gate.release.set()
    await env.runner.drain()
    assert (await get_step(env, queued.id)).status == "done"


@pytest.mark.parametrize("how", ["cancel_session", "shutdown"])
async def test_queued_step_is_closed_when_cancelled(env: Env, how: str) -> None:
    """A step that never started still ends in one error node (cancelled)."""
    alice, _owner, session, overview = await setup(env)
    env.runner.limits = Limits(max_concurrent_steps=1, user_max_running_steps=5)
    gate = await hold(env, alice, session, overview, "running")
    await reached(gate)
    resp = await steer(alice, session.id, overview.id, "waiting")
    queued = UUID(resp.json()["step_id"])
    assert env.runner.queued(session.id) == [queued]

    if how == "cancel_session":
        await env.runner.cancel_session(session.id)
    else:
        await env.runner.shutdown()
    assert env.runner.queued() == [] and env.runner.tasks() == []
    assert (await get_step(env, queued)).status == "error"
    assert [(n.kind, n.error) for n in await env.nodes(queued)] == [("error", ERR_CANCELLED)]


# --- /api/me ------------------------------------------------------------------------------


async def test_me_reports_quota(env: Env) -> None:
    alice, owner, session, overview = await setup(env)  # 2 steps today, 1 session
    gates = [await hold(env, alice, session, overview, f"hold {i}") for i in range(2)]
    await reached(*gates)
    await start_intake(env, owner)  # queued: counts today, not toward the running limit

    quota = (await alice.get("/api/me")).json()["quota"]
    assert quota == {
        "steps_left_today": 200 - 6,  # 2 + 2 held + the Intake + its Overview reserved
        "running_steps": 2,
        "max_running_steps": 2,
        "sessions": 2,
        "max_sessions": 50,
    }
    for gate in gates:
        gate.release.set()
    await env.runner.drain()
