"""T49: intake submission and dedicated Intake/Overview retries."""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

import test_api_steer
from ahoy.epistemic.claims import OverviewStepSpec
from ahoy.harness.limits import Limits, used_today
from ahoy.harness.runner import INTAKE_INSTRUCTION, overview_instruction
from ahoy.harness.schemas import Claim, GraphNode, Session, Step, User
from ahoy.providers.mock import demo_answer
from ahoy.store import repo
from ahoy.store.models import ClaimEventRow, ClaimRow, SessionRow, StepRow
from test_api_steer import CSRF, WAIT, Env, Gate, failed_step
from test_intake_step import doc_session, write_extracted

pytestmark = pytest.mark.db

sm = test_api_steer.sm
env = test_api_steer.env


def detail_reason(response: httpx.Response) -> str:
    return response.json()["detail"]["reason"]


def intake_url(session_id: UUID, suffix: str = "") -> str:
    return f"/api/sessions/{session_id}/intake{suffix}"


async def intake_data(env: Env, session: Session) -> tuple[GraphNode, list[Claim]]:
    async with env.sm() as db:
        steps = [
            step for step in await repo.session_steps(db, session.id) if step.wedge == "intake"
        ]
    [step] = steps[-1:]
    nodes = await env.nodes(step.id)
    intake = next(node for node in nodes if node.kind == "intake")
    async with env.sm() as db:
        rows = await db.execute(
            select(*ClaimRow.__table__.c)
            .where(ClaimRow.session_id == session.id, ClaimRow.origin == "intake_candidate")
            .order_by(ClaimRow.alias_no)
        )
        claims = [Claim.model_validate(dict(row._mapping)) for row in rows]
    return intake, claims


async def row_counts(env: Env, session_id: UUID) -> tuple[int, int, int]:
    async with env.sm() as db:
        steps = await db.scalar(
            select(func.count()).select_from(StepRow).where(StepRow.session_id == session_id)
        )
        claims = await db.scalar(
            select(func.count()).select_from(ClaimRow).where(ClaimRow.session_id == session_id)
        )
        events = await db.scalar(
            select(func.count())
            .select_from(ClaimEventRow)
            .where(ClaimEventRow.session_id == session_id)
        )
        return int(steps or 0), int(claims or 0), int(events or 0)


async def test_intake_skip_sets_submission_and_starts_one_overview(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    before_events = await row_counts(env, session.id)

    response = await alice.post(intake_url(session.id), headers=CSRF)

    assert response.status_code == 201, response.text
    assert set(response.json()) == {"step_id"}
    step = await env.step(UUID(response.json()["step_id"]))
    assert step.wedge == "overview" and step.parent_node_id is not None
    assert step.instruction == overview_instruction(session.source_kind)
    assert (await row_counts(env, session.id))[2] == before_events[2]
    async with env.sm() as db:
        row = await db.get(SessionRow, session.id)
        assert row is not None and row.intake_submitted_at is not None and row.goal is None
        overviews = [s for s in await repo.session_steps(db, session.id) if s.wedge == "overview"]
        assert len(overviews) == 1


async def test_intake_marks_added_claims_goal_and_overview_frame(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    intake, claims = await intake_data(env, session)
    selected = claims[:2]
    response = await alice.post(
        intake_url(session.id),
        headers=CSRF,
        json={
            "marks": [
                {"claim_id": str(selected[0].id), "mark": "known"},
                {"claim_id": str(selected[1].id), "mark": "unknown"},
            ],
            "added": [{"text": "My own claim", "mark": "unsure"}],
            "goal": "Understand the central idea",
        },
    )
    assert response.status_code == 201, response.text
    await env.runner.drain()
    overview = await env.step(UUID(response.json()["step_id"]))
    assert overview.wedge == "overview"
    assert set(overview.frame_claim_ids) >= {claim.id for claim in selected}
    async with env.sm() as db:
        row = await db.get(SessionRow, session.id)
        assert row is not None and row.goal == "Understand the central idea"
        events = (
            await db.execute(
                select(ClaimEventRow.kind, ClaimEventRow.claim_id).where(
                    ClaimEventRow.session_id == session.id
                )
            )
        ).all()
        [added] = (
            await db.execute(
                select(ClaimRow).where(
                    ClaimRow.session_id == session.id, ClaimRow.origin == "captain_added"
                )
            )
        ).scalars()
        assert set(events) == {
            ("declared_known", selected[0].id),
            ("declared_unknown", selected[1].id),
            ("declared_unsure", added.id),
        }
        assert added.text == "My own claim"
        assert added.origin_node_id == intake.id


@pytest.mark.parametrize(
    "body",
    [
        {"marks": [{"claim_id": str(UUID(int=0)), "mark": "known"}]},
        {"added": [{"text": "x", "mark": "known"}] * 11},
        {"added": [{"text": "x" * 301, "mark": "known"}]},
        {"goal": "x" * 301},
    ],
    ids=["unknown-claim", "too-many-added", "added-too-long", "goal-too-long"],
)
async def test_intake_rejects_invalid_payload_without_writes(
    env: Env, body: dict[str, Any]
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    before = await row_counts(env, session.id)

    response = await alice.post(intake_url(session.id), headers=CSRF, json=body)

    assert response.status_code == 422, response.text
    assert await row_counts(env, session.id) == before


async def test_intake_rejects_duplicate_claim_ids_without_writes(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    _node, claims = await intake_data(env, session)
    claim_id = str(claims[0].id)
    body = {"marks": [{"claim_id": claim_id, "mark": "known"}] * 2}
    before = await row_counts(env, session.id)

    response = await alice.post(intake_url(session.id), headers=CSRF, json=body)

    assert response.status_code == 422, response.text
    assert await row_counts(env, session.id) == before


async def test_intake_quota_is_checked_before_any_write(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    _node, claims = await intake_data(env, session)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used - 1, user_max_running_steps=10)
    before = await row_counts(env, session.id)
    response = await alice.post(
        intake_url(session.id),
        headers=CSRF,
        json={"marks": [{"claim_id": str(claims[0].id), "mark": "known"}]},
    )

    assert response.status_code == 429 and detail_reason(response) == "quota_exceeded"
    assert await row_counts(env, session.id) == before
    async with env.sm() as db:
        row = await db.get(SessionRow, session.id)
        assert row is not None and row.intake_submitted_at is None


async def test_intake_allows_last_reserved_daily_step(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used, user_max_running_steps=10)

    response = await alice.post(intake_url(session.id), headers=CSRF)

    assert response.status_code == 201, response.text
    assert (await env.step(UUID(response.json()["step_id"]))).wedge == "overview"


async def test_intake_second_submit_and_missing_node_are_conflicts(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await env.intake(session, owner)
    first = await alice.post(intake_url(session.id), headers=CSRF)
    assert first.status_code == 201, first.text
    before = await row_counts(env, session.id)
    second = await alice.post(intake_url(session.id), headers=CSRF)
    assert second.status_code == 409
    assert await row_counts(env, session.id) == before

    no_intake = await env.session(owner)
    missing = await alice.post(intake_url(no_intake.id), headers=CSRF)
    assert missing.status_code == 409
    async with env.sm() as db:
        row = await db.get(SessionRow, no_intake.id)
        assert row is not None and row.intake_submitted_at is None


async def test_intake_retry_after_failure_and_refuses_done_or_live(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    failed_session = await env.session(owner)
    failed = await failed_step(env, failed_session, None, wedge="intake")
    failure_view = await alice.get(f"/api/sessions/{failed_session.id}")
    assert failure_view.status_code == 200
    assert any(
        item["id"] == str(failed.id) and item["error"] == "interrupted"
        for item in failure_view.json()["steps"]
    )
    assert any(item["kind"] == "error" for item in failure_view.json()["nodes"])
    gate = Gate()
    env.providers.add(INTAKE_INSTRUCTION, gate, demo_answer("intake"))
    response = await alice.post(intake_url(failed_session.id, "/retry"), headers=CSRF)
    assert response.status_code == 201, response.text
    retried = await env.step(UUID(response.json()["step_id"]))
    assert retried.wedge == "intake"
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    live_response = await alice.post(intake_url(failed_session.id, "/retry"), headers=CSRF)
    assert live_response.status_code == 409
    gate.release.set()
    await env.runner.drain()

    done_session = await env.session(owner)
    await env.intake(done_session, owner)
    done_response = await alice.post(intake_url(done_session.id, "/retry"), headers=CSRF)
    assert done_response.status_code == 409


async def failed_overview(env: Env, session: Session, owner: User) -> Step:
    """Make the queued Overview step through the store, then simulate startup interruption."""
    await env.intake(session, owner)
    async with env.sm() as db:
        overview = await repo.submit_intake(
            db,
            session_id=session.id,
            owner_id=owner.id,
            marks=[],
            added=[],
            goal=None,
            overview=OverviewStepSpec(
                overview_instruction(session.source_kind), "safe", "mock", "mock"
            ),
        )
        overview, _error = await repo.mark_interrupted(db, overview.id)
    return overview


async def test_overview_retry_reuses_marks_and_rejects_pre_submit_or_live_or_done(
    env: Env,
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    not_submitted = await env.session(owner)
    before = await alice.post(f"/api/sessions/{not_submitted.id}/overview/retry", headers=CSRF)
    assert before.status_code == 409
    assert detail_reason(before) == "intake_not_submitted"

    session = await env.session(owner)
    await env.intake(session, owner)
    intake_node, claims = await intake_data(env, session)
    gate = Gate()
    env.providers.add(overview_instruction(session.source_kind), gate, demo_answer("overview"))
    submitted = await alice.post(
        intake_url(session.id),
        headers=CSRF,
        json={
            "marks": [{"claim_id": str(claims[0].id), "mark": "known"}],
            "goal": "Keep my goal",
        },
    )
    assert submitted.status_code == 201, submitted.text
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    overview_id = UUID(submitted.json()["step_id"])
    async with env.sm() as db:
        old, _error = await repo.mark_interrupted(db, overview_id)
    gate.release.set()
    await env.runner.drain()
    old = await env.step(overview_id)
    assert old.status == "interrupted"
    failed_session_view = await alice.get(f"/api/sessions/{session.id}")
    assert failed_session_view.status_code == 200
    failed_state = failed_session_view.json()
    assert any(
        item["id"] == str(old.id) and item["error"] == "interrupted"
        for item in failed_state["steps"]
    )
    assert any(item["kind"] == "error" for item in failed_state["nodes"])
    gate = Gate()
    env.providers.add(old.instruction, gate, demo_answer("overview"))
    retried = await alice.post(f"/api/sessions/{session.id}/overview/retry", headers=CSRF)
    assert retried.status_code == 201, retried.text
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    new = await env.step(UUID(retried.json()["step_id"]))
    assert new.wedge == "overview" and new.parent_node_id == intake_node.id
    assert claims[0].id in new.frame_claim_ids
    async with env.sm() as db:
        on_path = await repo.claims_on_path(db, session.id, new.parent_node_id)
        marked = next(item for item in on_path if item.claim.id == claims[0].id)
        assert marked.status == "declared_known"
    async with env.sm() as db:
        row = await db.get(SessionRow, session.id)
        assert row is not None and row.goal == "Keep my goal"
    live = await alice.post(f"/api/sessions/{session.id}/overview/retry", headers=CSRF)
    assert live.status_code == 409
    gate.release.set()
    await env.runner.drain()

    done_session = await env.session(owner)
    await env.intake_then_overview(done_session, owner)
    done = await alice.post(f"/api/sessions/{done_session.id}/overview/retry", headers=CSRF)
    assert done.status_code == 409


async def test_overview_retry_queues_at_running_limit(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await failed_overview(env, session, owner)
    initial_session = await env.session(owner)
    await env.intake(initial_session, owner)
    blocker_session = await env.session(owner)
    gate = Gate()
    env.providers.add(INTAKE_INSTRUCTION, gate, demo_answer("intake"))
    env.runner.limits = Limits(user_max_running_steps=1)
    async with env.sm() as db:
        await env.runner.start_intake(db, blocker_session, owner)
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    initial = await alice.post(intake_url(initial_session.id), headers=CSRF)
    assert initial.status_code == 201, initial.text
    initial_overview = await env.step(UUID(initial.json()["step_id"]))
    assert initial_overview.status == "queued"
    queued_retry = await alice.post(
        f"/api/sessions/{initial_session.id}/overview/retry", headers=CSRF
    )
    assert queued_retry.status_code == 409

    response = await alice.post(f"/api/sessions/{session.id}/overview/retry", headers=CSRF)

    assert response.status_code == 201, response.text
    queued = await env.step(UUID(response.json()["step_id"]))
    assert queued.status == "queued"
    gate.release.set()
    await env.runner.drain()
    assert (await env.step(queued.id)).status == "done"
    assert (await env.step(initial_overview.id)).status == "done"


async def test_document_overview_instruction_is_used_on_submit_and_retry(
    env: Env, tmp_path: Path
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await doc_session(env, owner)
    env.runner.doc_store_dir = tmp_path / "documents"
    write_extracted(env.runner.doc_store_dir, session.id)
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    await env.runner.drain()

    instruction = overview_instruction(session.source_kind)
    assert "document" in instruction.casefold()
    gate = Gate()
    env.providers.add(instruction, gate, demo_answer("overview"))
    submitted = await alice.post(intake_url(session.id), headers=CSRF)
    assert submitted.status_code == 201, submitted.text
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    old_id = UUID(submitted.json()["step_id"])
    old = await env.step(old_id)
    assert old.instruction == instruction
    async with env.sm() as db:
        await repo.mark_interrupted(db, old.id)
    gate.release.set()
    await env.runner.drain()

    retry_gate = Gate()
    env.providers.add(instruction, retry_gate, demo_answer("overview retry"))
    retried = await alice.post(f"/api/sessions/{session.id}/overview/retry", headers=CSRF)
    assert retried.status_code == 201, retried.text
    await asyncio.wait_for(retry_gate.reached.wait(), WAIT)
    retry_step = await env.step(UUID(retried.json()["step_id"]))
    assert retry_step.instruction == instruction
    retry_gate.release.set()
    await env.runner.drain()


async def test_intake_retry_quota_refusal_writes_nothing(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await failed_step(env, session, None, wedge="intake")
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used, user_max_running_steps=10)
    before = await row_counts(env, session.id)

    response = await alice.post(intake_url(session.id, "/retry"), headers=CSRF)

    assert response.status_code == 429 and detail_reason(response) == "quota_exceeded"
    assert await row_counts(env, session.id) == before


async def test_overview_retry_quota_refusal_writes_nothing(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    await failed_overview(env, session, owner)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used, user_max_running_steps=10)
    before = await row_counts(env, session.id)

    response = await alice.post(f"/api/sessions/{session.id}/overview/retry", headers=CSRF)

    assert response.status_code == 429 and detail_reason(response) == "quota_exceeded"
    assert await row_counts(env, session.id) == before


@pytest.mark.parametrize("wedge", ["intake", "overview"])
async def test_retry_quota_precedes_live_step_conflict(env: Env, wedge: str) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    if wedge == "intake":
        instruction = INTAKE_INSTRUCTION
        suffix = "/intake/retry"
    else:
        await env.intake(session, owner)
        instruction = overview_instruction(session.source_kind)
        suffix = "/overview/retry"
    gate = Gate()
    env.providers.add(instruction, gate, demo_answer(wedge))
    if wedge == "intake":
        async with env.sm() as db:
            await env.runner.start_intake(db, session, owner)
    else:
        submitted = await alice.post(intake_url(session.id), headers=CSRF)
        assert submitted.status_code == 201, submitted.text
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used, user_max_running_steps=10)
    before = await row_counts(env, session.id)

    response = await alice.post(f"/api/sessions/{session.id}{suffix}", headers=CSRF)

    assert response.status_code == 429 and detail_reason(response) == "quota_exceeded"
    assert await row_counts(env, session.id) == before
    gate.release.set()
    await env.runner.drain()


@pytest.mark.parametrize("wedge", ["intake", "overview"])
async def test_stale_retry_is_rejected_after_competing_attempt_fails(
    env: Env, monkeypatch: pytest.MonkeyPatch, wedge: str
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    if wedge == "intake":
        await failed_step(env, session, None, wedge="intake")
        route = intake_url(session.id, "/retry")
    else:
        await failed_overview(env, session, owner)
        route = f"/api/sessions/{session.id}/overview/retry"

    original_create_step = repo.create_step
    competed = False

    async def compete_then_create(db: Any, **kwargs: Any) -> Step:
        nonlocal competed
        if not competed:
            competed = True
            competing_kwargs = {**kwargs, "quota_check": None}
            async with env.sm() as competing_db:
                competing = await original_create_step(competing_db, **competing_kwargs)
                await repo.mark_interrupted(competing_db, competing.id)
        return await original_create_step(db, **kwargs)

    monkeypatch.setattr(repo, "create_step", compete_then_create)

    response = await alice.post(route, headers=CSRF)

    assert competed
    assert response.status_code == 409
    async with env.sm() as db:
        steps = await repo.session_steps(db, session.id)
    assert sum(step.wedge == wedge for step in steps) == 2


async def test_error_nodes_are_invalid_steer_parents_for_intake_and_overview(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    intake_session = await env.session(owner)
    intake_failed = await failed_step(env, intake_session, None, wedge="intake")
    [intake_error] = await env.nodes(intake_failed.id)
    intake_resp = await test_api_steer.steer(alice, intake_session.id, intake_error.id, "try again")
    assert intake_resp.status_code == 422
    assert detail_reason(intake_resp) == "bad_parent"

    overview_session = await env.session(owner)
    overview_failed = await failed_overview(env, overview_session, owner)
    [overview_error] = await env.nodes(overview_failed.id)
    overview_resp = await test_api_steer.steer(
        alice, overview_session.id, overview_error.id, "try again"
    )
    assert overview_resp.status_code == 422
    assert detail_reason(overview_resp) == "bad_parent"
