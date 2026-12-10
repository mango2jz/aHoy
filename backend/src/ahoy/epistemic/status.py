"""Claim status derivation (spec/claims.md -> Claims -> Status derivation).

A status is never stored: it is derived from a claim's events as seen from one node, using
only the events whose node is on that node's root path. That keeps claims append-only and
keeps sibling branches apart (a check in branch A never changes what branch B sees).
"""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

ClaimStatus = Literal[
    "unassessed",
    "challenged",
    "validated",
    "passed_once",
    "declared_known",
    "declared_unsure",
    "declared_unknown",
]

CHECK_PASSED = "check_passed"
NOT_PASSED_CHECKS = frozenset({"check_failed", "check_partial"})  # partial is not a pass
CHECK_KINDS = NOT_PASSED_CHECKS | {CHECK_PASSED}
PASSES_FOR_VALIDATED = 2


class EventLike(Protocol):
    """What derivation reads of a claim event (ClaimEvent satisfies it)."""

    @property
    def id(self) -> UUID: ...
    @property
    def node_id(self) -> UUID: ...
    @property
    def step_id(self) -> UUID | None: ...
    @property
    def kind(self) -> str: ...
    @property
    def created_at(self) -> datetime: ...


def on_path_events[E: EventLike](events: Sequence[E], on_path: Collection[UUID]) -> list[E]:
    """The events whose node is on the path, ordered by (created_at, id)."""
    return sorted((e for e in events if e.node_id in on_path), key=lambda e: (e.created_at, e.id))


def derive_status(events: Sequence[EventLike], on_path: Collection[UUID]) -> ClaimStatus:
    """A claim's status seen from a node whose root path is `on_path` (its node ids).

    Rules, first match wins: 1. no on-path events -> unassessed; 2. the latest check is
    failed or partial -> challenged; 3. the latest check passed -> validated if the passes
    after the most recent failed/partial check come from 2+ distinct steps, else
    passed_once; 4. declarations only -> the latest declaration.
    """
    seen = on_path_events(events, on_path)
    if not seen:
        return "unassessed"
    checks = [e for e in seen if e.kind in CHECK_KINDS]
    if checks:
        if checks[-1].kind in NOT_PASSED_CHECKS:
            return "challenged"
        steps: set[UUID | None] = set()
        for event in reversed(checks):
            if event.kind in NOT_PASSED_CHECKS:
                break
            steps.add(event.step_id)
        return "validated" if len(steps) >= PASSES_FOR_VALIDATED else "passed_once"
    latest = seen[-1].kind  # no checks, so every event is a declaration
    if latest == "declared_known":
        return "declared_known"
    if latest == "declared_unsure":
        return "declared_unsure"
    if latest == "declared_unknown":
        return "declared_unknown"
    raise ValueError(f"unknown claim event kind {latest!r}")
