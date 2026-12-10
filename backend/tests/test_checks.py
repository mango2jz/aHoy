from uuid import uuid4

import pytest

from ahoy.epistemic.checks import CheckTargetError, resolve_targets
from ahoy.epistemic.claims import CheckEvent, KeyPointClaim, KeyPointRef
from ahoy.harness.schemas import (
    GradingWaypoint,
    GraphNode,
    KeyPoint,
    QuizWaypoint,
    Waypoint,
)


def waypoint() -> Waypoint:
    return Waypoint(
        title="Parent",
        summary="Summary",
        key_points=[KeyPoint(text="First."), KeyPoint(text="Second.")],
        refs=[],
        next_moves=[],
        confidence="high",
    )


def node(answer: Waypoint) -> GraphNode:
    return GraphNode(
        id=uuid4(),
        session_id=uuid4(),
        step_id=uuid4(),
        parent_id=uuid4(),
        kind="waypoint",
        waypoint=answer,
        model="mock",
        created_at="2026-12-08T00:00:00Z",
    )


def test_quiz_resolves_parent_key_point_and_frame_alias() -> None:
    parent = node(waypoint())
    claim_id = uuid4()
    quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "quiz": [
                {"id": "q1", "target": {"key_point": 1}, "question": "Second?"},
                {"id": "q2", "target": {"claim_alias": "c4"}, "question": "Known?"},
            ]
        }
    )

    resolved = resolve_targets(
        quiz,
        wedge="quiz",
        parent_node=parent,
        frame_claim_ids=[claim_id],
        alias_map={"c4": claim_id},
    )

    assert resolved.answer.quiz[0].claim_id is None
    assert resolved.answer.quiz[1].claim_id == claim_id
    assert resolved.key_point_claims == [KeyPointClaim(parent.id, 1, "Second.")]
    assert resolved.events == []


def test_quiz_rejects_unknown_alias() -> None:
    parent = node(waypoint())
    quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {"quiz": [{"id": "q1", "target": {"claim_alias": "c99"}, "question": "Q?"}]}
    )

    with pytest.raises(CheckTargetError):
        resolve_targets(
            quiz,
            wedge="quiz",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
        )


def test_quiz_rejects_alias_outside_frame_even_when_claim_exists() -> None:
    parent = node(waypoint())
    claim_id = uuid4()
    quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {"quiz": [{"id": "q1", "target": {"claim_alias": "c8"}, "question": "Q?"}]}
    )

    with pytest.raises(CheckTargetError):
        resolve_targets(
            quiz,
            wedge="quiz",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={"c8": claim_id},
        )


def test_alias_target_still_requires_waypoint_parent() -> None:
    parent = node(waypoint()).model_copy(update={"kind": "error", "waypoint": None})
    quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {"quiz": [{"id": "q1", "target": {"claim_alias": "c1"}, "question": "Q?"}]}
    )

    with pytest.raises(CheckTargetError, match="parent"):
        resolve_targets(
            quiz,
            wedge="quiz",
            parent_node=parent,
            frame_claim_ids=[uuid4()],
            alias_map={"c1": uuid4()},
        )


def test_explain_back_resolves_targets_and_verdict_events() -> None:
    parent = node(waypoint())
    claim_id = uuid4()
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "verdicts": [
                {"target": {"key_point": 0}, "result": "passed", "explanation": "Good."},
                {"target": {"claim_alias": "c2"}, "result": "failed", "explanation": "Missed."},
            ]
        }
    )

    resolved = resolve_targets(
        grading,
        wedge="explain_back",
        parent_node=parent,
        frame_claim_ids=[claim_id],
        alias_map={"c2": claim_id},
    )

    assert resolved.key_point_claims == [KeyPointClaim(parent.id, 0, "First.")]
    assert resolved.events == [
        CheckEvent(KeyPointRef(parent.id, 0), "check_passed"),
        CheckEvent(claim_id, "check_failed"),
    ]
    assert resolved.answer.verdicts[0].question_id is None
    assert resolved.answer.verdicts[0].claim_id is None
    assert resolved.answer.verdicts[1].claim_id == claim_id


def test_explain_back_detects_key_point_and_alias_for_the_same_claim() -> None:
    parent = node(waypoint())
    claim_id = uuid4()
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "verdicts": [
                {"target": {"key_point": 0}, "result": "passed", "explanation": "Good."},
                {"target": {"claim_alias": "c1"}, "result": "passed", "explanation": "Good."},
            ]
        }
    )

    with pytest.raises(CheckTargetError, match="twice"):
        resolve_targets(
            grading,
            wedge="explain_back",
            parent_node=parent,
            frame_claim_ids=[claim_id],
            alias_map={"c1": claim_id},
            key_point_claim_ids={KeyPointRef(parent.id, 0): claim_id},
        )


def test_quiz_answer_reuses_parent_question_claim_and_rejects_duplicates() -> None:
    parent_waypoint = waypoint()
    claim_id = uuid4()
    parent_waypoint_quiz = QuizWaypoint.model_validate(
        parent_waypoint.model_dump()
        | {
            "quiz": [
                {
                    "id": "q1",
                    "target": {"key_point": 0},
                    "question": "Q?",
                    "claim_id": str(claim_id),
                },
                {
                    "id": "q2",
                    "target": {"key_point": 1},
                    "question": "Q2?",
                    "claim_id": str(uuid4()),
                },
            ]
        }
    )
    parent = node(parent_waypoint_quiz)
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {"verdicts": [{"question_id": "q1", "result": "partial", "explanation": "Some."}]}
    )

    resolved = resolve_targets(
        grading,
        wedge="quiz_answer",
        parent_node=parent,
        frame_claim_ids=[],
        alias_map={},
        answered_question_ids={"q1"},
    )

    assert resolved.key_point_claims == []
    assert resolved.events == [CheckEvent(claim_id, "check_partial")]
    assert resolved.answer.verdicts[0].claim_id == claim_id
    assert resolved.answer.verdicts[0].target is None

    duplicate = grading.model_copy(update={"verdicts": [grading.verdicts[0], grading.verdicts[0]]})
    with pytest.raises(CheckTargetError, match="twice"):
        resolve_targets(
            duplicate,
            wedge="quiz_answer",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
            answered_question_ids={"q1"},
        )

    with pytest.raises(CheckTargetError, match="every answered question"):
        resolve_targets(
            grading,
            wedge="quiz_answer",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
            answered_question_ids={"q1", "q2"},
        )


def test_quiz_answer_drops_unanswered_verdict_before_question_lookup() -> None:
    parent_quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "quiz": [
                {"id": "q1", "target": {"key_point": 0}, "question": "Q?"},
                {"id": "q2", "target": {"key_point": 1}, "question": "Q2?"},
            ]
        }
    )
    parent = node(parent_quiz)
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "verdicts": [
                {
                    "question_id": "q2",
                    "target": {"key_point": 99},
                    "result": "failed",
                    "explanation": "No.",
                }
            ]
        }
    )

    resolved = resolve_targets(
        grading,
        wedge="quiz_answer",
        parent_node=parent,
        frame_claim_ids=[],
        alias_map={},
        answered_question_ids=(),
    )

    assert resolved.answer.verdicts == []
    assert resolved.events == []

    with pytest.raises(CheckTargetError, match="every answered question"):
        resolve_targets(
            grading,
            wedge="quiz_answer",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
            answered_question_ids={"q1"},
        )


def test_quiz_answer_drops_unmatched_missing_and_blank_question_ids() -> None:
    parent_quiz = QuizWaypoint.model_validate(
        waypoint().model_dump()
        | {"quiz": [{"id": "q1", "target": {"key_point": 0}, "question": "Q?"}]}
    )
    parent = node(parent_quiz)
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {
            "verdicts": [
                {"result": "failed", "explanation": "Missing id."},
                {"question_id": " ", "result": "failed", "explanation": "Blank id."},
                {"question_id": "q1", "result": "failed", "explanation": "Unmatched."},
            ]
        }
    )

    resolved = resolve_targets(
        grading,
        wedge="quiz_answer",
        parent_node=parent,
        frame_claim_ids=[],
        alias_map={},
        answered_question_ids=(),
    )

    assert resolved.answer.verdicts == []
    assert resolved.events == []


def test_quiz_answer_requires_quiz_parent_even_when_verdicts_are_unmatched() -> None:
    parent = node(waypoint())
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {"verdicts": [{"question_id": "q1", "result": "failed", "explanation": "No."}]}
    )

    with pytest.raises(CheckTargetError, match="quiz waypoint"):
        resolve_targets(
            grading,
            wedge="quiz_answer",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
            answered_question_ids=(),
        )


def test_invalid_targets_and_wedge_parent_combinations_fail() -> None:
    parent = node(waypoint())
    grading = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {"verdicts": [{"target": {"key_point": 4}, "result": "passed", "explanation": "Good."}]}
    )

    with pytest.raises(CheckTargetError):
        resolve_targets(
            grading,
            wedge="explain_back",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
        )
    with pytest.raises(CheckTargetError):
        resolve_targets(
            grading,
            wedge="quiz_answer",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
        )

    negative = GradingWaypoint.model_validate(
        waypoint().model_dump()
        | {"verdicts": [{"target": {"key_point": -1}, "result": "passed", "explanation": "Good."}]}
    )
    with pytest.raises(CheckTargetError):
        resolve_targets(
            negative,
            wedge="explain_back",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
        )

    wrong_explain_shape = grading.model_copy(
        update={"verdicts": [grading.verdicts[0].model_copy(update={"question_id": "q1"})]}
    )
    with pytest.raises(CheckTargetError, match="explain-back"):
        resolve_targets(
            wrong_explain_shape,
            wedge="explain_back",
            parent_node=parent,
            frame_claim_ids=[],
            alias_map={},
        )
