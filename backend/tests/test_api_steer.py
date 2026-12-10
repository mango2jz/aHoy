"""T7: steer API, step events (SSE) and the step runner, on committed rows.

Requests, the runner and the SSE streams run concurrently, so this file uses the real
sessionmaker on this run's test database (not the rolled-back shared session) and removes
every row it made afterwards. Mock provider and mock GitHub throughout. Steps are held at
explicit gates (asyncio events); the only timer is the SSE re-check interval.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool
from sse_starlette import ServerSentEvent

from ahoy.api import events as events_api
from ahoy.api.events import guarded, parse_last_event_id
from ahoy.api.sessions import Preparer
from ahoy.api.steer import allow_instruction
from ahoy.app import create_app
from ahoy.auth import crypto
from ahoy.auth.sessions import AuthState
from ahoy.epistemic.claims import OverviewStepSpec
from ahoy.github.http import GitHubError
from ahoy.github.mock import INSTALLATION_ID, MockGitHub
from ahoy.github.repo_cache import RepoCache
from ahoy.harness.events import AnyStepEvent
from ahoy.harness.limits import Limits, used_today
from ahoy.harness.loop import ERR_CANCELLED, ERR_GITHUB
from ahoy.harness.runner import (
    INTAKE_INSTRUCTION,
    OVERVIEW_INSTRUCTION,
    OVERVIEW_WEDGE,
    StepRunner,
)
from ahoy.harness.schemas import (
    AnswerTurn,
    AnyAnswerTurn,
    CheckTarget,
    ClaimVerdict,
    GradingAnswerTurn,
    GradingWaypoint,
    GraphNode,
    QuizAnswer,
    QuizWaypoint,
    Session,
    StatusEvent,
    Step,
    ToolTurn,
    TurnSchema,
    User,
    UserSettings,
)
from ahoy.providers.base import Message
from ahoy.providers.mock import MockProvider, demo_answer, demo_script
from ahoy.store import auth as auth_store
from ahoy.store import repo
from ahoy.store.db import make_engine, make_sessionmaker
from ahoy.store.models import SessionRow, UserRow

pytestmark = pytest.mark.db

ORIGIN = "http://127.0.0.1:5173"
CSRF = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}
DEMO = 7001  # private: alice and bob can read it, mallory cannot
PUBLIC = 7002
SHA = "0" * 40
WAIT = 20  # seconds: a bound on every wait, never a pace
USERS = ("alice", "bob", "mallory")

Maker = async_sessionmaker[AsyncSession]


# --- scripted providers ---------------------------------------------------------------


@dataclass
class Gate:
    """A pause in a script: `reached` is set when the step gets there, then it waits."""

    reached: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)


class Scripted:
    name = "mock"
    model = "mock"

    def __init__(self, items: list[ToolTurn | AnyAnswerTurn | Gate]) -> None:
        self.items = list(items)
        self.calls: list[list[Message]] = []

    async def next_turn(
        self, messages: list[Message], schema: TurnSchema
    ) -> ToolTurn | AnyAnswerTurn:
        self.calls.append(list(messages))
        while self.items and isinstance(self.items[0], Gate):
            gate = self.items.pop(0)
            assert isinstance(gate, Gate)
            gate.reached.set()
            await gate.release.wait()
        turn = self.items.pop(0)
        assert not isinstance(turn, Gate)
        return turn


def list_dir() -> ToolTurn:
    return ToolTurn(action="tool", tool="list_dir", args={"path": "."}, why="look")


def answer(title: str) -> AnswerTurn:
    return AnswerTurn.model_validate(
        {
            "action": "answer",
            "answer": {
                "title": title,
                "summary": f"Summary of {title}.",
                "key_points": [{"text": f"{title} one."}, {"text": f"{title} two."}],
                "refs": [],
                "next_moves": [],
                "confidence": "high",
            },
        }
    )


def grade(
    result: Literal["passed", "partial", "failed"], *, question_id: str | None = None
) -> GradingAnswerTurn:
    turn = demo_answer("quiz_answer" if question_id is not None else "explain_back")
    assert isinstance(turn, GradingAnswerTurn)
    verdict = ClaimVerdict(
        question_id=question_id,
        target=None if question_id is not None else CheckTarget(claim_alias="c1"),
        result=result,
        explanation="The answer was checked against the source.",
    )
    return turn.model_copy(
        update={"answer": turn.answer.model_copy(update={"verdicts": [verdict]})}
    )


class Providers:
    """Per-instruction scripts for the runner; anything else gets the demo script."""

    def __init__(self) -> None:
        self.scripts: dict[str, Scripted] = {}

    def add(self, instruction: str, *items: ToolTurn | AnyAnswerTurn | Gate) -> Scripted:
        self.scripts[instruction] = Scripted(list(items))
        return self.scripts[instruction]

    def __call__(self, step: Step) -> Any:
        return self.scripts.pop(step.instruction, None) or MockProvider(
            demo_script(wedge=step.wedge)
        )


# --- fixtures -------------------------------------------------------------------------


@pytest.fixture
async def sm(test_database: URL) -> AsyncIterator[Maker]:
    engine = make_engine(test_database, poolclass=NullPool)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


@dataclass
class Env:
    app: FastAPI
    sm: Maker
    providers: Providers
    stack: AsyncExitStack

    @property
    def runner(self) -> StepRunner:
        r: StepRunner = self.app.state.runner
        return r

    @property
    def gh(self) -> MockGitHub:
        gh: MockGitHub = self.app.state.github_user
        return gh

    async def client(self, name: str) -> httpx.AsyncClient:
        client = await self.stack.enter_async_context(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://testserver"
            )
        )
        resp = await client.get("/auth/mock/login", params={"user": name})
        assert resp.status_code == 303, resp.text
        return client

    async def user(self, client: httpx.AsyncClient) -> User:
        async with self.sm() as db:
            user = await auth_store.get_user(db, UUID((await client.get("/api/me")).json()["id"]))
        assert user is not None
        return user

    async def session(
        self, owner: User, *, shared: bool = False, status: str = "ready", repo_id: int = DEMO
    ) -> Session:
        async with self.sm() as db:
            session, _root = await repo.create_session(
                db,
                owner_id=owner.id,
                installation_id=INSTALLATION_ID,
                repo_id=repo_id,
                repo_full_name="fixture/demo",
                ref="main",
                commit_sha=SHA,
                private=True,
                model="mock",
                status=status,  # type: ignore[arg-type]
            )
            if shared:
                await db.execute(
                    update(SessionRow).where(SessionRow.id == session.id).values(shared=True)
                )
                await db.commit()
                session = session.model_copy(update={"shared": True})
        return session

    async def overview(self, session: Session, owner: User) -> GraphNode:
        """Run an Overview step (demo script) off the root to its waypoint: a shortcut that
        skips the Intake step (`intake_then_overview` is the real flow)."""
        async with self.sm() as db:
            step = await self.runner.admit(
                db,
                session,
                owner,
                parent_node_id=None,
                wedge=OVERVIEW_WEDGE,
                instruction=OVERVIEW_INSTRUCTION,
            )
        await self.runner.drain()
        return (await self.nodes(step.id))[-1]

    async def intake(self, session: Session, owner: User) -> GraphNode:
        """Run the session's Intake step (demo script) to its final node."""
        async with self.sm() as db:
            await self.runner.start_intake(db, session, owner)
            [step] = [s for s in await repo.session_steps(db, session.id) if s.wedge == "intake"][
                -1:
            ]
        await self.runner.drain()
        return (await self.nodes(step.id))[-1]

    async def intake_then_overview(self, session: Session, owner: User) -> GraphNode:
        """The real flow: the Intake step, an empty (Skip) intake submission, which inserts
        the Overview step off the intake node, then that step run to its waypoint."""
        intake = await self.intake(session, owner)
        assert intake.kind == "intake"
        async with self.sm() as db:
            step = await repo.submit_intake(
                db,
                session_id=session.id,
                owner_id=owner.id,
                marks=[],
                added=[],
                goal=None,
                overview=OverviewStepSpec(OVERVIEW_INSTRUCTION, "safe", "mock", "mock"),
            )
            await self.runner.submit_existing(db, step.id)
        await self.runner.drain()
        return (await self.nodes(step.id))[-1]

    async def nodes(self, step_id: UUID) -> list[GraphNode]:
        async with self.sm() as db:
            return await repo.step_nodes(db, step_id)

    async def step(self, step_id: UUID) -> Step:
        async with self.sm() as db:
            step = await repo.get_step(db, step_id)
        assert step is not None
        return step


async def seed_snapshot(cache: RepoCache) -> None:
    async def fetch(dest: Path) -> None:
        (dest / "README.md").write_text("# demo\n")
        (dest / "src").mkdir()
        (dest / "src" / "app.py").write_text("print('hi')\n")

    async with cache.lease(DEMO, SHA, fetch):
        pass


async def _cleanup(sm: Maker) -> None:
    async with sm() as db:
        users = (
            (await db.execute(select(UserRow.id).where(UserRow.github_login.in_(USERS))))
            .scalars()
            .all()
        )
        for uid in users:
            owned = [s.id for s in await repo.list_owned_sessions(db, uid)]
            if owned:
                await repo.purge(db, uid, owned)
        await db.execute(text("DELETE FROM users WHERE github_login = ANY(:l)"), {"l": list(USERS)})
        await db.commit()


@pytest.fixture
async def env(sm: Maker, tmp_path: Path) -> AsyncIterator[Env]:
    from ahoy.config import Settings

    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        repo_cache_dir=str(tmp_path / "cache"),
    )
    app = create_app(settings, "mock", "mock")
    auth: AuthState = app.state.auth
    auth.sessionmaker = sm  # get_db, the preparer and the runner all use it
    providers = Providers()
    app.state.runner.provider_for = providers
    await _cleanup(sm)
    await seed_snapshot(app.state.repo_cache)
    try:
        async with AsyncExitStack() as stack:
            yield Env(app, sm, providers, stack)
    finally:
        await app.state.preparer.shutdown(WAIT)
        await app.state.runner.shutdown()
        await _cleanup(sm)


# --- SSE helpers ----------------------------------------------------------------------


@dataclass
class Sse:
    id: str
    event: str
    data: dict[str, Any]


def parse_sse(body: str) -> list[Sse]:
    out = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(": ")
            fields[name] = value
        if "event" in fields:
            out.append(Sse(fields.get("id", ""), fields["event"], json.loads(fields["data"])))
    return out


def events_url(step_id: UUID | str) -> str:
    return f"/api/steps/{step_id}/events"


async def until(cond: Callable[[], bool]) -> None:
    """Yield to the loop until `cond()` holds (bounded)."""

    async def spin() -> None:
        while not cond():
            await asyncio.sleep(0)

    await asyncio.wait_for(spin(), WAIT)


def subscribe(
    env: Env, client: httpx.AsyncClient, step_id: UUID, **headers: str
) -> asyncio.Task[httpx.Response]:
    return asyncio.create_task(client.get(events_url(step_id), headers=headers))


async def done(task: Awaitable[httpx.Response]) -> httpx.Response:
    return await asyncio.wait_for(task, WAIT)


async def steer(
    client: httpx.AsyncClient, session_id: UUID, parent_id: UUID, instruction: str, **kw: Any
) -> httpx.Response:
    body = {"parent_id": str(parent_id), "wedge": "deeper", "instruction": instruction, **kw}
    return await client.post(f"/api/sessions/{session_id}/steer", json=body, headers=CSRF)


def kinds(events: list[Sse]) -> list[tuple[str, str]]:
    return [(e.event, e.id) for e in events]


# --- create -> ready -> Overview ------------------------------------------------------


async def test_ready_session_starts_intake_seen_live(env: Env) -> None:
    alice = await env.client("alice")
    gate = Gate()
    env.providers.add(INTAKE_INSTRUCTION, list_dir(), gate, demo_answer("intake"))
    resp = await alice.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    sid = UUID(resp.json()["id"])
    prep: Preparer = env.app.state.preparer
    while prep.tasks:
        await asyncio.gather(*list(prep.tasks))
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    got = (await alice.get(f"/api/sessions/{sid}")).json()
    assert got["status"] == "ready"
    [step] = got["steps"]
    assert step["parent_node_id"] is None and step["status"] == "running"
    stream = subscribe(env, alice, step["id"])
    await until(lambda: env.app.state.bus.subscriber_count(UUID(step["id"])) == 1)
    gate.release.set()
    resp = await done(stream)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-accel-buffering"] == "no"
    events = parse_sse(resp.text)
    assert [e.event for e in events] == ["status", "tool_done", "intake"]
    assert events[0].data == {"seq": 0, "type": "status", "status": "running"}
    assert [e.id for e in events] == ["0", "2", "4"]
    assert all(int(e.id) == e.data["seq"] for e in events[1:])
    wp = events[-1].data["node"]
    assert wp["kind"] == "intake" and wp["intake"]["title"] == "Mock source"
    assert wp["steer"]["wedge"] == "intake"
    assert wp["steer"]["instruction"] == INTAKE_INSTRUCTION

    await env.runner.drain()
    got = (await alice.get(f"/api/sessions/{sid}")).json()
    assert [n["kind"] for n in got["nodes"]] == ["root", "tool", "intake"]
    assert got["steps"] == [
        {
            "id": step["id"],
            "status": "done",
            "parent_node_id": None,
            "wedge": "intake",
            "error": None,
            "dismissed": False,
        }
    ]
    assert got["nodes"][2]["id"] == wp["id"]


async def test_intake_starts_once(env: Env) -> None:
    """A second ready transition cannot happen, and a second admit is refused."""
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner, status="preparing")
    prep: Preparer = env.app.state.preparer
    await prep.prepare(session)  # the cached snapshot: ready, Intake admitted
    await prep.prepare(session)  # no longer preparing: nothing happens
    await env.runner.drain()
    async with env.sm() as db:
        steps = await repo.session_steps(db, session.id)
        await prep.start_intake(session)  # refused by the one-live-Intake index; logged
        assert len(await repo.session_steps(db, session.id)) == 1
    assert [(s.wedge, s.parent_node_id, s.status) for s in steps] == [("intake", None, "done")]


# --- steering ---------------------------------------------------------------------------


async def test_steer_from_overview_context_excludes_siblings(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    assert overview.kind == "waypoint"

    env.providers.add("SIBLING_A please", answer("SIBLING_A"))
    resp = await steer(alice, session.id, overview.id, "  SIBLING_A please  ")
    assert resp.status_code == 201, resp.text
    a_id = UUID(resp.json()["step_id"])
    await env.runner.drain()
    a_step = await env.step(a_id)
    assert a_step.instruction == "SIBLING_A please"  # stripped
    assert a_step.parent_node_id == overview.id and a_step.status == "done"

    b = env.providers.add("then B", list_dir(), answer("Second"))
    resp = await steer(alice, session.id, overview.id, "then B")
    assert resp.status_code == 201
    b_id = UUID(resp.json()["step_id"])
    await env.runner.drain()
    b_step = await env.step(b_id)
    assert b_step.allow_command is None and b_step.status == "done"
    b_nodes = await env.nodes(b_id)
    assert [n.kind for n in b_nodes] == ["tool", "waypoint"]
    assert b_nodes[0].parent_id == overview.id
    assert b_nodes[-1].waypoint is not None and b_nodes[-1].waypoint.title == "Second"
    seen = "\n".join(m.text for call in b.calls for m in call)
    assert "Mock answer" in seen  # the Overview, on B's path
    assert "SIBLING_A" not in seen  # the sibling branch never leaks in
    async with env.sm() as db:
        path = await repo.root_path(db, b_nodes[-1].id)
    assert [n.kind for n in path] == ["root", "tool", "waypoint", "tool", "waypoint"]

    # Steering from the new waypoint works too (only waypoints can be steered).
    resp = await steer(alice, session.id, b_nodes[-1].id, "deeper still")
    assert resp.status_code == 201
    await env.runner.drain()


async def test_steer_validation_and_states(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    other = await env.session(owner)
    other_wp = await env.overview(other, owner)
    async with env.sm() as db:
        root = (await repo.load_nodes(db, session.id))[0]

    bad = [root.id, other_wp.id, uuid4()]  # wrong kind, another session, missing
    answers = [await steer(alice, session.id, p, "x") for p in bad]
    assert {r.status_code for r in answers} == {422}
    assert {json.dumps(r.json()) for r in answers} == {
        json.dumps({"detail": {"reason": "bad_parent"}})
    }

    for instruction in ("", "   ", "x" * 2001):
        assert (await steer(alice, session.id, overview.id, instruction)).status_code == 422

    preparing = await env.session(owner, status="preparing")
    resp = await steer(alice, preparing.id, overview.id, "x")
    assert resp.status_code == 409 and resp.json()["detail"] == {"reason": "session_not_ready"}

    resp = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(overview.id), "wedge": "deeper", "instruction": "x"},
    )
    assert resp.status_code == 403  # CSRF
    async with env.sm() as db:
        assert len(await repo.session_steps(db, session.id)) == 1  # nothing was admitted


async def test_explore_uses_a_parent_direction_verbatim(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    assert overview.waypoint is not None
    instruction = overview.waypoint.next_moves[0].instruction

    valid = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(overview.id), "wedge": "explore", "instruction": instruction},
        headers=CSRF,
    )
    assert valid.status_code == 201
    await env.runner.drain()

    for altered in (f" {instruction}", f"{instruction} ", "not a listed direction"):
        response = await alice.post(
            f"/api/sessions/{session.id}/steer",
            json={"parent_id": str(overview.id), "wedge": "explore", "instruction": altered},
            headers=CSRF,
        )
        assert response.status_code == 422
        assert response.json()["detail"] == {"reason": "bad_explore"}


async def test_explore_rejects_waypoints_without_directions(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    waypoint = await stub_waypoint(env, session)
    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(waypoint.id), "wedge": "explore", "instruction": "go"},
        headers=CSRF,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {"reason": "bad_explore"}


async def test_explore_rejects_error_node_parent(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    waypoint = await env.overview(session, owner)
    failed = await failed_step(env, session, waypoint.id, error="failed")
    [error_node] = await env.nodes(failed.id)
    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(error_node.id), "wedge": "explore", "instruction": "go"},
        headers=CSRF,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {"reason": "bad_parent"}


async def test_steer_rejects_non_v6_wedges(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    waypoint = await env.overview(session, owner)
    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(waypoint.id), "wedge": "invented", "instruction": "go"},
        headers=CSRF,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == {"reason": "bad_wedge"}


async def test_explain_back_accepts_one_to_two_thousand_characters(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    waypoint = await env.overview(session, owner)
    for instruction in ("x", "x" * 2000):
        response = await alice.post(
            f"/api/sessions/{session.id}/steer",
            json={
                "parent_id": str(waypoint.id),
                "wedge": "explain_back",
                "instruction": instruction,
            },
            headers=CSRF,
        )
        assert response.status_code == 201
    for instruction in ("", "x" * 2001):
        response = await alice.post(
            f"/api/sessions/{session.id}/steer",
            json={
                "parent_id": str(waypoint.id),
                "wedge": "explain_back",
                "instruction": instruction,
            },
            headers=CSRF,
        )
        assert response.status_code == 422


async def test_quiz_answer_requires_parent_questions_and_persists_answers(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.intake_then_overview(session, owner)

    invalid = [
        {"wedge": "quiz_answer", "instruction": "grade"},
        {"wedge": "deeper", "instruction": "continue", "answers": []},
        {"wedge": "quiz_answer", "instruction": "grade", "answers": None},
        {
            "wedge": "quiz_answer",
            "instruction": "grade",
            "answers": [{"question_id": "q1", "text": "x" * 2001}],
        },
    ]
    for fields in invalid:
        response = await alice.post(
            f"/api/sessions/{session.id}/steer",
            json={"parent_id": str(overview.id), **fields},
            headers=CSRF,
        )
        assert response.status_code == 422
    async with env.sm() as db:
        assert len(await repo.session_steps(db, session.id)) == 2

    quiz_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(overview.id), "wedge": "quiz", "instruction": "Quiz me"},
        headers=CSRF,
    )
    assert quiz_response.status_code == 201
    quiz_step_id = UUID(quiz_response.json()["step_id"])
    await env.runner.drain()
    quiz_node = (await env.nodes(quiz_step_id))[-1]
    assert isinstance(quiz_node.waypoint, QuizWaypoint)

    question_ids = [question.id for question in quiz_node.waypoint.quiz]
    bad_parent = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(overview.id),
            "wedge": "quiz_answer",
            "instruction": "grade",
            "answers": [{"question_id": question_ids[0], "text": "answer"}],
        },
        headers=CSRF,
    )
    assert bad_parent.status_code == 422
    assert bad_parent.json()["detail"] == {"reason": "bad_answers"}
    for answers in (
        [{"question_id": "unknown", "text": "x"}],
        [{"question_id": question_ids[0], "text": "first"}] * 2,
    ):
        response = await alice.post(
            f"/api/sessions/{session.id}/steer",
            json={
                "parent_id": str(quiz_node.id),
                "wedge": "quiz_answer",
                "instruction": "client wording is ignored",
                "answers": answers,
            },
            headers=CSRF,
        )
        assert response.status_code == 422
    async with env.sm() as db:
        assert len(await repo.session_steps(db, session.id)) == 3

    answers = [QuizAnswer(question_id=qid, text=f"Answer to {qid}") for qid in question_ids]
    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(quiz_node.id),
            "wedge": "quiz_answer",
            "instruction": "client wording is ignored",
            "answers": [answer.model_dump() for answer in answers],
        },
        headers=CSRF,
    )
    assert response.status_code == 201
    step_id = UUID(response.json()["step_id"])
    await env.runner.drain()
    step = await env.step(step_id)
    assert step.answers == answers
    assert step.instruction == "Grade the captain's answers."
    final = (await env.nodes(step_id))[-1]
    assert final.steer is not None and final.steer.answers == answers
    assert final.kind == "waypoint" and isinstance(final.waypoint, GradingWaypoint)


async def test_quiz_answer_ignores_unanswered_question_verdicts(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    intake = await env.intake(session, owner)
    async with env.sm() as db:
        claims = await repo.claims_on_path(db, session.id, intake.id)
    declared = next(row for row in claims if row.claim.alias_no == 1)
    response = await alice.post(
        f"/api/sessions/{session.id}/intake",
        headers=CSRF,
        json={"marks": [{"claim_id": str(declared.claim.id), "mark": "known"}]},
    )
    assert response.status_code == 201
    overview_step_id = UUID(response.json()["step_id"])
    await env.runner.drain()
    overview = (await env.nodes(overview_step_id))[-1]

    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(overview.id), "wedge": "quiz", "instruction": "quiz"},
        headers=CSRF,
    )
    assert response.status_code == 201
    quiz_step_id = UUID(response.json()["step_id"])
    await env.runner.drain()
    quiz = (await env.nodes(quiz_step_id))[-1]
    assert isinstance(quiz.waypoint, QuizWaypoint)
    q1, q2 = quiz.waypoint.quiz
    assert q1.claim_id is not None and q2.claim_id == declared.claim.id

    first_verdict = grade("partial", question_id=q1.id)
    unanswered_verdict = grade("passed", question_id=q2.id)
    scripted = first_verdict.model_copy(
        update={
            "answer": first_verdict.answer.model_copy(
                update={
                    "verdicts": [
                        *first_verdict.answer.verdicts,
                        *unanswered_verdict.answer.verdicts,
                    ]
                }
            )
        }
    )
    env.providers.add("Grade the captain's answers.", list_dir(), scripted)
    response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(quiz.id),
            "wedge": "quiz_answer",
            "instruction": "grade",
            "answers": [{"question_id": q1.id, "text": "Only q1 was answered."}],
        },
        headers=CSRF,
    )
    assert response.status_code == 201
    grade_step_id = UUID(response.json()["step_id"])
    await env.runner.drain()
    grade_node = (await env.nodes(grade_step_id))[-1]
    assert isinstance(grade_node.waypoint, GradingWaypoint)
    assert [verdict.question_id for verdict in grade_node.waypoint.verdicts] == [q1.id]

    async with env.sm() as db:
        rows = await repo.claims_on_path(db, session.id, grade_node.id)
    q1_row = next(row for row in rows if row.claim.id == q1.claim_id)
    q2_row = next(row for row in rows if row.claim.id == q2.claim_id)
    assert [event.kind for event in q1_row.events if event.node_id == grade_node.id] == [
        "check_partial"
    ]
    assert [event for event in q2_row.events if event.node_id == grade_node.id] == []
    assert q2_row.status == "declared_known"


async def test_claim_status_is_scoped_to_api_steer_branch(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    intake = await env.intake(session, owner)
    async with env.sm() as db:
        claims = await repo.claims_on_path(db, session.id, intake.id)
    first_claim = next(row for row in claims if row.claim.alias_no == 1)
    response = await alice.post(
        f"/api/sessions/{session.id}/intake",
        headers=CSRF,
        json={"marks": [{"claim_id": str(first_claim.claim.id), "mark": "known"}]},
    )
    assert response.status_code == 201
    overview_step_id = UUID(response.json()["step_id"])
    await env.runner.drain()
    overview = (await env.nodes(overview_step_id))[-1]

    quiz_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={"parent_id": str(overview.id), "wedge": "quiz", "instruction": "quiz"},
        headers=CSRF,
    )
    assert quiz_response.status_code == 201
    quiz_step_id = UUID(quiz_response.json()["step_id"])
    await env.runner.drain()
    quiz = (await env.nodes(quiz_step_id))[-1]
    assert isinstance(quiz.waypoint, QuizWaypoint)
    questions = quiz.waypoint.quiz
    assert questions[1].claim_id == first_claim.claim.id

    question_ids = [question.id for question in questions]
    answers = [QuizAnswer(question_id=qid, text=f"Answer to {qid}") for qid in question_ids]
    passed_quiz = grade("passed", question_id=question_ids[1])
    partial_quiz = grade("partial", question_id=question_ids[0])
    passed_quiz = passed_quiz.model_copy(
        update={
            "answer": passed_quiz.answer.model_copy(
                update={
                    "verdicts": [partial_quiz.answer.verdicts[0], passed_quiz.answer.verdicts[0]]
                }
            )
        }
    )
    env.providers.add("Grade the captain's answers.", list_dir(), passed_quiz)
    grade_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(quiz.id),
            "wedge": "quiz_answer",
            "instruction": "grade",
            "answers": [answer.model_dump() for answer in answers],
        },
        headers=CSRF,
    )
    assert grade_response.status_code == 201
    grade_step_id = UUID(grade_response.json()["step_id"])
    await env.runner.drain()
    branch_a = (await env.nodes(grade_step_id))[-1]
    assert branch_a.kind == "waypoint"
    async with env.sm() as db:
        claims_a = await repo.claims_on_path(db, session.id, branch_a.id)
    assert (
        next(row.status for row in claims_a if row.claim.id == first_claim.claim.id)
        == "passed_once"
    )

    branch_b_instruction = "Continue independently"
    branch_b_turn = answer("Independent branch")
    branch_b_provider = env.providers.add(branch_b_instruction, list_dir(), branch_b_turn)
    branch_b_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(overview.id),
            "wedge": "deeper",
            "instruction": branch_b_instruction,
        },
        headers=CSRF,
    )
    assert branch_b_response.status_code == 201
    branch_b_step_id = UUID(branch_b_response.json()["step_id"])
    await env.runner.drain()
    branch_b = (await env.nodes(branch_b_step_id))[-1]
    assert branch_b.kind == "waypoint"
    branch_b_context = "\n".join(message.text for message in branch_b_provider.calls[0])
    assert "c1 (" in branch_b_context and "declared known" in branch_b_context
    async with env.sm() as db:
        claims_b = await repo.claims_on_path(db, session.id, branch_b.id)
    assert (
        next(row.status for row in claims_b if row.claim.id == first_claim.claim.id)
        == "declared_known"
    )

    second_instruction = "Check the same claim again"
    env.providers.add(second_instruction, list_dir(), grade("passed"))
    second_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(branch_a.id),
            "wedge": "explain_back",
            "instruction": second_instruction,
        },
        headers=CSRF,
    )
    assert second_response.status_code == 201
    second_step_id = UUID(second_response.json()["step_id"])
    await env.runner.drain()
    second_node = (await env.nodes(second_step_id))[-1]
    assert second_node.kind == "waypoint"
    async with env.sm() as db:
        claims_after_second = await repo.claims_on_path(db, session.id, second_node.id)
    assert (
        next(row.status for row in claims_after_second if row.claim.id == first_claim.claim.id)
        == "validated"
    )

    failure_instruction = "Test a later failure"
    env.providers.add(failure_instruction, list_dir(), grade("failed"))
    failure_response = await alice.post(
        f"/api/sessions/{session.id}/steer",
        json={
            "parent_id": str(second_node.id),
            "wedge": "explain_back",
            "instruction": failure_instruction,
        },
        headers=CSRF,
    )
    assert failure_response.status_code == 201
    failure_step_id = UUID(failure_response.json()["step_id"])
    await env.runner.drain()
    failure_node = (await env.nodes(failure_step_id))[-1]
    assert failure_node.kind == "waypoint"
    async with env.sm() as db:
        claims_after_failure = await repo.claims_on_path(db, session.id, failure_node.id)
    assert (
        next(row.status for row in claims_after_failure if row.claim.id == first_claim.claim.id)
        == "challenged"
    )


async def test_viewer_403_stranger_404(env: Env) -> None:
    alice, bob, mallory = [await env.client(n) for n in USERS]
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    assert overview.step_id is not None

    assert (await steer(bob, session.id, overview.id, "x")).status_code == 403
    assert (await steer(mallory, session.id, overview.id, "x")).status_code == 404
    viewer = await done(bob.get(events_url(overview.step_id)))
    assert viewer.status_code == 200
    assert [e.event for e in parse_sse(viewer.text)] == ["status", "tool_done", "waypoint"]
    stranger = await mallory.get(events_url(overview.step_id))
    missing = await mallory.get(events_url(uuid4()))
    owner_missing = await alice.get(events_url(uuid4()))
    assert stranger.status_code == missing.status_code == owner_missing.status_code == 404
    assert stranger.json() == missing.json() == owner_missing.json()
    async with env.sm() as db:
        assert len(await repo.session_steps(db, session.id)) == 1


# --- the event stream -----------------------------------------------------------------


async def test_mid_step_subscriber_gets_status_replay_then_live(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    replayed = asyncio.Event()
    real_step_nodes = repo.step_nodes

    async def step_nodes(db: AsyncSession, step_id: UUID) -> list[GraphNode]:
        nodes = await real_step_nodes(db, step_id)
        replayed.set()  # the stream has read what it replays
        return nodes

    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    monkeypatch.setattr(repo, "step_nodes", step_nodes)
    gate = Gate()
    env.providers.add("mid", list_dir(), gate, list_dir(), answer("Done"))
    step_id = UUID((await steer(alice, session.id, overview.id, "mid")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)  # the first tool node is persisted

    stream = subscribe(env, alice, step_id)
    await asyncio.wait_for(replayed.wait(), WAIT)
    gate.release.set()
    events = parse_sse((await done(stream)).text)
    assert kinds(events) == [
        ("status", "0"),
        ("tool_done", "2"),  # replayed
        ("tool_started", "3"),  # live from here
        ("tool_done", "4"),
        ("waypoint", "6"),
    ]
    assert events[0].data["status"] == "running"
    assert events[2].data == {
        "seq": 3,
        "type": "tool_started",
        "name": "list_dir",
        "args": {"path": "."},
        "why": "look",
    }
    nodes = await env.nodes(step_id)
    assert [e.data["node"]["id"] for e in events if "node" in e.data] == [str(n.id) for n in nodes]


async def test_live_and_replay_overlap_sends_each_node_once(env: Env) -> None:
    """Released before the replay read: nodes both replayed and published go out once."""
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("race", list_dir(), gate, list_dir(), answer("Done"))
    step_id = UUID((await steer(alice, session.id, overview.id, "race")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    stream = subscribe(env, alice, step_id)
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 1)
    gate.release.set()
    events = parse_sse((await done(stream)).text)
    node_ids = [int(e.id) for e in events if e.event != "status" and e.event != "tool_started"]
    assert node_ids == [2, 4, 6]  # every persisted node exactly once, in order
    assert [int(e.id) for e in events] == sorted(int(e.id) for e in events)


async def test_last_event_id_resume(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    assert overview.step_id is not None
    url = events_url(overview.step_id)

    full = parse_sse((await alice.get(url)).text)
    assert kinds(full) == [("status", "0"), ("tool_done", "2"), ("waypoint", "4")]
    resumed = parse_sse((await alice.get(url, headers={"Last-Event-ID": "2"})).text)
    # status carries the resume cursor as its id, so it never rewinds lastEventId
    assert kinds(resumed) == [("status", "2"), ("waypoint", "4")]
    assert resumed[0].data["seq"] == 0 and resumed[0].data["status"] == "done"
    for bad in ("abc", "-5", ""):
        got = parse_sse((await alice.get(url, headers={"Last-Event-ID": bad})).text)
        assert kinds(got) == kinds(full)
    beyond = parse_sse((await alice.get(url, headers={"Last-Event-ID": "99999999999"})).text)
    assert kinds(beyond) == [("status", str(10**9))]


def test_parse_last_event_id() -> None:
    assert parse_last_event_id(None) == 0
    assert parse_last_event_id(" 7 ") == 7
    assert parse_last_event_id("-1") == 0
    assert parse_last_event_id("1e3") == 0
    assert parse_last_event_id(str(10**12)) == 10**9


async def test_guarded_rechecks_before_a_waiting_event() -> None:
    """A due re-check runs before the next event even when events never stop coming."""
    log: list[str] = []

    async def steady() -> AsyncIterator[AnyStepEvent]:
        while True:  # an event is always ready: no gap for the timer to fall into
            yield StatusEvent(seq=0, status="running")

    async def still_allowed() -> bool:
        log.append("check")
        return log.count("check") <= 3  # access is lost at the 4th check

    async def consume() -> None:
        async for _ in guarded(steady(), still_allowed, 0.0):  # every event is past due
            log.append("event")

    await asyncio.wait_for(consume(), WAIT)  # without the re-check it would never end
    assert log == ["check", "event"] * 3 + ["check"]


async def test_guarded_rechecks_once_per_interval() -> None:
    """After a check the next one waits a full interval: a steady flow is no hot loop."""
    checks = 0

    async def steady() -> AsyncIterator[AnyStepEvent]:
        while True:
            yield StatusEvent(seq=0, status="running")

    async def still_allowed() -> bool:
        nonlocal checks
        checks += 1
        return True

    loop = asyncio.get_running_loop()
    start = loop.time()
    async with contextlib.aclosing(guarded(steady(), still_allowed, 0.05)) as checked:
        async for _ in checked:
            if loop.time() - start >= 0.5:
                break
    assert 1 <= checks <= 0.5 / 0.05 + 2


async def test_github_unavailable_keeps_the_stream_open(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-check that meets a GitHub outage (503) is not a revocation."""
    env.app.state.sse_recheck_s = 0.05
    sent = 0
    real_sse = events_api._sse

    def counting_sse(event: AnyStepEvent, cursor: int) -> ServerSentEvent:
        nonlocal sent
        sent += 1
        return real_sse(event, cursor)

    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("held", list_dir(), gate, answer("late"))
    step_id = UUID((await steer(alice, session.id, overview.id, "held")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    monkeypatch.setattr(events_api, "_sse", counting_sse)
    stream = subscribe(env, alice, step_id)
    await until(lambda: sent == 2)  # status + tool_done are out before GitHub goes down

    outage = True
    failed = 0
    real_can_read = env.gh.can_read_repo

    async def can_read_repo(token: SecretStr, repo_id: int) -> bool:
        nonlocal failed
        if outage:
            failed += 1
            raise GitHubError("GitHub is down")
        return await real_can_read(token, repo_id)

    monkeypatch.setattr(env.gh, "can_read_repo", can_read_repo)
    await until(lambda: failed >= 3 or stream.done())  # several re-checks met the outage
    assert not stream.done()
    assert env.app.state.bus.subscriber_count(step_id) == 1

    outage = False
    gate.release.set()
    events = parse_sse((await done(stream)).text)
    assert kinds(events)[:2] == [("status", "0"), ("tool_done", "2")]
    assert events[-1].event == "waypoint"  # sent after the outage: the stream stayed open


async def test_revoked_access_closes_the_stream(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.app.state.sse_recheck_s = 0.05
    sent = 0
    real_sse = events_api._sse

    def counting_sse(event: AnyStepEvent, cursor: int) -> ServerSentEvent:
        nonlocal sent
        sent += 1  # a stream has handed this event to the response
        return real_sse(event, cursor)

    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("held", list_dir(), gate, answer("late"))
    step_id = UUID((await steer(alice, session.id, overview.id, "held")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    monkeypatch.setattr(events_api, "_sse", counting_sse)
    viewer = subscribe(env, bob, step_id)
    owner_stream = subscribe(env, alice, step_id)
    # Both streams have sent status + tool_done: revoke only then. (Waiting only for the
    # replays to be read is not enough: a re-check in flight across the revoke ends the
    # viewer's stream before it sends what it read.)
    await until(lambda: sent == 4)
    env.gh.revoke_access("bob", DEMO)
    resp = await done(viewer)  # ends while the step is still running
    assert resp.status_code == 200
    assert kinds(parse_sse(resp.text)) == [("status", "0"), ("tool_done", "2")]
    assert not owner_stream.done()
    assert env.app.state.bus.subscriber_count(step_id) == 1

    gate.release.set()
    owner_events = parse_sse((await done(owner_stream)).text)
    assert owner_events[-1].event == "waypoint"


# --- lifecycle --------------------------------------------------------------------------


async def test_restart_marks_open_steps_interrupted(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    async with env.sm() as db:
        kw: dict[str, Any] = {
            "session_id": session.id,
            "parent_node_id": overview.id,
            "steered_by": owner.id,
            "wedge": "deeper",
            "instruction": "left over",
            "mode": "safe",
            "provider": "mock",
            "model": "mock",
        }
        queued = await repo.create_step(db, **kw)
        running = await repo.create_step(db, **kw, status="running")

    async with env.app.router.lifespan_context(env.app):
        for step_id in (queued.id, running.id):
            assert (await env.step(step_id)).status == "interrupted"
            [node] = await env.nodes(step_id)
            assert (node.kind, node.error, node.parent_id) == ("error", "interrupted", overview.id)
        assert (await env.step(overview.step_id or uuid4())).status == "done"  # untouched
        events = parse_sse((await alice.get(events_url(running.id))).text)
        assert kinds(events) == [("status", "0"), ("error", "2")]
        assert events[0].data["status"] == "interrupted"


async def test_cancel_session_cancels_running_step_and_closes_streams(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What session deletion (T29) does before purging."""
    replays = 0
    real_step_nodes = repo.step_nodes

    async def step_nodes(db: AsyncSession, step_id: UUID) -> list[GraphNode]:
        nonlocal replays
        nodes = await real_step_nodes(db, step_id)
        replays += 1
        return nodes

    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("long", list_dir(), gate, answer("never"))
    step_id = UUID((await steer(alice, session.id, overview.id, "long")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    monkeypatch.setattr(repo, "step_nodes", step_nodes)
    stream = subscribe(env, alice, step_id)
    # Cancel only after the replay was read: a close during the read sends nothing.
    await until(lambda: replays == 1 and env.app.state.bus.subscriber_count(step_id) == 1)

    await env.runner.cancel_session(session.id)
    assert env.runner.tasks(session.id) == []
    events = parse_sse((await done(stream)).text)
    assert [e.event for e in events] == ["status", "tool_done", "error"]
    assert events[-1].data["node"]["error"] == ERR_CANCELLED
    assert (await env.step(step_id)).status == "error"
    assert env.app.state.bus.channel_count() == 0
    async with env.sm() as db:
        assert await repo.purge(db, owner.id, [session.id]) == 1


async def test_shutdown_closes_every_running_step(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    gates, step_ids = [], []
    sessions = [await env.session(owner) for _ in range(2)]
    overviews = [await env.overview(s, owner) for s in sessions]  # drains: before any hold
    for i, (session, overview) in enumerate(zip(sessions, overviews, strict=True)):
        gate = Gate()
        env.providers.add(f"hold {i}", gate, answer("never"))
        resp = await steer(alice, session.id, overview.id, f"hold {i}")
        step_ids.append(UUID(resp.json()["step_id"]))
        gates.append(gate)
    for gate in gates:
        await asyncio.wait_for(gate.reached.wait(), WAIT)
    await env.runner.shutdown()
    assert env.runner.tasks() == []
    for step_id in step_ids:
        assert (await env.step(step_id)).status == "error"
        assert [(n.kind, n.error) for n in await env.nodes(step_id)] == [("error", ERR_CANCELLED)]


async def test_snapshot_failure_ends_in_one_error_node(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    broken = await env.session(owner, repo_id=PUBLIC)  # SHA 000... does not exist there
    async with env.sm() as db:
        step = await env.runner.admit(
            db, broken, owner, parent_node_id=None, wedge="overview", instruction="x"
        )
    await env.runner.drain()
    assert (await env.step(step.id)).status == "error"
    [node] = await env.nodes(step.id)
    assert node.kind == "error" and node.error == ERR_GITHUB
    assert overview.kind == "waypoint"


async def test_submit_twice_is_single_dispatch(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    async with env.sm() as db:
        step = await env.runner.admit(
            db, session, owner, parent_node_id=None, wedge="overview", instruction="x"
        )
    env.runner.submit(step, session, owner)
    assert len(env.runner.tasks(session.id)) == 1
    await env.runner.drain()
    assert [n.kind for n in await env.nodes(step.id)] == ["tool", "waypoint"]


async def test_submit_after_the_task_ended_does_not_run_again(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    assert overview.step_id is not None
    step = await env.step(overview.step_id)
    again = env.providers.add(step.instruction, answer("again"))
    env.runner.submit(step, session, owner)  # the store refuses: the step is not queued
    await env.runner.drain()
    assert again.calls == []  # never ran
    assert [n.kind for n in await env.nodes(step.id)] == ["tool", "waypoint"]
    assert (await env.step(step.id)).status == "done"


async def test_startup_starts_a_missing_intake(env: Env) -> None:
    """A ready session whose Intake step was never admitted (crash) gets it at startup; an
    Overview is never started by recovery."""
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)  # ready, no steps
    with_intake = await env.session(owner)
    await env.intake(with_intake, owner)
    preparing = await env.session(owner, status="preparing")

    async with env.app.router.lifespan_context(env.app):
        await env.runner.drain()
        async with env.sm() as db:
            [step] = await repo.session_steps(db, session.id)
            assert len(await repo.session_steps(db, with_intake.id)) == 1  # not twice
            assert await repo.session_steps(db, preparing.id) == []
        assert step.parent_node_id is None and step.status == "done"
        assert (step.wedge, step.instruction) == ("intake", INTAKE_INSTRUCTION)
        assert [n.kind for n in await env.nodes(step.id)][-1] == "intake"
        async with env.sm() as db:  # a second admit is refused quietly
            await env.runner.start_intake(db, session, owner)
            assert len(await repo.session_steps(db, session.id)) == 1


# --- failed steps: dismiss and retry (failure notice) -----------------------------------


def final_node(session: Session, step: Step, parent_id: UUID, **kw: Any) -> GraphNode:
    return GraphNode.model_validate(
        {
            "id": uuid4(),
            "session_id": session.id,
            "step_id": step.id,
            "parent_id": parent_id,
            "model": "mock",
            "created_at": datetime.now(UTC),
            **kw,
        }
    )


async def failed_step(
    env: Env,
    session: Session,
    parent_id: UUID | None,
    *,
    wedge: str = "deeper",
    instruction: str = "try",
    allow_command: str | None = None,
    error: str | None = None,
) -> Step:
    """A closed failed step: `interrupted` (error node "interrupted"), or `error` with an
    error node saying `error`."""
    async with env.sm() as db:
        step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=parent_id,
            steered_by=session.owner_id,
            wedge=wedge,
            instruction=instruction,
            allow_command=allow_command,
            mode="safe",
            provider="mock",
            model="mock",
        )
        if error is None:
            closed, _ = await repo.mark_interrupted(db, step.id)
        else:
            assert parent_id is not None
            node = final_node(session, step, parent_id, kind="error", mode="safe", error=error)
            closed, _ = await repo.close_step(db, step.id, "error", node)
    return closed


async def stub_waypoint(env: Env, session: Session) -> GraphNode:
    """An Overview step closed with a waypoint off the root, without running it."""
    async with env.sm() as db:
        root = (await repo.load_nodes(db, session.id))[0]
        step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=None,
            steered_by=session.owner_id,
            wedge=OVERVIEW_WEDGE,
            instruction=OVERVIEW_INSTRUCTION,
            mode="read_only",
            provider="mock",
            model="mock",
        )
        node = final_node(
            session, step, root.id, kind="waypoint", mode="read_only", waypoint=answer("W").answer
        )
        _, stored = await repo.close_step(db, step.id, "done", node)
    return stored


def step_url(session_id: UUID, step_id: UUID, action: str) -> str:
    return f"/api/sessions/{session_id}/steps/{step_id}/{action}"


async def retry(client: httpx.AsyncClient, session_id: UUID, step_id: UUID) -> httpx.Response:
    return await client.post(step_url(session_id, step_id, "retry"), headers=CSRF)


async def dismiss(client: httpx.AsyncClient, session_id: UUID, step_id: UUID) -> httpx.Response:
    return await client.post(step_url(session_id, step_id, "dismiss"), headers=CSRF)


async def dismissed(env: Env, session_id: UUID) -> set[UUID]:
    async with env.sm() as db:
        return await repo.dismissed_step_ids(db, session_id)


async def step_ids(env: Env, session_id: UUID) -> list[UUID]:
    async with env.sm() as db:
        return [s.id for s in await repo.session_steps(db, session_id)]


def reason(resp: httpx.Response) -> Any:
    return resp.json()["detail"]["reason"]


async def test_steer_refuses_an_error_node_parent(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    failed = await failed_step(env, session, overview.id)
    [error] = await env.nodes(failed.id)
    before = await step_ids(env, session.id)
    resp = await steer(alice, session.id, error.id, "x")
    assert resp.status_code == 422 and reason(resp) == "bad_parent"
    assert await step_ids(env, session.id) == before


async def test_session_steps_carry_wedge_error_and_dismissed(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    interrupted = await failed_step(env, session, overview.id, wedge="quiz")
    errored = await failed_step(env, session, overview.id, error="The model failed twice.")
    assert (await dismiss(alice, session.id, errored.id)).status_code == 204

    resp = await alice.get(f"/api/sessions/{session.id}")
    assert resp.status_code == 200
    steps = {s["id"]: s for s in resp.json()["steps"]}
    assert steps[str(overview.step_id)] | {"id": None} == {
        "id": None,
        "status": "done",
        "parent_node_id": None,
        "wedge": "overview",
        "error": None,
        "dismissed": False,
    }
    got = steps[str(interrupted.id)]
    assert (got["wedge"], got["error"], got["dismissed"]) == ("quiz", "interrupted", False)
    got = steps[str(errored.id)]
    assert (got["status"], got["error"], got["dismissed"]) == (
        "error",
        "The model failed twice.",
        True,
    )


async def test_dismiss(env: Env) -> None:
    alice, bob, mallory = [await env.client(n) for n in USERS]
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    assert overview.step_id is not None
    failed = await failed_step(env, session, overview.id)
    other = await env.session(owner)
    other_failed = await failed_step(env, other, (await env.overview(other, owner)).id)

    assert (await dismiss(bob, session.id, failed.id)).status_code == 403
    assert (await dismiss(mallory, session.id, failed.id)).status_code == 404
    assert await dismissed(env, session.id) == set()  # no mutation on refusal

    for _ in range(2):  # idempotent
        resp = await dismiss(alice, session.id, failed.id)
        assert resp.status_code == 204 and resp.content == b""
    assert await dismissed(env, session.id) == {failed.id}

    resp = await dismiss(alice, session.id, overview.step_id)
    assert resp.status_code == 409 and reason(resp) == "not_failed"
    for step_id in (other_failed.id, uuid4()):  # another session's step, no step
        assert (await dismiss(alice, session.id, step_id)).status_code == 404
    assert await dismissed(env, other.id) == set()

    resp = await alice.get(f"/api/sessions/{session.id}")
    [got] = [s for s in resp.json()["steps"] if s["id"] == str(failed.id)]
    assert got["dismissed"] is True


async def test_retry_admits_one_step_and_dismisses(env: Env) -> None:
    alice, bob, mallory = [await env.client(n) for n in USERS]
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.intake_then_overview(session, owner)
    failed = await failed_step(env, session, overview.id, wedge="quiz", instruction="ask me")
    async with env.sm() as db:  # the owner's current mode applies, not the stored one
        await auth_store.set_user_settings(
            db, owner.id, UserSettings(mode="read_only", model=owner.settings.model)
        )
        await db.commit()
    before = await step_ids(env, session.id)

    assert (await retry(bob, session.id, failed.id)).status_code == 403
    assert (await retry(mallory, session.id, failed.id)).status_code == 404
    assert await step_ids(env, session.id) == before
    assert await dismissed(env, session.id) == set()

    resp = await retry(alice, session.id, failed.id)
    assert resp.status_code == 201, resp.text
    new = await env.step(UUID(resp.json()["step_id"]))
    assert (new.parent_node_id, new.wedge, new.instruction, new.allow_command) == (
        overview.id,
        "quiz",
        "ask me",
        None,
    )
    assert (new.mode, failed.mode) == ("read_only", "safe")
    assert await dismissed(env, session.id) == {failed.id}
    await env.runner.drain()

    again = await retry(alice, session.id, failed.id)
    assert again.status_code == 409 and reason(again) == "already_handled"
    assert (await env.step(new.id)).status == "done"
    resp = await retry(alice, session.id, new.id)
    assert resp.status_code == 409 and reason(resp) == "not_failed"
    assert (await retry(alice, session.id, uuid4())).status_code == 404
    assert len(await step_ids(env, session.id)) == len(before) + 1


async def test_concurrent_retries_with_one_quota_slot_admit_one(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    failed = await failed_step(env, session, overview.id)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used + 1, user_max_running_steps=10)
    before = await step_ids(env, session.id)

    # Two requests, two independent DB connections (NullPool sessionmaker), forced to
    # overlap: a third connection holds the session row lock that create_step takes first,
    # both retries queue on it, then it is released.
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND wait_event_type = 'Lock' AND pid <> pg_backend_pid()"
    )
    async with env.sm() as holder, env.sm() as watcher:
        await holder.execute(
            select(SessionRow.id).where(SessionRow.id == session.id).with_for_update(key_share=True)
        )
        tasks = [asyncio.create_task(retry(alice, session.id, failed.id)) for _ in range(2)]

        async def both_blocked() -> None:
            while (await watcher.execute(waiting)).scalar_one() < 2:
                await watcher.commit()
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(both_blocked(), WAIT)
            assert not any(t.done() for t in tasks)
        finally:
            await holder.rollback()  # release the lock
        a, b = await asyncio.wait_for(asyncio.gather(*tasks), WAIT)
    assert sorted([a.status_code, b.status_code]) == [201, 409]
    refused = a if a.status_code == 409 else b
    assert reason(refused) == "already_handled"  # checked before the quota: not 429
    await env.runner.drain()
    assert len(await step_ids(env, session.id)) == len(before) + 1
    assert await dismissed(env, session.id) == {failed.id}
    async with env.sm() as db:
        rows = await db.execute(
            text("SELECT count(*) FROM step_dismissals WHERE session_id = :s"), {"s": session.id}
        )
        assert rows.scalar_one() == 1


async def test_retry_over_quota_writes_nothing(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    failed = await failed_step(env, session, overview.id)
    async with env.sm() as db:
        used = await used_today(db, owner.id)
    env.runner.limits = Limits(user_max_daily_steps=used, user_max_running_steps=10)
    before = await step_ids(env, session.id)

    resp = await retry(alice, session.id, failed.id)
    assert resp.status_code == 429 and reason(resp) == "quota_exceeded"
    assert await step_ids(env, session.id) == before
    assert await dismissed(env, session.id) == set()  # the notice stays


async def test_retry_unsupported(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    # Failed Intake and Overview steps first: a done Overview allows no second one.
    intake = await failed_step(env, session, None, wedge="intake")
    over = await failed_step(env, session, None, wedge=OVERVIEW_WEDGE)
    overview = await env.overview(session, owner)
    quiz_answer = await failed_step(env, session, overview.id, wedge="quiz_answer")
    first = await failed_step(env, session, overview.id)
    [error] = await env.nodes(first.id)
    legacy = await failed_step(env, session, error.id)  # a pre-v6.2 steer of an error node
    before = await step_ids(env, session.id)

    for step in (intake, over, quiz_answer, legacy):
        resp = await retry(alice, session.id, step.id)
        assert resp.status_code == 409, (step.wedge, resp.text)
        assert reason(resp) == "retry_unsupported"
        # Dismiss is still offered for every one of them.
        assert (await dismiss(alice, session.id, step.id)).status_code == 204
    assert await step_ids(env, session.id) == before


async def test_retry_allow_blocked(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    command = "echo " + "x" * 2500  # over SteerRequest's 2000 cap: never re-validated
    failed = await failed_step(
        env,
        session,
        overview.id,
        wedge="allow_blocked",
        instruction=allow_instruction(command),
        allow_command=command,
    )
    env.providers.add(allow_instruction(command), answer("Allowed"))

    resp = await retry(alice, session.id, failed.id)
    assert resp.status_code == 201, resp.text
    new = await env.step(UUID(resp.json()["step_id"]))
    assert (new.wedge, new.allow_command, new.instruction) == (
        "allow_blocked",
        command,
        allow_instruction(command),
    )
    await env.runner.drain()

    # The action is ALLOW_BLOCKED, so a document session answers 422.
    async with env.sm() as db:
        doc, _root = await repo.create_session(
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
    waypoint = await stub_waypoint(env, doc)
    doc_failed = await failed_step(
        env, doc, waypoint.id, wedge="allow_blocked", allow_command="ls", instruction="x"
    )
    resp = await retry(alice, doc.id, doc_failed.id)
    assert resp.status_code == 422 and reason(resp) == "not_supported_for_documents"
    assert await dismissed(env, doc.id) == set()
