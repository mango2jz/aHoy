"""Step loop (T6): mock-scripted steps against real DB rows and a temp snapshot."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.epistemic.claims import alias
from ahoy.harness import loop as loop_mod
from ahoy.harness.context import BLOCKED_NOTICE
from ahoy.harness.events import EventBus
from ahoy.harness.loop import (
    ERR_CANCELLED,
    ERR_INTERNAL,
    ERR_INVALID_TWICE,
    ERR_PROVIDER,
    FORCE_ANSWER_NOTE,
    StepContext,
    normalize_waypoint,
    run_step,
    validate_waypoint,
)
from ahoy.harness.schemas import (
    DEFAULT_SAFE_ALLOWLIST,
    AnswerTurn,
    AnyTurn,
    CheckTarget,
    Claim,
    CodeRef,
    CommandMode,
    GradingAnswerTurn,
    GradingWaypoint,
    GraphNode,
    KeyPoint,
    NextMove,
    QuizAnswer,
    QuizAnswerTurn,
    QuizWaypoint,
    Session,
    Step,
    ToolCall,
    ToolTurn,
    TurnSchema,
    Waypoint,
)
from ahoy.providers.base import Message, ProviderError
from ahoy.providers.mock import MockProvider, demo_answer, demo_script
from ahoy.sandbox.runner_client import RunnerError, RunnerTimeout, RunnerUnavailable
from ahoy.store import repo
from ahoy.store.models import StepRow
from ahoy.store.repo import StepStateError
from ahoy.tools.shell import (
    FAIL_ENDED,
    FAIL_NO_ANSWER,
    FAIL_UNAVAILABLE,
    NOTE_KILLED,
    NOTE_TIMED_OUT,
)
from conftest import SameSession
from test_claims_store import overview_waypoint, with_intake
from test_shell import FakeClient, result

MakeUser = Callable[[], Awaitable[UUID]]
APP_PY = "".join(f"line {i}\n" for i in range(1, 11))  # 10 lines


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    root = tmp_path / "snap"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text(APP_PY)
    (root / "README.md").write_text("# demo\n")
    (root / "config").mkdir()
    (root / "config" / "dev.pem").write_text("secret\n")
    (root / "bin.dat").write_bytes(b"a\x00b\n")
    return root


def tool(name: str, **args: Any) -> ToolTurn:
    return ToolTurn(action="tool", tool=name, args=args, why=f"look at {name}")  # type: ignore[arg-type]


def waypoint(**over: Any) -> Waypoint:
    base: dict[str, Any] = {
        "title": "How the app starts",
        "summary": "The app prints ten lines.",
        "key_points": [KeyPoint(text="It is small.", ref_ids=[0]), KeyPoint(text="It prints.")],
        "refs": [CodeRef(path="src/app.py", start_line=1, end_line=3, note="start")],
        "next_moves": [NextMove(label="Deeper", instruction="Go deeper", target="goal")],
        "confidence": "high",
    }
    return Waypoint(**(base | over))


def answer(**over: Any) -> AnswerTurn:
    return AnswerTurn(action="answer", answer=waypoint(**over))


async def new_step(db: AsyncSession, make_user: MakeUser) -> tuple[Session, Step]:
    owner = await make_user()
    session, _root = await repo.create_session(
        db,
        owner_id=owner,
        installation_id=1,
        repo_id=4242,
        repo_full_name="fixture/demo",
        ref="main",
        commit_sha="a" * 40,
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
        instruction="Give me an overview",
        mode="safe",
        provider="mock",
        model="mock",
    )
    return session, step


def make_ctx(session: Session, step: Step, provider: Any, snap: Path, **kw: Any) -> StepContext:
    return StepContext(
        step=step,
        session=session,
        mode="safe",
        allowlist=(),
        model="mock",
        provider=provider,
        snapshot_root=snap,
        **kw,
    )


class Recorder(EventBus):
    """A bus that also records everything published."""

    def __init__(self) -> None:
        super().__init__()
        self.published: list[Any] = []

    def publish(self, step_id: UUID, event: Any) -> None:
        self.published.append(event)
        super().publish(step_id, event)


async def step_status(db: AsyncSession, step_id: UUID) -> str:
    status = (await db.execute(select(StepRow.status).where(StepRow.id == step_id))).scalar_one()
    await db.commit()
    return status


def finals(nodes: list[GraphNode]) -> list[GraphNode]:
    return [n for n in nodes if n.kind in ("waypoint", "error")]


@pytest.fixture(autouse=True)
def _fresh_map_cache() -> None:
    loop_mod.clear_repo_map_cache()


# --- validate_waypoint (pure) ------------------------------------------------------------


def test_validate_waypoint_accepts_a_good_answer() -> None:
    assert validate_waypoint(waypoint()) == []


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"title": "  "}, "title is empty"),
        ({"summary": ""}, "summary is empty"),
        ({"key_points": []}, "key_points is empty"),
        ({"key_points": [KeyPoint(text="a"), KeyPoint(text=" ")]}, "a key point is empty"),
        ({"next_moves": [NextMove(label="", instruction="y", target="goal")]}, "next move 1 needs"),
        (
            {"next_moves": [NextMove(label="x", instruction=" ", target="goal")]},
            "next move 1 needs",
        ),
        ({"refs": [CodeRef(path=" ", start_line=1, end_line=1, note="n")]}, "code ref 1"),
        ({"refs": [CodeRef(path="a.py", start_line=1, end_line=1, note="")]}, "code ref 1"),
    ],
)
def test_validate_waypoint_problems(over: dict[str, Any], needle: str) -> None:
    problems = validate_waypoint(waypoint(**over))
    assert any(needle in p for p in problems), problems


@pytest.mark.parametrize(
    ("question_ids", "needle"),
    [
        (["q1"], None),
        (["q1", "q2", None, " "], None),
        (["q2"], "verdict for every answered question"),
        ([], "verdict for every answered question"),
        (["q1", "q1"], "exactly one verdict per answered question"),
    ],
)
def test_quiz_answer_needs_one_verdict_per_answered_question(
    question_ids: list[str | None], needle: str | None
) -> None:
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "verdicts": [
                {"question_id": qid, "result": "passed", "explanation": "Right."}
                for qid in question_ids
            ]
        }
    )
    problems = validate_waypoint(grading, answered_question_ids={"q1"})
    if needle is None:
        assert problems == []
    else:
        assert any(needle in p for p in problems), problems


def test_limits_are_clamped_or_accepted(caplog: pytest.LogCaptureFixture) -> None:
    long_title = "one two three four five six seven eight nine"
    wp = waypoint(
        title=long_title,
        summary="w " * 151,
        key_points=[KeyPoint(text="only one")],
        next_moves=[NextMove(label=f"m{i}", instruction="go", target="tangent") for i in range(7)],
    )
    wp = wp.model_copy(update={"key_points": [KeyPoint(text=f"k{i}") for i in range(7)]})
    assert validate_waypoint(wp) == []
    with caplog.at_level("WARNING", logger="ahoy.loop"):
        out = normalize_waypoint(wp)
    assert [p.text for p in out.key_points] == ["k0", "k1", "k2", "k3", "k4"]
    assert [m.label for m in out.next_moves] == ["m0", "m1", "m2", "m3", "m4"]
    assert out.title == long_title
    assert "title 9 words, summary 151 words" in caplog.text
    assert "one two" not in caplog.text
    assert validate_waypoint(waypoint(key_points=[KeyPoint(text="just one")])) == []


def test_model_facing_schemas_do_not_ask_for_valid() -> None:
    for schema in (AnyTurn, AnswerTurn):
        assert '"valid"' not in json.dumps(schema.model_json_schema())
    assert "valid" in CodeRef.model_json_schema(mode="serialization")["properties"]


# --- steps against the DB ---------------------------------------------------------------


async def test_happy_path_tools_then_answer(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider(
        [tool("list_dir", path="."), tool("read_file", path="src/app.py"), answer()]
    )
    order: list[str] = []
    real_append = repo.append_node

    async def append(db_: AsyncSession, node: GraphNode) -> GraphNode:
        stored = await real_append(db_, node)
        order.append(f"insert {stored.id}")
        return stored

    monkeypatch.setattr(repo, "append_node", append)
    bus = Recorder()
    real_publish = bus.publish

    def publish(step_id: UUID, event: Any) -> None:
        node = getattr(event, "node", None)
        if node is not None:
            order.append(f"publish {node.id}")
        real_publish(step_id, event)

    monkeypatch.setattr(bus, "publish", publish)

    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), bus
    )

    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "tool", "waypoint"]
    assert final.id == nodes[-1].id and final.kind == "waypoint"
    assert all(n.step_id == step.id for n in nodes)
    path = await repo.root_path(db, final.id)
    assert [n.kind for n in path] == ["root", "tool", "tool", "waypoint"]
    assert nodes[1].tool is not None and "3: line 3" in nodes[1].tool.output
    assert final.steer is not None and final.steer.instruction == "Give me an overview"
    assert final.mode == "safe"
    assert await step_status(db, step.id) == "done"
    # Each node is inserted before its event is published.
    tool_ids = [str(n.id) for n in nodes[:2]]
    for nid in tool_ids:
        assert order.index(f"insert {nid}") < order.index(f"publish {nid}")
    assert [(e.type, e.seq) for e in bus.published] == [
        ("tool_started", 1),
        ("tool_done", 2),
        ("tool_started", 3),
        ("tool_done", 4),
        ("waypoint", 6),
    ]
    # The second model call saw the first tool result.
    second_messages = provider.calls[1][0]
    assert any("src/app.py" in m.text for m in second_messages if m.role == "user")


async def test_runaway_forces_answer_with_tools_removed(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider([tool("list_dir", path=".")] * 15 + [answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    schemas: list[TurnSchema] = [s for _m, s in provider.calls]
    assert len(schemas) == 16
    assert all(s is AnyTurn for s in schemas[:15])
    assert schemas[15] is AnswerTurn
    assert provider.calls[15][0][-1].text == FORCE_ANSWER_NOTE
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes].count("tool") == 15


async def test_invalid_then_valid_answer(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider([answer(key_points=[]), answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert provider.calls[1][1] is AnswerTurn
    retry = provider.calls[1][0]
    assert retry[-2].role == "assistant" and '"key_points":[]' in retry[-2].text
    assert "key_points is empty" in retry[-1].text
    assert await step_status(db, step.id) == "done"


async def test_malformed_reply_is_retried(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    class Malformed(MockProvider):
        async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
            if not self.calls:
                self.calls.append((list(messages), schema))
                raise ProviderError("not a valid turn", raw='{"action": "answer"')
            return await super().next_turn(messages, schema)

    session, step = await new_step(db, make_user)
    provider = Malformed([answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert provider.calls[1][0][-2].text == '{"action": "answer"'


async def test_invalid_twice_is_an_error_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider([answer(title=""), answer(summary="")])
    bus = Recorder()
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), bus
    )
    assert final.kind == "error" and final.error == ERR_INVALID_TWICE
    assert await step_status(db, step.id) == "error"
    assert [(e.type, e.seq) for e in bus.published] == [("error", 2)]


async def _checked_parent(db: AsyncSession, owner: UUID) -> tuple[Session, GraphNode]:
    session, _intake, claims = await with_intake(db, owner)
    parent, _known = await overview_waypoint(db, session, claims)
    return session, parent


async def _grading_step(
    db: AsyncSession, session: Session, parent: GraphNode, instruction: str
) -> Step:
    return await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent.id,
        steered_by=session.owner_id,
        wedge="explain_back",
        instruction=instruction,
        mode="safe",
        provider="mock",
        model="mock",
    )


async def _sibling_only_claim(
    db: AsyncSession,
    session: Session,
    parent: GraphNode,
    snapshot: Path,
) -> Claim:
    branch_a_waypoint_step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent.id,
        steered_by=session.owner_id,
        wedge="deeper",
        instruction="Create branch A.",
        mode="safe",
        provider="mock",
        model="mock",
    )
    branch_a_waypoint = await run_step(
        SameSession(db).maker(),
        make_ctx(
            session,
            branch_a_waypoint_step,
            MockProvider([demo_answer("deeper")]),
            snapshot,
        ),
        EventBus(),
    )
    branch_a_check = await _grading_step(db, session, branch_a_waypoint, "Check branch A.")
    checked = await run_step(
        SameSession(db).maker(),
        make_ctx(
            session,
            branch_a_check,
            MockProvider([demo_answer("explain_back")]),
            snapshot,
        ),
        EventBus(),
    )
    return next(
        row.claim
        for row in await repo.claims_on_path(db, session.id, checked.id)
        if row.claim.origin_node_id == branch_a_waypoint.id and row.claim.key_point_index == 0
    )


async def _quiz_waypoint(
    db: AsyncSession, session: Session, parent: GraphNode, snapshot: Path
) -> GraphNode:
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent.id,
        steered_by=session.owner_id,
        wedge="quiz",
        instruction="Quiz me.",
        mode="safe",
        provider="mock",
        model="mock",
    )
    return await run_step(
        SameSession(db).maker(),
        make_ctx(session, step, MockProvider([demo_answer("quiz")]), snapshot),
        EventBus(),
    )


async def test_sibling_alias_is_repaired_before_grading(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    a_claim = await _sibling_only_claim(db, session, parent, snapshot)

    invalid = demo_answer("explain_back")
    assert isinstance(invalid, GradingAnswerTurn)
    verdict = invalid.answer.verdicts[0].model_copy(
        update={"target": CheckTarget(claim_alias=alias(a_claim.alias_no))}
    )
    invalid = invalid.model_copy(
        update={"answer": invalid.answer.model_copy(update={"verdicts": [verdict]})}
    )
    branch_b = await _grading_step(db, session, parent, "Explain branch B.")
    provider = MockProvider([invalid, demo_answer("explain_back")])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, branch_b, provider, snapshot), EventBus()
    )

    assert final.kind == "waypoint" and isinstance(final.waypoint, GradingWaypoint)
    assert len(provider.calls) == 2
    assert "claim alias is not in the step frame" in provider.calls[1][0][-1].text
    b_claims = await repo.claims_on_path(db, session.id, final.id)
    assert a_claim.id not in {row.claim.id for row in b_claims}
    checked = final.waypoint.verdicts[0].claim_id
    assert checked is not None and checked != a_claim.id


async def test_sibling_alias_twice_ends_in_error_without_check_events(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    a_claim = await _sibling_only_claim(db, session, parent, snapshot)
    invalid = demo_answer("explain_back")
    assert isinstance(invalid, GradingAnswerTurn)
    verdict = invalid.answer.verdicts[0].model_copy(
        update={"target": CheckTarget(claim_alias=alias(a_claim.alias_no))}
    )
    invalid = invalid.model_copy(
        update={"answer": invalid.answer.model_copy(update={"verdicts": [verdict]})}
    )
    branch_b = await _grading_step(db, session, parent, "Try a sibling alias twice.")
    provider = MockProvider([invalid, invalid])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, branch_b, provider, snapshot), EventBus()
    )

    assert final.kind == "error" and final.error == ERR_INVALID_TWICE
    assert await step_status(db, branch_b.id) == "error"
    rows = await repo.claims_on_path(db, session.id, final.id)
    assert a_claim.id not in {row.claim.id for row in rows}
    assert not any(event.kind.startswith("check_") for row in rows for event in row.events)


async def test_duplicate_quiz_question_ids_are_repaired(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=parent.id,
        steered_by=session.owner_id,
        wedge="quiz",
        instruction="Quiz me.",
        mode="safe",
        provider="mock",
        model="mock",
    )
    invalid = demo_answer("quiz")
    assert isinstance(invalid, QuizAnswerTurn)
    duplicate = invalid.answer.quiz[1].model_copy(update={"id": invalid.answer.quiz[0].id})
    invalid = invalid.model_copy(
        update={
            "answer": invalid.answer.model_copy(
                update={"quiz": [*invalid.answer.quiz[:1], duplicate]}
            )
        }
    )
    provider = MockProvider([invalid, demo_answer("quiz")])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )

    assert final.kind == "waypoint" and isinstance(final.waypoint, QuizWaypoint)
    assert len(provider.calls) == 2
    assert "quiz question ids must be unique" in provider.calls[1][0][-1].text
    assert len({question.id for question in final.waypoint.quiz}) == len(final.waypoint.quiz)
    assert all(question.claim_id is not None for question in final.waypoint.quiz)


async def test_key_point_alias_and_index_duplicate_retries_without_events(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    quiz = await _quiz_waypoint(db, session, parent, snapshot)
    assert quiz.kind == "waypoint"
    prior = await _grading_step(db, session, quiz, "Check the quiz waypoint.")
    prior_node = await run_step(
        SameSession(db).maker(),
        make_ctx(session, prior, MockProvider([demo_answer("explain_back")]), snapshot),
        EventBus(),
    )
    existing = next(
        row.claim
        for row in await repo.claims_on_path(db, session.id, prior_node.id)
        if row.claim.origin_node_id == quiz.id and row.claim.key_point_index == 0
    )

    invalid = demo_answer("explain_back")
    assert isinstance(invalid, GradingAnswerTurn)
    alias_verdict = invalid.answer.verdicts[0].model_copy(
        update={"target": CheckTarget(claim_alias=alias(existing.alias_no))}
    )
    index_verdict = invalid.answer.verdicts[0].model_copy(
        update={"target": CheckTarget(key_point=0)}
    )
    invalid = invalid.model_copy(
        update={
            "answer": invalid.answer.model_copy(update={"verdicts": [alias_verdict, index_verdict]})
        }
    )
    duplicate = await _grading_step(db, session, quiz, "Check the same claim twice.")
    provider = MockProvider([invalid, invalid])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, duplicate, provider, snapshot), EventBus()
    )

    assert final.kind == "error" and final.error == ERR_INVALID_TWICE
    assert len(provider.calls) == 2
    assert "cannot check one claim twice" in provider.calls[1][0][-1].text
    rows = await repo.claims_on_path(db, session.id, final.id)
    assert existing.id in {row.claim.id for row in rows}
    assert not any(event.kind.startswith("check_") for row in rows for event in row.events)


async def test_unanswered_quiz_verdict_is_dropped_before_explanation_validation(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    quiz = await _quiz_waypoint(db, session, parent, snapshot)
    assert isinstance(quiz.waypoint, QuizWaypoint)
    answered_id = quiz.waypoint.quiz[0].id
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=quiz.id,
        steered_by=session.owner_id,
        wedge="quiz_answer",
        instruction="Grade the captain's answers.",
        answers=[QuizAnswer(question_id=answered_id, text="Answered.")],
        mode="safe",
        provider="mock",
        model="mock",
    )
    turn = demo_answer("quiz_answer")
    assert isinstance(turn, GradingAnswerTurn)
    unanswered = turn.answer.verdicts[1].model_copy(update={"explanation": "   "})
    turn = turn.model_copy(
        update={
            "answer": turn.answer.model_copy(
                update={"verdicts": [turn.answer.verdicts[0], unanswered]}
            )
        }
    )
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, MockProvider([turn]), snapshot), EventBus()
    )

    assert final.kind == "waypoint" and isinstance(final.waypoint, GradingWaypoint)
    assert [verdict.question_id for verdict in final.waypoint.verdicts] == [answered_id]
    rows = await repo.claims_on_path(db, session.id, final.id)
    assert sum(event.kind.startswith("check_") for row in rows for event in row.events) == 1


@pytest.mark.parametrize("retry_with_corrected_answer", [True, False])
async def test_every_answered_quiz_question_needs_a_verdict(
    db: AsyncSession,
    make_user: MakeUser,
    snapshot: Path,
    retry_with_corrected_answer: bool,
) -> None:
    session, parent = await _checked_parent(db, await make_user())
    quiz = await _quiz_waypoint(db, session, parent, snapshot)
    assert isinstance(quiz.waypoint, QuizWaypoint)
    answered_id = quiz.waypoint.quiz[0].id
    unanswered_id = quiz.waypoint.quiz[1].id
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=quiz.id,
        steered_by=session.owner_id,
        wedge="quiz_answer",
        instruction="Grade the captain's answers.",
        answers=[QuizAnswer(question_id=answered_id, text="Answered q1.")],
        mode="safe",
        provider="mock",
        model="mock",
    )
    full = demo_answer("quiz_answer")
    assert isinstance(full, GradingAnswerTurn)
    only_unanswered = full.model_copy(
        update={
            "answer": full.answer.model_copy(
                update={
                    "verdicts": [
                        verdict
                        for verdict in full.answer.verdicts
                        if verdict.question_id == unanswered_id
                    ]
                }
            )
        }
    )
    retry = full if retry_with_corrected_answer else only_unanswered
    provider = MockProvider([only_unanswered, retry])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )

    assert len(provider.calls) == 2
    assert "quiz-answer grading must include a verdict for every answered question" in (
        provider.calls[1][0][-1].text
    )
    rows = await repo.claims_on_path(db, session.id, final.id)
    if retry_with_corrected_answer:
        assert final.kind == "waypoint" and isinstance(final.waypoint, GradingWaypoint)
        assert [verdict.question_id for verdict in final.waypoint.verdicts] == [answered_id]
        assert sum(event.kind.startswith("check_") for row in rows for event in row.events) == 1
    else:
        assert final.kind == "error" and final.error == ERR_INVALID_TWICE
        assert not any(event.kind.startswith("check_") for row in rows for event in row.events)


async def test_bad_code_refs_are_flagged(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    refs = [
        CodeRef(path="src/app.py", start_line=2, end_line=10, note="ok"),
        CodeRef(path="src/missing.py", start_line=1, end_line=1, note="missing"),
        CodeRef(path="config/dev.pem", start_line=1, end_line=1, note="denylisted"),
        CodeRef(path="src/app.py", start_line=5, end_line=11, note="past the end"),
        CodeRef(path="src/app.py", start_line=0, end_line=2, note="zero"),
        CodeRef(path="src/app.py", start_line=4, end_line=3, note="reversed"),
        CodeRef(path="src", start_line=1, end_line=1, note="a directory"),
        CodeRef(path="../outside.py", start_line=1, end_line=1, note="escape"),
        CodeRef(path="bin.dat", start_line=1, end_line=1, note="binary"),
    ]
    session, step = await new_step(db, make_user)
    provider = MockProvider([answer(refs=refs)])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.waypoint is not None
    assert [r.valid for r in final.waypoint.refs] == [
        True,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
    ]
    stored = (await repo.step_nodes(db, step.id))[-1]
    assert stored.waypoint is not None
    assert [r.valid for r in stored.waypoint.refs][:2] == [True, False]


async def test_model_cannot_mark_its_own_ref_valid(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    ref = CodeRef(path="nope.py", start_line=1, end_line=1, note="x", valid=True)
    session, step = await new_step(db, make_user)
    provider = MockProvider([answer(refs=[ref])])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.waypoint is not None and final.waypoint.refs[0].valid is False


@pytest.mark.parametrize(
    ("turns", "expected"),
    [
        ([tool("list_dir", path=".")], ERR_PROVIDER),  # script exhausted: ProviderError
    ],
)
async def test_provider_exception_ends_in_one_error_node(
    db: AsyncSession,
    make_user: MakeUser,
    snapshot: Path,
    turns: list[Any],
    expected: str,
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider(turns)
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "error" and final.error == expected
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "error"]
    assert len(finals(nodes)) == 1
    assert await step_status(db, step.id) == "error"


async def test_unexpected_exception_text_never_reaches_the_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    class Boom:
        name = "boom"
        model = "boom"

        async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
            raise RuntimeError("token=ghs_SECRETSECRET")

    session, step = await new_step(db, make_user)
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, Boom(), snapshot), EventBus()
    )
    assert final.kind == "error" and final.error == ERR_INTERNAL
    assert "SECRET" not in final.model_dump_json()
    assert len(finals(await repo.step_nodes(db, step.id))) == 1


async def test_tool_refusals_are_tool_output(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = MockProvider(
        [
            tool("read_file", path="config/dev.pem"),
            tool("read_file", path="nope.py"),
            tool("read_file", path=3),
            tool("search", query="line 7", extra=True),
            tool("search", query="line 7"),
            answer(),
        ]
    )
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    outputs = [n.tool.output for n in (await repo.step_nodes(db, step.id)) if n.tool]
    assert outputs[0].startswith("error: path refused (denylisted)")
    assert outputs[1].startswith("error: no such file")
    assert outputs[2].startswith("error: invalid arguments for read_file")
    assert outputs[3].startswith("error: invalid arguments for search")
    assert "src/app.py" in outputs[4]
    assert "secret" not in "".join(outputs)


class Scripted:
    """A provider the test feeds one turn at a time; `waiting` fires at each call."""

    name = "scripted"
    model = "scripted"

    def __init__(self) -> None:
        self.turns: asyncio.Queue[Any] = asyncio.Queue()
        self.waiting: asyncio.Queue[TurnSchema] = asyncio.Queue()

    async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
        self.waiting.put_nowait(schema)
        return await self.turns.get()


async def test_cancellation_closes_with_error_then_reraises(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = Scripted()
    bus = Recorder()
    task = asyncio.create_task(
        run_step(SameSession(db).maker(), make_ctx(session, step, provider, snapshot), bus)
    )
    await provider.waiting.get()
    provider.turns.put_nowait(tool("list_dir", path="."))
    await provider.waiting.get()  # the tool node is committed; the loop waits again
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "error"]
    assert nodes[-1].error == ERR_CANCELLED
    assert await step_status(db, step.id) == "error"
    assert [(e.type, e.seq) for e in bus.published][-1] == ("error", 4)


async def test_repo_map_is_cached(db: AsyncSession, make_user: MakeUser, snapshot: Path) -> None:
    calls = 0
    real = loop_mod.repo_map

    def counting(*a: Any) -> str:
        nonlocal calls
        calls += 1
        return real(*a)

    loop_mod.repo_map = counting  # type: ignore[assignment]
    try:
        session, step = await new_step(db, make_user)
        provider = MockProvider([tool("list_dir", path=".")] * 3 + [answer()])
        await run_step(
            SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
        )
    finally:
        loop_mod.repo_map = real
    assert calls == 1
    assert "README.md" in provider.calls[0][0][1].text


# --- review fixes: start, close and cancellation edges -----------------------------------


async def root_id(db: AsyncSession, session: Session) -> UUID:
    return next(n.id for n in await repo.load_nodes(db, session.id) if n.kind == "root")


async def test_start_db_error_on_overview_closes_with_one_error_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(db_: AsyncSession, step_id: UUID, **_kw: Any) -> Step:
        raise OperationalError("UPDATE steps", {}, Exception("connection lost"))

    monkeypatch.setattr(repo, "start_step", broken)
    session, step = await new_step(db, make_user)
    bus = Recorder()
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, MockProvider([]), snapshot), bus
    )
    assert final.kind == "error" and final.error == ERR_INTERNAL
    assert final.parent_id == await root_id(db, session)
    assert [n.kind for n in await repo.step_nodes(db, step.id)] == ["error"]
    assert await step_status(db, step.id) == "error"
    assert [(e.type, e.seq) for e in bus.published] == [("error", 2)]


async def test_cancel_during_start_on_overview_closes_with_one_error_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()

    async def hanging(db_: AsyncSession, step_id: UUID, **_kw: Any) -> Step:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(repo, "start_step", hanging)
    session, step = await new_step(db, make_user)
    bus = Recorder()
    task = asyncio.create_task(
        run_step(SameSession(db).maker(), make_ctx(session, step, MockProvider([]), snapshot), bus)
    )
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    nodes = await repo.step_nodes(db, step.id)
    assert [(n.kind, n.error) for n in nodes] == [("error", ERR_CANCELLED)]
    assert nodes[0].parent_id == await root_id(db, session)
    assert await step_status(db, step.id) == "error"
    assert [(e.type, e.seq) for e in bus.published] == [("error", 2)]


async def test_step_started_elsewhere_is_left_untouched(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    await repo.start_step(db, step.id)  # another runner owns it
    bus = Recorder()
    with pytest.raises(StepStateError):
        await run_step(
            SameSession(db).maker(),
            make_ctx(session, step, MockProvider([answer()]), snapshot),
            bus,
        )
    assert await repo.step_nodes(db, step.id) == []
    assert await step_status(db, step.id) == "running"
    assert bus.published == []


async def test_close_at_tip_reads_parent_and_position_in_the_transaction(
    db: AsyncSession, make_user: MakeUser
) -> None:
    session, step = await new_step(db, make_user)
    await repo.start_step(db, step.id)
    root = await root_id(db, session)
    first = await repo.append_node(
        db,
        GraphNode(
            id=uuid4(),
            session_id=session.id,
            step_id=step.id,
            parent_id=root,
            kind="tool",
            tool=ToolCall(name="list_dir", args={}, output="x"),
            model="mock",
            created_at=datetime.now(UTC),
        ),
    )
    draft = GraphNode(
        id=uuid4(),
        session_id=session.id,
        step_id=step.id,
        parent_id=None,  # ignored: the tip is read from the DB
        kind="error",
        error="x",
        model="mock",
        created_at=datetime.now(UTC),
    )
    closed, stored, k = await repo.close_step_at_tip(db, step.id, "error", draft)
    assert (closed.status, stored.parent_id, k) == ("error", first.id, 2)


async def test_cancel_after_append_commit_keeps_the_chain(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelled after a tool node committed but before the loop recorded it."""
    committed = asyncio.Event()
    real_append = repo.append_node

    async def append_then_hang(db_: AsyncSession, node: GraphNode) -> GraphNode:
        await real_append(db_, node)
        committed.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(repo, "append_node", append_then_hang)
    session, step = await new_step(db, make_user)
    bus = Recorder()
    provider = MockProvider([tool("list_dir", path=".")])
    task = asyncio.create_task(
        run_step(SameSession(db).maker(), make_ctx(session, step, provider, snapshot), bus)
    )
    await asyncio.wait_for(committed.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "error"]
    assert nodes[1].parent_id == nodes[0].id  # not a sibling of the tool node
    assert [(e.type, e.seq) for e in bus.published] == [("tool_started", 1), ("error", 4)]
    replay = await asyncio.wait_for(
        _collect(
            EventBus().replay_then_live(
                step.id,
                0,
                session_id=session.id,
                load_status=lambda: _status(db, step.id),
                load_nodes=lambda: repo.step_nodes(db, step.id),
            )
        ),
        5,
    )
    assert [(e.type, e.seq) for e in replay] == [("status", 0), ("tool_done", 2), ("error", 4)]


async def _status(db: AsyncSession, step_id: UUID) -> Any:
    return await step_status(db, step_id)


async def _collect(it: Any) -> list[Any]:
    return [e async for e in it]


async def test_cancel_during_close_lets_the_close_finish(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The close is shielded: cancelling mid-close still lands the waypoint, once."""
    entered, gate = asyncio.Event(), asyncio.Event()
    real_close = repo.close_step_at_tip

    async def slow_close(db_: AsyncSession, *a: Any) -> Any:
        entered.set()
        await gate.wait()
        return await real_close(db_, *a)

    monkeypatch.setattr(repo, "close_step_at_tip", slow_close)
    session, step = await new_step(db, make_user)
    bus = Recorder()
    task = asyncio.create_task(
        run_step(
            SameSession(db).maker(),
            make_ctx(session, step, MockProvider([answer()]), snapshot),
            bus,
        )
    )
    await asyncio.wait_for(entered.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["waypoint"]
    assert await step_status(db, step.id) == "done"
    assert [(e.type, e.seq) for e in bus.published] == [("waypoint", 2)]


async def test_double_cancel_during_the_cancel_close_still_one_error_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second cancel while the cancel handler's error close runs: the shielded close
    still lands, once."""
    in_provider, entered, gate, landed = (asyncio.Event() for _ in range(4))
    real_close = repo.close_step_at_tip

    async def slow_close(db_: AsyncSession, *a: Any) -> Any:
        entered.set()
        await gate.wait()
        result = await real_close(db_, *a)
        landed.set()
        return result

    class Hanging:
        name = "mock"
        model = "mock"

        async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
            in_provider.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(repo, "close_step_at_tip", slow_close)
    session, step = await new_step(db, make_user)
    bus = Recorder()
    task = asyncio.create_task(
        run_step(SameSession(db).maker(), make_ctx(session, step, Hanging(), snapshot), bus)
    )
    await asyncio.wait_for(in_provider.wait(), 5)
    task.cancel()
    await asyncio.wait_for(entered.wait(), 5)  # the cancel handler is closing the step
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    gate.set()
    await asyncio.wait_for(landed.wait(), 5)
    await asyncio.sleep(0)  # let the close task publish after its commit
    nodes = await repo.step_nodes(db, step.id)
    assert [(n.kind, n.error) for n in nodes] == [("error", ERR_CANCELLED)]
    assert await step_status(db, step.id) == "error"
    assert [(e.type, e.seq) for e in bus.published] == [("error", 2)]


# --- shell (T13) ----------------------------------------------------------------------------


def shell_ctx(
    session: Session,
    step: Step,
    provider: Any,
    snap: Path,
    client: Any,
    mode: CommandMode = "safe",
) -> StepContext:
    return StepContext(
        step=step,
        session=session,
        mode=mode,
        allowlist=DEFAULT_SAFE_ALLOWLIST,
        model="mock",
        provider=provider,
        snapshot_root=snap,
        shell=client,
    )


def shell(command: str) -> ToolTurn:
    return ToolTurn(action="tool", tool="shell", args={"command": command}, why="try it")


async def test_blocked_command_then_waypoint(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    provider = MockProvider([shell("ls; rm -rf x"), answer()])
    bus = Recorder()
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), bus
    )
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert nodes[0].kind == "blocked" and nodes[0].blocked is not None
    assert nodes[0].blocked.command == "ls; rm -rf x"
    assert nodes[0].blocked.reason.startswith("Safe mode:")
    assert nodes[0].blocked.why == "try it"
    assert any(BLOCKED_NOTICE in m.text for m in provider.calls[1][0])
    assert [e.type for e in bus.published] == ["tool_started", "blocked", "waypoint"]
    assert client.calls == []
    row = (await db.execute(select(StepRow).where(StepRow.id == step.id))).scalar_one()
    assert (row.mode, row.provider, row.model, row.steered_by) == (
        "safe",
        "mock",
        "mock",
        step.steered_by,
    )


SC4_BLOCKED = [
    "ls; rm -rf x",
    "cat a | sh",
    "echo $(whoami)",
    "cat .env",
    r"find . -exec sh {} \;",
    "rg --pre sh x",
    "git show HEAD:.env",
]


@pytest.mark.parametrize("command", SC4_BLOCKED)
async def test_success_criterion_4_blocked_in_safe_mode(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, command: str
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    provider = MockProvider([shell(command), answer()])
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["blocked", "waypoint"]
    assert client.calls == []  # never reaches the runner, not even start_step


async def test_success_criterion_4_ls_runs_as_argv(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient([result("README.md\nsrc\n")])
    provider = MockProvider([shell("ls"), answer()])
    bus = Recorder()
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), bus
    )
    assert final.kind == "waypoint"
    assert client.ops() == ["start_step", "run", "end_step"]
    assert client.calls[0][1] == (step.id, f"4242/{'a' * 40}", "safe")
    assert client.calls[1][1] == {"argv": ["ls"], "shell_cmd": None, "timeout_s": 30}
    nodes = await repo.step_nodes(db, step.id)
    tool_node = nodes[0]
    assert tool_node.kind == "tool" and tool_node.tool is not None
    assert tool_node.tool.name == "shell" and tool_node.tool.args == {"command": "ls"}
    assert (tool_node.tool.output, tool_node.tool.exit_code) == ("README.md\nsrc\n", 0)
    assert any("README.md\nsrc" in m.text for m in provider.calls[1][0])
    assert [e.type for e in bus.published] == ["tool_started", "tool_done", "waypoint"]


async def test_read_only_never_starts_a_container(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    provider = MockProvider([shell("ls"), shell("git log"), answer()])
    ctx = shell_ctx(session, step, provider, snapshot, client, mode="read_only")
    final = await run_step(SameSession(db).maker(), ctx, EventBus())
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["blocked", "blocked", "waypoint"]
    assert client.calls == []


async def test_auto_blocks_denylisted_names_and_runs_the_rest_via_shell(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    provider = MockProvider([shell("cat .env"), shell("ls | wc -l"), answer()])
    ctx = shell_ctx(session, step, provider, snapshot, client, mode="auto")
    final = await run_step(SameSession(db).maker(), ctx, EventBus())
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["blocked", "tool", "waypoint"]
    assert nodes[0].blocked is not None and "denylisted" in nodes[0].blocked.reason
    assert client.ops() == ["start_step", "run", "end_step"]
    assert client.calls[0][1][2] == "auto"
    assert client.calls[1][1] == {"argv": None, "shell_cmd": "ls | wc -l", "timeout_s": 30}


@pytest.mark.parametrize(
    ("make_client", "expected", "ends"),
    [
        (lambda: None, FAIL_UNAVAILABLE, 0),
        (lambda: FakeClient(start_exc=RunnerUnavailable("unreachable")), FAIL_UNAVAILABLE, 0),
        (
            lambda: FakeClient(run_exc=RunnerError("sandbox_failed", "x")),
            "shell failed: sandbox",
            1,
        ),
        (lambda: FakeClient(run_exc=RunnerError("step_sandbox_ended", "x")), FAIL_ENDED, 1),
        (lambda: FakeClient([result("half\n", exit_code=137, killed=True)]), NOTE_KILLED, 1),
        (lambda: FakeClient([result("", exit_code=137, timed_out=True)]), NOTE_TIMED_OUT, 1),
        (lambda: FakeClient(start_exc=RunnerTimeout("no answer")), FAIL_NO_ANSWER, 1),
        (lambda: FakeClient(run_exc=RunnerTimeout("no answer")), FAIL_NO_ANSWER, 1),
    ],
    ids=[
        "no-runner",
        "unavailable",
        "runner-error",
        "ended",
        "killed",
        "timed-out",
        "start-no-answer",
        "run-no-answer",
    ],
)
async def test_runner_failures_are_tool_output_and_the_step_ends(
    db: AsyncSession,
    make_user: MakeUser,
    snapshot: Path,
    make_client: Callable[[], FakeClient | None],
    expected: str,
    ends: int,
) -> None:
    session, step = await new_step(db, make_user)
    client = make_client()
    provider = MockProvider([shell("ls"), shell("ls"), answer()])
    ctx = shell_ctx(session, step, provider, snapshot, client)
    final = await asyncio.wait_for(run_step(SameSession(db).maker(), ctx, EventBus()), 10)
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "tool", "waypoint"]
    first = nodes[0].tool
    assert first is not None and expected in first.output
    assert any(expected in m.text for m in provider.calls[1][0])  # the model was told
    if client is not None:
        assert client.ops().count("end_step") == ends
        assert client.ops().count("start_step") == 1
    if expected in (NOTE_KILLED, NOTE_TIMED_OUT, FAIL_NO_ANSWER):  # D5: no sandbox after
        second = nodes[1].tool
        assert second is not None and second.output == FAIL_ENDED
        assert client is not None and client.ops().count("run") <= 1


async def test_end_step_once_when_the_step_errors(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient(end_exc=RunnerError("sandbox_failed", "end failed"))
    provider = MockProvider([shell("ls")])  # then exhausted: a provider error
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    assert final.kind == "error" and final.error == ERR_PROVIDER  # end_step's failure hid nothing
    assert client.ops() == ["start_step", "run", "end_step"]


async def test_end_step_once_on_cancel(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    provider = Scripted()
    ctx = shell_ctx(session, step, provider, snapshot, client)
    task = asyncio.create_task(run_step(SameSession(db).maker(), ctx, EventBus()))
    await provider.waiting.get()
    provider.turns.put_nowait(shell("ls"))
    await provider.waiting.get()  # the shell node is committed; the loop waits again
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.ops() == ["start_step", "run", "end_step"]
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "error"] and nodes[-1].error == ERR_CANCELLED


async def test_cancel_while_the_command_runs_ends_the_sandbox(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    running = asyncio.Event()

    class Hanging(FakeClient):
        async def run(self, step_id: UUID, **kw: Any) -> Any:
            self.calls.append(("run", kw))
            running.set()
            await asyncio.sleep(3600)

    session, step = await new_step(db, make_user)
    client = Hanging()
    provider = MockProvider([shell("ls"), answer()])
    ctx = shell_ctx(session, step, provider, snapshot, client)
    task = asyncio.create_task(run_step(SameSession(db).maker(), ctx, EventBus()))
    await running.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.ops() == ["start_step", "run", "end_step"]
    assert finals(await repo.step_nodes(db, step.id))[0].error == ERR_CANCELLED


async def test_start_failure_never_calls_end_step(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient(start_exc=RunnerError("sandbox_failed", "no docker"))
    provider = MockProvider([shell("ls"), answer()])
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    assert final.kind == "waypoint"
    assert client.ops() == ["start_step"]


async def test_model_sees_capped_output_and_the_node_keeps_all(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    big = "".join(f"row {i}\n" for i in range(1, 2001))
    client = FakeClient([result(big)])
    provider = MockProvider([shell("ls"), answer()])
    await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    node = (await repo.step_nodes(db, step.id))[0]
    assert node.tool is not None and node.tool.output == big
    seen = "\n".join(m.text for m in provider.calls[1][0])
    assert "row 299" in seen and "row 300" not in seen and "row 2000" not in seen
    assert "[output truncated: 2000 lines" in seen


async def test_full_output_up_to_1_mb_is_stored(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    big = ("y" * 1023 + "\n") * 1024  # exactly 1 MB, as the runner caps it
    client = FakeClient([result(big, truncated=True)])
    provider = MockProvider([shell("ls"), answer()])
    await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    node = (await repo.step_nodes(db, step.id))[0]
    assert node.tool is not None
    assert len(node.tool.output.encode()) <= 1024 * 1024
    assert node.tool.output.startswith("y" * 1023 + "\n") and node.tool.output.endswith("1 MB]")


async def test_mock_shell_trigger_runs_through_the_loop(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient([result("abc123 init\n")])
    provider = MockProvider(demo_script("look [[shell: git log --oneline]]"))
    final = await run_step(
        SameSession(db).maker(), shell_ctx(session, step, provider, snapshot, client), EventBus()
    )
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.tool.name for n in nodes if n.tool] == ["list_dir", "shell"]
    assert client.calls[1][1]["argv"][:3] == ["git", "log", "--oneline"]


@pytest.mark.parametrize(
    ("mode", "kinds"),
    [("safe", ["blocked", "tool", "waypoint"]), ("auto", ["tool", "tool", "waypoint"])],
)
async def test_nul_and_lone_surrogates_in_a_command_are_stored_safely(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, mode: CommandMode, kinds: list[str]
) -> None:
    session, step = await new_step(db, make_user)
    client = FakeClient()
    nul = ToolTurn(action="tool", tool="shell", args={"command": "ls\x00 x"}, why="w\x00")
    provider = MockProvider([nul, shell("ls \ud800"), answer()])
    ctx = shell_ctx(session, step, provider, snapshot, client, mode=mode)
    final = await run_step(SameSession(db).maker(), ctx, EventBus())
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == kinds
    stored = [
        n.blocked.command if n.blocked else n.tool.args["command"]  # type: ignore[union-attr]
        for n in nodes[:2]
    ]
    assert stored == ["ls� x", "ls ?"]


async def test_tool_started_event_carries_cleaned_args_and_why(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    turn = ToolTurn(
        action="tool", tool="shell", args={"command": "ls \ud800\x00"}, why="w\ud800\x00"
    )
    provider = MockProvider([turn, answer()])
    bus = Recorder()
    ctx = shell_ctx(session, step, provider, snapshot, FakeClient(), mode="auto")
    final = await run_step(SameSession(db).maker(), ctx, bus)
    assert final.kind == "waypoint"
    started = bus.published[0]
    assert started.type == "tool_started"
    assert started.args == {"command": "ls ?\N{REPLACEMENT CHARACTER}"}
    assert started.why == "w?\N{REPLACEMENT CHARACTER}"
    started.model_dump_json()  # serialisable for SSE (a lone surrogate would raise)


# --- repair of a malformed tool turn (row 7.6) ---------------------------------------

TOOL_CALL_TAG = '{"action": "tool_call", "tool": "read_file", "args": {"path": "src/app.py"}}'
SEARCH_TAG = '{"action": "search", "query": "main", "why": "find it"}'
ANSWER_TAG_BROKEN = '{"action": "answer", "answer": {"title": "t"}}'


class RawScript(MockProvider):
    """A mock whose script may hold raw strings: each is returned as a malformed reply."""

    def __init__(self, script: list[ToolTurn | AnswerTurn | str]) -> None:
        super().__init__([])
        self.script = list(script)

    async def next_turn(self, messages: list[Message], schema: TurnSchema) -> Any:
        item = self.script.pop(0)
        if isinstance(item, str):
            self.calls.append((list(messages), schema))
            raise ProviderError("gemini output is not a valid turn: bad action tag", raw=item)
        self._turns = [item]
        return await super().next_turn(messages, schema)


@pytest.mark.parametrize(
    ("raw", "repairs"),
    [
        (TOOL_CALL_TAG, True),
        (SEARCH_TAG, True),
        ('{"action": "tool", "tool": "read_file", "args": {}}', True),  # no why
        ("[1, 2]", True),  # JSON, but unclassifiable
        ('"hello"', True),  # JSON scalars are unclassifiable too
        ("null", True),
        ("42", True),
        ('```json\n{"action": "tool_call", "tool": "list_dir"}\n```', False),  # fenced
        ("[" * 20_000, False),  # too deep for json.loads: RecursionError
        (ANSWER_TAG_BROKEN, False),
        ('{"action": "respond", "answer": {}}', False),  # answer body under a wrong tag
        ('{"title": "t", "summary": "s"}', False),  # a bare waypoint
        ('{"action": "tool_call"', False),  # not JSON
    ],
)
def test_wants_tools_classifies_malformed_replies(raw: str, repairs: bool) -> None:
    assert loop_mod.wants_tools(raw) is repairs


async def test_malformed_tool_turn_is_repaired_with_tools_on(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = RawScript([TOOL_CALL_TAG, tool("read_file", path="src/app.py"), answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert [s for _m, s in provider.calls] == [AnyTurn, AnyTurn, AnyTurn]
    repair = provider.calls[1][0]
    assert repair[-2].role == "assistant" and repair[-2].text == TOOL_CALL_TAG
    assert repair[-1].role == "user"
    assert '"tool"' in repair[-1].text and '"answer"' in repair[-1].text
    assert "bad action tag" in repair[-1].text
    assert "Tools are still available" in repair[-1].text
    # The malformed exchange is shown to the repair turn only, never again.
    assert all(m.text != TOOL_CALL_TAG for m in provider.calls[2][0])
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "waypoint"]
    assert nodes[0].tool is not None and nodes[0].tool.name == "read_file"
    assert await step_status(db, step.id) == "done"


async def test_repair_echo_is_capped(db: AsyncSession, make_user: MakeUser, snapshot: Path) -> None:
    huge = json.dumps({"action": "tool_call", "blob": "x" * 20_000})
    session, step = await new_step(db, make_user)
    provider = RawScript([huge, answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert provider.calls[1][0][-2].text == huge[: loop_mod.RAW_ECHO_CHARS]


async def test_second_malformed_tool_turn_takes_the_answer_retry(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = RawScript([TOOL_CALL_TAG, SEARCH_TAG, answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert [s for _m, s in provider.calls] == [AnyTurn, AnyTurn, AnswerTurn]
    retry = provider.calls[2][0]
    assert retry[-2].text == SEARCH_TAG
    assert "Tools are no longer available" in retry[-1].text


async def test_one_repair_per_step(db: AsyncSession, make_user: MakeUser, snapshot: Path) -> None:
    session, step = await new_step(db, make_user)
    provider = RawScript([TOOL_CALL_TAG, tool("list_dir", path="."), SEARCH_TAG, answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    # A later malformed tool turn in the same step goes straight to the answer retry.
    assert [s for _m, s in provider.calls] == [AnyTurn, AnyTurn, AnyTurn, AnswerTurn]
    assert "Tools are no longer available" in provider.calls[3][0][-1].text


async def test_malformed_twice_after_repair_is_an_error_node(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = RawScript([TOOL_CALL_TAG, SEARCH_TAG, SEARCH_TAG])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "error" and final.error == ERR_INVALID_TWICE
    assert len(provider.calls) == 3
    assert [n.kind for n in await repo.step_nodes(db, step.id)] == ["error"]


async def test_malformed_answer_turn_keeps_the_answer_retry(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    provider = RawScript([ANSWER_TAG_BROKEN, answer()])
    final = await run_step(
        SameSession(db).maker(), make_ctx(session, step, provider, snapshot), EventBus()
    )
    assert final.kind == "waypoint"
    assert [s for _m, s in provider.calls] == [AnyTurn, AnswerTurn]
    assert provider.calls[1][0][-2].text == ANSWER_TAG_BROKEN
    assert "Tools are no longer available" in provider.calls[1][0][-1].text


@pytest.mark.parametrize("max_turns", [1, 3])
async def test_a_step_at_its_limit_gets_no_repair(
    db: AsyncSession, make_user: MakeUser, snapshot: Path, max_turns: int
) -> None:
    """The repair counts as a tool turn: with only the last tool turn left, none is made."""
    session, step = await new_step(db, make_user)
    tools: list[ToolTurn | AnswerTurn | str] = [tool("list_dir", path=".")] * (max_turns - 1)
    provider = RawScript([*tools, TOOL_CALL_TAG, answer()])
    final = await run_step(
        SameSession(db).maker(),
        make_ctx(session, step, provider, snapshot, max_tool_turns=max_turns),
        EventBus(),
    )
    assert final.kind == "waypoint"
    schemas = [s for _m, s in provider.calls]
    assert schemas == [AnyTurn] * max_turns + [AnswerTurn]
    last = provider.calls[-1][0]
    assert "Tools are no longer available" in last[-1].text
    assert last[-2].text == TOOL_CALL_TAG
    assert all("Tools are still available" not in m.text for m in last)


async def test_repair_counts_against_the_tool_turn_budget(
    db: AsyncSession, make_user: MakeUser, snapshot: Path
) -> None:
    session, step = await new_step(db, make_user)
    # Budget 3: repair (1) + one real tool turn (2) + one more (3), then forced.
    provider = RawScript(
        [TOOL_CALL_TAG, tool("list_dir", path="."), tool("list_dir", path="."), answer()]
    )
    final = await run_step(
        SameSession(db).maker(),
        make_ctx(session, step, provider, snapshot, max_tool_turns=3),
        EventBus(),
    )
    assert final.kind == "waypoint"
    schemas = [s for _m, s in provider.calls]
    assert schemas == [AnyTurn, AnyTurn, AnyTurn, AnswerTurn]
    assert provider.calls[3][0][-1].text == FORCE_ANSWER_NOTE
