"""Claim status derivation (spec/claims.md -> Status derivation): hand cases and a property
test over every event sequence up to length 6 (no new dependency)."""

import itertools
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ahoy.epistemic.status import ClaimStatus, derive_status

KINDS = (
    "declared_known",
    "declared_unsure",
    "declared_unknown",
    "check_passed",
    "check_partial",
    "check_failed",
)
T0 = datetime(2026, 1, 1, tzinfo=UTC)
ON = uuid4()  # a node on the path
OFF = uuid4()  # a node in a sibling branch
PATH = frozenset({ON})
STEPS = [uuid4() for _ in range(6)]


@dataclass(frozen=True)
class Ev:
    id: UUID
    node_id: UUID
    step_id: UUID | None
    kind: str
    created_at: datetime


def ev(i: int, kind: str, *, on: bool = True, step: UUID | None = None) -> Ev:
    if step is None and kind.startswith("check_"):
        step = STEPS[i % len(STEPS)]
    return Ev(uuid4(), ON if on else OFF, step, kind, T0 + timedelta(seconds=i))


def seq(*kinds: str) -> list[Ev]:
    return [ev(i, k) for i, k in enumerate(kinds)]


# --- hand cases --------------------------------------------------------------------------


def test_no_events_is_unassessed() -> None:
    assert derive_status([], PATH) == "unassessed"


def test_passes_in_two_steps_validate() -> None:
    assert derive_status(seq("declared_unsure", "check_passed", "check_passed"), PATH) == (
        "validated"
    )


def test_two_passes_in_one_step_pass_once() -> None:
    step = uuid4()
    events = [ev(0, "check_passed", step=step), ev(1, "check_passed", step=step)]
    assert derive_status(events, PATH) == "passed_once"


def test_pass_then_fail_is_challenged() -> None:
    assert derive_status(seq("check_passed", "check_passed", "check_failed"), PATH) == (
        "challenged"
    )


def test_partial_counts_as_not_passed() -> None:
    assert derive_status(seq("check_passed", "check_partial"), PATH) == "challenged"
    # Only passes after the latest partial count.
    assert derive_status(seq("check_passed", "check_partial", "check_passed"), PATH) == (
        "passed_once"
    )


def test_declarations_only_take_the_latest() -> None:
    assert derive_status(seq("declared_known", "declared_unknown"), PATH) == "declared_unknown"
    assert derive_status(seq("declared_unknown", "declared_unsure"), PATH) == "declared_unsure"
    assert derive_status(seq("declared_unsure", "declared_known"), PATH) == "declared_known"


def test_a_check_outranks_any_declaration() -> None:
    assert derive_status(seq("check_failed", "declared_known"), PATH) == "challenged"


def test_order_is_created_at_then_id_not_input_order() -> None:
    events = seq("check_failed", "check_passed")
    assert derive_status(list(reversed(events)), PATH) == "passed_once"
    tied = [
        Ev(UUID(int=2), ON, STEPS[0], "check_failed", T0),
        Ev(UUID(int=1), ON, STEPS[1], "check_passed", T0),
    ]
    assert derive_status(tied, PATH) == "challenged"  # same time: the larger id is later


def test_off_path_events_are_ignored() -> None:
    events = [ev(0, "declared_known"), ev(1, "check_failed", on=False)]
    assert derive_status(events, PATH) == "declared_known"
    assert derive_status([ev(0, "check_passed", on=False)], PATH) == "unassessed"


# --- property test -----------------------------------------------------------------------
# An independent oracle: one predicate per rule, written from the spec text, without the
# first-match ordering. Exactly one must hold for every sequence.


class Seen:
    """What the oracle reads: the on-path events in order, and the checks among them."""

    def __init__(self, events: Sequence[Ev]) -> None:
        self.on = sorted(
            (e for e in events if e.node_id in PATH), key=lambda e: (e.created_at, e.id)
        )
        self.checks = [e for e in self.on if e.kind.startswith("check_")]
        misses = [i for i, e in enumerate(self.checks) if e.kind != "check_passed"]
        tail = self.checks[misses[-1] + 1 :] if misses else self.checks
        self.pass_steps = len({e.step_id for e in tail})

    def last_check_passed(self) -> bool:
        return bool(self.checks) and self.checks[-1].kind == "check_passed"

    def only_declarations_latest(self, kind: str) -> bool:
        return bool(self.on) and not self.checks and self.on[-1].kind == kind


ORACLE: dict[ClaimStatus, Callable[[Seen], bool]] = {
    "unassessed": lambda s: not s.on,
    "challenged": lambda s: bool(s.checks) and s.checks[-1].kind != "check_passed",
    "validated": lambda s: s.last_check_passed() and s.pass_steps >= 2,
    "passed_once": lambda s: s.last_check_passed() and s.pass_steps == 1,
    "declared_known": lambda s: s.only_declarations_latest("declared_known"),
    "declared_unsure": lambda s: s.only_declarations_latest("declared_unsure"),
    "declared_unknown": lambda s: s.only_declarations_latest("declared_unknown"),
}

MAX_LEN = 6
FULL_MASK_LEN = 4  # every on/off assignment up to this length; sampled masks above it


def _masks(n: int, full: bool) -> Iterator[tuple[bool, ...]]:
    if full and n <= FULL_MASK_LEN:
        yield from itertools.product((True, False), repeat=n)
        return
    yield (True,) * n
    yield tuple(i % 2 == 0 for i in range(n))
    if not full:
        return
    yield (False,) * n
    yield tuple(i % 2 == 1 for i in range(n))
    yield tuple(i != n - 1 for i in range(n))  # the latest event off-path
    yield tuple(i != 0 for i in range(n))


StepOf = Callable[[int], UUID]
STEP_SCHEMES: dict[str, StepOf] = {
    "distinct": lambda i: STEPS[i],
    "pairs": lambda i: STEPS[i // 2],  # two events per step
    "one_step": lambda i: STEPS[0],
}


def _check(events: Sequence[Ev]) -> None:
    seen = Seen(events)
    holding = [status for status, rule in ORACLE.items() if rule(seen)]
    assert len(holding) == 1, (holding, events)
    assert derive_status(events, PATH) == holding[0], events
    on_only = [e for e in events if e.node_id in PATH]
    assert derive_status(on_only, PATH) == holding[0]


@pytest.mark.parametrize("scheme", list(STEP_SCHEMES))
def test_every_sequence_matches_exactly_one_rule(scheme: str) -> None:
    step_of = STEP_SCHEMES[scheme]
    ids = [UUID(int=i + 1) for i in range(MAX_LEN)]
    count = 0
    for n in range(MAX_LEN + 1):
        for kinds in itertools.product(KINDS, repeat=n):
            # The on/off spread is enumerated with distinct steps; the step schemes that
            # repeat step ids are what the other runs vary.
            for mask in _masks(n, full=scheme == "distinct"):
                events = [
                    Ev(
                        ids[i],
                        ON if mask[i] else OFF,
                        step_of(i) if k.startswith("check_") else None,
                        k,
                        T0 + timedelta(seconds=i),
                    )
                    for i, k in enumerate(kinds)
                ]
                _check(events)
                count += 1
    assert count > (300_000 if scheme == "distinct" else 100_000)
