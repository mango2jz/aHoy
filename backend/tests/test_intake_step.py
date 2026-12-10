"""T48: the Intake step, its intake node and claims, the `intake` event, and recovery.

Committed rows and the real runner, like test_api_steer (whose `env` fixture this reuses).
Mock provider and mock GitHub throughout.
"""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

import test_api_steer
from ahoy.epistemic.claims import OverviewStepSpec
from ahoy.harness.runner import INTAKE_INSTRUCTION, OVERVIEW_INSTRUCTION
from ahoy.harness.schemas import Session, Step, ToolTurn, TurnSchema, User
from ahoy.providers.base import Message, ProviderError
from ahoy.providers.mock import MockProvider, demo_answer, demo_script
from ahoy.sources.models import ExtractedDocument
from ahoy.store import repo
from ahoy.store.models import ClaimRow, StepRow
from ahoy.store.repo import StepStateError
from test_api_steer import (
    WAIT,
    Env,
    Gate,
    Scripted,
    done,
    events_url,
    kinds,
    list_dir,
    parse_sse,
    subscribe,
    until,
)

pytestmark = pytest.mark.db

sm = test_api_steer.sm
env = test_api_steer.env


async def intake_steps(env: Env, session: Session) -> list[Step]:
    async with env.sm() as db:
        return [s for s in await repo.session_steps(db, session.id) if s.wedge == "intake"]


async def candidate_claims(env: Env, session: Session) -> int:
    async with env.sm() as db:
        stmt = select(func.count()).where(
            ClaimRow.session_id == session.id, ClaimRow.origin == "intake_candidate"
        )
        return int((await db.execute(stmt)).scalar_one())


async def owner_of(env: Env, name: str = "alice") -> tuple[Any, User]:
    client = await env.client(name)
    return client, await env.user(client)


# --- ready -> Intake -> intake node --------------------------------------------------------


async def test_ready_session_gets_an_intake_node_with_claims_replayed(env: Env) -> None:
    alice, owner = await owner_of(env)
    session = await env.session(owner, status="preparing")
    await env.app.state.preparer.prepare(session)  # ready: the Intake step starts
    await env.runner.drain()

    [step] = await intake_steps(env, session)
    assert (step.parent_node_id, step.status, step.instruction) == (
        None,
        "done",
        INTAKE_INSTRUCTION,
    )
    nodes = await env.nodes(step.id)
    assert [n.kind for n in nodes] == ["tool", "intake"]
    intake = nodes[-1]
    assert intake.intake is not None and 5 <= len(intake.intake.claims) <= 12
    async with env.sm() as db:
        [root] = [n for n in await repo.load_nodes(db, session.id) if n.kind == "root"]
    assert nodes[0].parent_id == root.id  # hangs off the root
    assert await candidate_claims(env, session) == len(intake.intake.claims)
    async with env.sm() as db:
        origins = (
            await db.execute(
                select(ClaimRow.origin_node_id).where(ClaimRow.session_id == session.id)
            )
        ).scalars()
        assert set(origins) == {intake.id}

    # Replay after the step closed: the persisted intake event, then the stream ends.
    resp = await alice.get(events_url(step.id))
    events = parse_sse(resp.text)
    assert kinds(events) == [("status", "0"), ("tool_done", "2"), ("intake", "4")]
    assert events[0].data["status"] == "done"
    assert events[-1].data == {
        "seq": 4,
        "type": "intake",
        "node": events[-1].data["node"],
    }
    assert events[-1].data["node"]["id"] == str(intake.id)
    resumed = parse_sse((await alice.get(events_url(step.id), headers={"Last-Event-ID": "2"})).text)
    assert kinds(resumed) == [("status", "2"), ("intake", "4")]


async def test_intake_live_event_ends_the_stream(env: Env) -> None:
    alice, owner = await owner_of(env)
    session = await env.session(owner)
    gate = Gate()
    env.providers.add(INTAKE_INSTRUCTION, list_dir(), gate, demo_answer("intake"))  # type: ignore[arg-type]
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    [step] = await intake_steps(env, session)
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    stream = subscribe(env, alice, step.id)
    await until(lambda: env.app.state.bus.subscriber_count(step.id) == 1)
    gate.release.set()
    events = parse_sse((await done(stream)).text)
    assert [e.event for e in events][-1] == "intake"
    await env.runner.drain()


class Failing:
    name = "mock"
    model = "mock"

    async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
        raise ProviderError("the provider is down")


async def test_failed_intake_ends_in_one_error_node(env: Env) -> None:
    alice, owner = await owner_of(env)
    session = await env.session(owner)
    env.runner.provider_for = lambda step: Failing()
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    await env.runner.drain()

    [step] = await intake_steps(env, session)
    assert step.status == "error"
    [node] = await env.nodes(step.id)
    assert node.kind == "error" and node.error
    assert "down" not in node.error  # a fixed text, never the exception's
    assert await candidate_claims(env, session) == 0
    events = parse_sse((await alice.get(events_url(step.id))).text)
    assert kinds(events) == [("status", "0"), ("error", "2")]


async def test_repo_intake_has_no_shell(env: Env) -> None:
    """Read tools only: a `shell` call in an Intake step is refused like an unknown tool."""
    _alice, owner = await owner_of(env)
    session = await env.session(owner)
    shell = ToolTurn(action="tool", tool="shell", args={"command": "ls"}, why="look")
    script = env.providers.add(INTAKE_INSTRUCTION, shell, demo_answer("intake"))  # type: ignore[arg-type]
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    await env.runner.drain()

    [step] = await intake_steps(env, session)
    assert step.status == "done"
    assert [n.kind for n in await env.nodes(step.id)] == ["intake"]  # no tool, no blocked
    seen = "\n".join(m.text for m in script.calls[-1])
    assert "tool 'shell' is not available" in seen
    assert "list_dir, read_file, search" in seen


# --- recovery -------------------------------------------------------------------------


INTAKE_ROW_SQL = (
    "INSERT INTO steps (session_id, parent_node_id, steered_by, wedge, instruction,"
    " mode, provider, model, status, created_at)"
    " VALUES (:sid, NULL, :uid, 'intake', 'old intake', 'safe', 'mock', 'mock', :status,"
    " now() - make_interval(mins => :mins))"
)


async def intake_row(env: Env, session: Session, status: str, minutes_ago: int) -> None:
    """An Intake step row created `minutes_ago` minutes ago by the DB clock."""
    async with env.sm() as db:
        await db.execute(
            text(INTAKE_ROW_SQL),
            {"sid": session.id, "uid": session.owner_id, "status": status, "mins": minutes_ago},
        )
        await db.commit()


async def test_recovery_starts_one_intake_per_restart(env: Env) -> None:
    _alice, owner = await owner_of(env)
    crashed = await env.session(owner)  # its Intake was running 11 minutes ago
    await intake_row(env, crashed, "running", 11)
    failed_long_ago = await env.session(owner)
    await intake_row(env, failed_long_ago, "error", 11)
    never = await env.session(owner)  # ready, no Intake step at all
    done_long_ago = await env.session(owner)
    await intake_row(env, done_long_ago, "done", 11)
    failed_recently = await env.session(owner)
    await intake_row(env, failed_recently, "error", 9)
    preparing = await env.session(owner, status="preparing")
    failed = await env.session(owner, status="failed")

    # The new Intake of `crashed` stays running until the "second restart".
    gate = Gate()
    inner = env.runner.provider_for

    def provider_for(step: Step) -> Any:
        if step.session_id == crashed.id:
            return Scripted([gate, demo_answer("intake")])  # type: ignore[list-item]
        return inner(step)

    env.runner.provider_for = provider_for

    assert await env.runner.recover() == 1  # the running row
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    await until(lambda: len(env.runner.tasks()) == 1)  # the others have ended
    counts = {s.id: len(await intake_steps(env, s)) for s in (crashed, failed_long_ago, never)}
    assert counts == {crashed.id: 2, failed_long_ago.id: 2, never.id: 1}
    for s in (done_long_ago, failed_recently, preparing, failed):
        assert len(await intake_steps(env, s)) == (0 if s in (preparing, failed) else 1)
    old, new = await intake_steps(env, crashed)
    assert old.status == "interrupted" and new.status == "running"

    # A second restart within 10 minutes: the new step is interrupted, none is started.
    assert await env.runner.recover() == 1
    gate.release.set()
    await env.runner.drain()
    old, new = await intake_steps(env, crashed)
    assert (old.status, new.status) == ("interrupted", "interrupted")
    for s in (crashed, failed_long_ago, never):
        assert len(await intake_steps(env, s)) == counts[s.id]
    assert [s.status for s in await intake_steps(env, never)] == ["done"]

    # A third: still nothing (the live/done rule and the window both hold).
    assert await env.runner.recover() == 0
    await env.runner.drain()
    for s in (crashed, failed_long_ago, never):
        assert len(await intake_steps(env, s)) == counts[s.id]
    for s in (done_long_ago, failed_recently):
        assert len(await intake_steps(env, s)) == 1


async def test_recovery_after_the_window_starts_one_more(env: Env) -> None:
    """The window is counted from the latest Intake step: once it is over 10 minutes old
    and none is live or done, the next restart starts exactly one."""
    _alice, owner = await owner_of(env)
    session = await env.session(owner)
    await intake_row(env, session, "interrupted", 30)
    await intake_row(env, session, "error", 11)
    assert await env.runner.recover() == 0
    await env.runner.drain()
    steps = await intake_steps(env, session)
    assert [s.status for s in steps] == ["interrupted", "error", "done"]
    assert await env.runner.recover() == 0  # a done one now: never again
    await env.runner.drain()
    assert len(await intake_steps(env, session)) == 3


async def test_recovery_never_restarts_an_overview(env: Env) -> None:
    """An Overview interrupted after `/intake` waits for `/overview/retry` (T49)."""
    _alice, owner = await owner_of(env)
    session = await env.session(owner)
    await env.intake(session, owner)
    async with env.sm() as db:  # submitted, but the process died before it ran
        await repo.submit_intake(
            db,
            session_id=session.id,
            owner_id=owner.id,
            marks=[],
            added=[],
            goal=None,
            overview=OverviewStepSpec(OVERVIEW_INSTRUCTION, "safe", "mock", "mock"),
        )
    assert await env.runner.recover() == 1
    await env.runner.drain()
    async with env.sm() as db:
        steps = [(s.wedge, s.status) for s in await repo.session_steps(db, session.id)]
    assert steps == [("intake", "done"), ("overview", "interrupted")]


async def test_sessions_needing_intake_leave_out_done_intake_and_any_overview(env: Env) -> None:
    _alice, owner = await owner_of(env)
    needs = await env.session(owner)
    intake_done = await env.session(owner)
    await env.intake(intake_done, owner)
    pre_v6 = await env.session(owner)
    await env.overview(pre_v6, owner)  # an Overview and no Intake (pre-v6 data)
    overview_failed = await env.session(owner)
    async with env.sm() as db:  # an old Overview in error, no Intake
        await db.execute(
            text(
                "INSERT INTO steps (session_id, parent_node_id, steered_by, wedge, instruction,"
                " mode, provider, model, status, created_at) VALUES (:sid, NULL, :uid,"
                " 'overview', 'old', 'safe', 'mock', 'mock', 'error', now() - interval '1 hour')"
            ),
            {"sid": overview_failed.id, "uid": owner.id},
        )
        await db.commit()
    async with env.sm() as db:
        ids = {s.id for s in await repo.ready_sessions_needing_intake(db)}
    assert needs.id in ids
    assert ids.isdisjoint({intake_done.id, pre_v6.id, overview_failed.id})


async def test_submit_existing_queues_once_and_only_unsteered_steps(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    _alice, owner = await owner_of(env)
    session = await env.session(owner)
    overview = await env.intake_then_overview(session, owner)
    async with env.sm() as db:
        deeper = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=overview.id,
            steered_by=owner.id,
            wedge="deeper",
            instruction="captain",
            mode="safe",
            provider="mock",
            model="mock",
        )
        with pytest.raises(StepStateError):
            await env.runner.submit_existing(db, deeper.id)
        await repo.mark_interrupted(db, deeper.id)
    assert env.runner.queued() == []

    other = await env.session(owner)
    await env.intake(other, owner)
    published: list[Any] = []
    real_publish = env.runner.bus.publish
    monkeypatch.setattr(
        env.runner.bus,
        "publish",
        lambda sid, ev: (published.append(ev.type), real_publish(sid, ev)),
    )
    monkeypatch.setattr(env.runner, "_pump", lambda: None)  # keep it queued
    async with env.sm() as db:
        step = await repo.submit_intake(
            db,
            session_id=other.id,
            owner_id=owner.id,
            marks=[],
            added=[],
            goal=None,
            overview=OverviewStepSpec(OVERVIEW_INSTRUCTION, "safe", "mock", "mock"),
        )
        await env.runner.submit_existing(db, step.id)
        await env.runner.submit_existing(db, step.id)  # already queued: no second event
    assert published == ["queued"]
    assert env.runner.queued() == [step.id]
    monkeypatch.undo()
    await env.runner.drain()
    assert (await env.step(step.id)).status == "done"


# --- document sessions ------------------------------------------------------------------


async def doc_session(env: Env, owner: User) -> Session:
    async with env.sm() as db:
        session, _root = await repo.create_session(
            db,
            owner_id=owner.id,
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
    return session


def write_extracted(root: Path, session_id: UUID) -> None:
    text_ = "Intake reads the extracted document."
    doc = ExtractedDocument.model_validate(
        {
            "extractor": "trafilatura/2.0.0",
            "title": "Doc title",
            "sections": [
                {"id": "s1", "title": "Doc intro", "paragraphs": [{"n": 1, "text": text_}]}
            ],
            "char_count": len(text_),
        }
    )
    (root / str(session_id)).mkdir(parents=True)
    (root / str(session_id) / "extracted.json").write_text(doc.model_dump_json())


async def test_document_intake_is_read_only_without_runner_or_snapshot(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _alice, owner = await owner_of(env)
    session = await doc_session(env, owner)
    store_dir = tmp_path / "docs"
    write_extracted(store_dir, session.id)
    env.runner.doc_store_dir = store_dir
    calls: list[str] = []

    def no_snapshot(*_a: Any, **_k: Any) -> Any:
        calls.append("snapshot")
        raise AssertionError("a document step leased a snapshot")

    class NoShell:
        def __getattr__(self, name: str) -> Any:
            calls.append(f"runner.{name}")
            raise AssertionError("a document step used the sandbox runner")

    monkeypatch.setattr(env.runner.cache, "lease", no_snapshot)
    env.runner.snapshot_fetch = no_snapshot
    env.runner.shell = NoShell()  # type: ignore[assignment]
    seen_ctx: list[Any] = []
    real_context = env.runner._context

    def context(*args: Any) -> Any:
        ctx = real_context(*args)
        seen_ctx.append(ctx)
        return ctx

    monkeypatch.setattr(env.runner, "_context", context)
    outline = ToolTurn(action="tool", tool="outline", args={}, why="look")
    env.providers.add(INTAKE_INSTRUCTION, outline, demo_answer("intake"))  # type: ignore[arg-type]
    async with env.sm() as db:
        await env.runner.start_intake(db, session, owner)
    await env.runner.drain()

    [step] = await intake_steps(env, session)
    assert owner.settings.mode != "read_only"
    assert (step.mode, step.status) == ("read_only", "done")
    tool, intake = await env.nodes(step.id)
    assert tool.tool is not None and "Doc intro" in tool.tool.output
    assert intake.kind == "intake" and intake.mode == "read_only"
    assert await candidate_claims(env, session) == len(intake.intake.claims)  # type: ignore[union-attr]
    assert calls == []
    [ctx] = seen_ctx
    assert ctx.doc_store_dir == store_dir and ctx.shell is None


async def test_demo_script_intake_answer_is_an_intake(env: Env) -> None:
    """The mock provider's default script answers an Intake step with an intake node."""
    _alice, owner = await owner_of(env)
    session = await env.session(owner)
    env.runner.provider_for = lambda step: MockProvider(demo_script(wedge=step.wedge))
    node = await env.intake(session, owner)
    assert node.kind == "intake"
    async with env.sm() as db:
        statuses = (
            await db.execute(select(StepRow.status).where(StepRow.session_id == session.id))
        ).scalars()
        assert list(statuses) == ["done"]
