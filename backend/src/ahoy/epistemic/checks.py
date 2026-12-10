"""Resolve model check targets into the claim inputs used by the store."""

from collections.abc import Collection, Mapping
from typing import NamedTuple
from uuid import UUID

from ahoy.epistemic.claims import CheckEvent, CheckKind, KeyPointClaim, KeyPointRef
from ahoy.harness.schemas import (
    CheckTarget,
    ClaimVerdict,
    GradingWaypoint,
    GraphNode,
    QuizWaypoint,
    Waypoint,
)


class CheckTargetError(ValueError):
    """A model check target does not identify a claim on this step's branch."""


class ResolvedChecks(NamedTuple):
    answer: QuizWaypoint | GradingWaypoint
    key_point_claims: list[KeyPointClaim]
    events: list[CheckEvent]


def _key_point_claim(
    target: CheckTarget,
    parent_node: GraphNode,
) -> tuple[KeyPointClaim, KeyPointRef]:
    parent = parent_node.waypoint
    if not isinstance(parent, Waypoint):
        raise CheckTargetError("check parent is not a waypoint")
    index = target.key_point
    if index is not None:
        if index < 0 or index >= len(parent.key_points):
            raise CheckTargetError("key point target is outside the parent waypoint")
        claim = KeyPointClaim(parent_node.id, index, parent.key_points[index].text)
        return claim, claim.ref
    raise CheckTargetError("target is not a key point")


def _target_claim(
    target: CheckTarget,
    parent_node: GraphNode,
    frame_claim_ids: set[UUID],
    alias_map: dict[str, UUID],
) -> tuple[KeyPointClaim | None, UUID | KeyPointRef]:
    claim_alias = target.claim_alias
    if claim_alias is not None:
        claim_id = alias_map.get(claim_alias)
        if claim_id is None or claim_id not in frame_claim_ids:
            raise CheckTargetError("claim alias is not in the step frame")
        return None, claim_id
    claim, ref = _key_point_claim(target, parent_node)
    return claim, ref


def _question_claim(verdict: ClaimVerdict, parent_node: GraphNode) -> UUID:
    parent = parent_node.waypoint
    if not isinstance(parent, QuizWaypoint) or verdict.question_id is None:
        raise CheckTargetError("quiz-answer parent is not a quiz waypoint")
    question = next((q for q in parent.quiz if q.id == verdict.question_id), None)
    if question is None or question.claim_id is None:
        raise CheckTargetError("quiz-answer question has no resolved claim")
    return question.claim_id


def _canonical_claim(
    claim: UUID | KeyPointRef,
    key_point_claim_ids: Mapping[KeyPointRef, UUID] | None,
) -> UUID | KeyPointRef:
    if isinstance(claim, KeyPointRef) and key_point_claim_ids is not None:
        return key_point_claim_ids.get(claim, claim)
    return claim


def _event(verdict: ClaimVerdict, claim: UUID | KeyPointRef) -> CheckEvent:
    event_kinds: dict[str, CheckKind] = {
        "passed": "check_passed",
        "partial": "check_partial",
        "failed": "check_failed",
    }
    return CheckEvent(
        claim,
        event_kinds[verdict.result],
    )


def resolve_targets(
    answer: QuizWaypoint | GradingWaypoint,
    *,
    wedge: str,
    parent_node: GraphNode,
    frame_claim_ids: list[UUID],
    alias_map: dict[str, UUID],
    answered_question_ids: Collection[str] = (),
    key_point_claim_ids: Mapping[KeyPointRef, UUID] | None = None,
) -> ResolvedChecks:
    """Resolve key-point and frame aliases without admitting sibling-branch aliases."""
    if parent_node.kind != "waypoint" or parent_node.waypoint is None:
        raise CheckTargetError("check parent is not a waypoint")
    frame = set(frame_claim_ids)
    claims: list[KeyPointClaim] = []
    events: list[CheckEvent] = []

    if wedge == "quiz" and isinstance(answer, QuizWaypoint):
        # KeyPointRefs stay in question order so the caller can attach inserted claim ids.
        questions = []
        for question in answer.quiz:
            claim, target = _target_claim(question.target, parent_node, frame, alias_map)
            if claim is not None:
                claims.append(claim)
            questions.append(
                question.model_copy(
                    update={"claim_id": target if isinstance(target, UUID) else None}
                )
            )
        return ResolvedChecks(answer.model_copy(update={"quiz": questions}), claims, [])

    if wedge not in {"explain_back", "quiz_answer"} or not isinstance(answer, GradingWaypoint):
        raise CheckTargetError("answer does not match the check wedge")
    if wedge == "quiz_answer" and not isinstance(parent_node.waypoint, QuizWaypoint):
        raise CheckTargetError("quiz-answer parent is not a quiz waypoint")
    resolved: list[ClaimVerdict] = []
    seen: set[UUID | KeyPointRef] = set()
    covered_question_ids: set[str] = set()
    for verdict in answer.verdicts:
        if wedge == "explain_back":
            if verdict.question_id is not None or verdict.target is None:
                raise CheckTargetError("explain-back verdict needs a target and no question id")
            claim, target = _target_claim(verdict.target, parent_node, frame, alias_map)
            if claim is not None and claim not in claims:
                claims.append(claim)
        else:
            if verdict.question_id is None or verdict.question_id not in answered_question_ids:
                continue
            if verdict.target is not None:
                raise CheckTargetError("quiz-answer verdict needs a question id and no target")
            target = _question_claim(verdict, parent_node)
            covered_question_ids.add(verdict.question_id)
        canonical = _canonical_claim(target, key_point_claim_ids)
        if canonical in seen:
            raise CheckTargetError("a grading node cannot check one claim twice")
        seen.add(canonical)
        events.append(_event(verdict, target))
        resolved.append(
            verdict.model_copy(update={"claim_id": target if isinstance(target, UUID) else None})
        )

    if wedge == "quiz_answer" and set(answered_question_ids) - covered_question_ids:
        raise CheckTargetError(
            "quiz-answer grading must include a verdict for every answered question"
        )
    return ResolvedChecks(answer.model_copy(update={"verdicts": resolved}), claims, events)
