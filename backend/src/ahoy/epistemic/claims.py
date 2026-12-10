"""Claim inputs and results of the claim store calls (spec/claims.md -> Claims).

The store calls themselves live in `ahoy.store.repo` (one transaction each, the store's lock
order); this module holds the plain types they take and return, so the harness and the API
can build them without touching the store. Nothing here talks to the database.
"""

from typing import Literal, NamedTuple
from uuid import UUID

from ahoy.epistemic.status import ClaimStatus
from ahoy.harness.schemas import Claim, ClaimEvent, ClaimEventKind

Mark = Literal["known", "unsure", "unknown"]
CheckKind = Literal["check_passed", "check_partial", "check_failed"]

DECLARATION_OF_MARK: dict[Mark, ClaimEventKind] = {
    "known": "declared_known",
    "unsure": "declared_unsure",
    "unknown": "declared_unknown",
}

# Bounded retries of an alias_no that lost a race on (session_id, alias_no).
ALIAS_ATTEMPTS = 5


def alias(alias_no: int) -> str:
    """The alias a claim goes by in frames and model output ("c3")."""
    return f"c{alias_no}"


class IntakeMark(NamedTuple):
    """The captain's mark on one intake candidate."""

    claim_id: UUID
    mark: Mark


class AddedClaim(NamedTuple):
    """A claim the captain typed at intake, with its own mark."""

    text: str
    mark: Mark


class KeyPointRef(NamedTuple):
    """A waypoint key point, the identity of its (one) key-point claim."""

    origin_node_id: UUID
    key_point_index: int


class KeyPointClaim(NamedTuple):
    """A key point to make (or find) the claim of."""

    origin_node_id: UUID
    key_point_index: int
    text: str

    @property
    def ref(self) -> KeyPointRef:
        return KeyPointRef(self.origin_node_id, self.key_point_index)


# What a check event names: an existing claim by id, or a key point of this call.
ClaimRef = UUID | KeyPointRef


class CheckEvent(NamedTuple):
    claim: ClaimRef
    kind: CheckKind


class OverviewStepSpec(NamedTuple):
    """The Overview `steps` row that intake submission starts."""

    instruction: str
    mode: Literal["read_only", "safe", "auto"]
    provider: str
    model: str


class ClaimOnPath(NamedTuple):
    """A claim seen from a node: its on-path events only and the status derived from them."""

    claim: Claim
    events: list[ClaimEvent]
    status: ClaimStatus


__all__ = [
    "ALIAS_ATTEMPTS",
    "DECLARATION_OF_MARK",
    "AddedClaim",
    "CheckEvent",
    "CheckKind",
    "ClaimOnPath",
    "ClaimRef",
    "IntakeMark",
    "KeyPointClaim",
    "KeyPointRef",
    "Mark",
    "OverviewStepSpec",
    "alias",
]
