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

ALIAS_ATTEMPTS = 5


def alias(alias_no: int) -> str:
    return f"c{alias_no}"


class IntakeMark(NamedTuple):
    claim_id: UUID
    mark: Mark


class AddedClaim(NamedTuple):
    text: str
    mark: Mark


class KeyPointRef(NamedTuple):
    origin_node_id: UUID
    key_point_index: int


class KeyPointClaim(NamedTuple):
    origin_node_id: UUID
    key_point_index: int
    text: str

    @property
    def ref(self) -> KeyPointRef:
        return KeyPointRef(self.origin_node_id, self.key_point_index)


ClaimRef = UUID | KeyPointRef


class CheckEvent(NamedTuple):
    claim: ClaimRef
    kind: CheckKind


class OverviewStepSpec(NamedTuple):
    instruction: str
    mode: Literal["read_only", "safe", "auto"]
    provider: str
    model: str


class ClaimOnPath(NamedTuple):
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
