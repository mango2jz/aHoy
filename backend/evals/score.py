"""Scoring for the eval harness (T16): pure functions over a model reply and a snapshot.

No I/O beyond reading files under `snapshot_root` (through the harness's own ref check).

Fact matching rule (what `facts.yaml` implies): a fact is recalled when every one of its
keywords appears in the run's answer text. Keywords are matched case-insensitively with
whitespace, backticks and digit-group underscores ignored on both sides, so "= 3" matches
"=3" and "16_000" matches "16000".
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ahoy.harness.loop import verify_refs
from ahoy.harness.schemas import AnswerTurn, CodeRef, DocRef, IntakeTurn, Waypoint, turn_adapter
from ahoy.sources.doc_tools import check_doc_ref
from ahoy.sources.models import ExtractedDocument


@dataclass(frozen=True)
class TurnScore:
    valid_json: bool  # parses AND validates as an answer turn of the wire model
    refs_valid: int
    refs_total: int
    summary_words: int
    flesch: float | None  # Flesch reading ease of the summary; None if there is no text


@dataclass(frozen=True)
class Fact:
    id: str
    question: str
    keywords: tuple[str, ...]
    expected_file: str


def load_facts(path: Path) -> list[Fact]:
    raw: list[dict[str, Any]] = yaml.safe_load(path.read_text())
    return [
        Fact(
            id=str(f["id"]),
            question=str(f["question"]),
            keywords=tuple(str(k) for k in f["keywords"]),
            expected_file=str(f["expected_file"]),
        )
        for f in raw
    ]


# --- Flesch reading ease ------------------------------------------------------------------

_WORD = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_SENTENCE_END = re.compile(r"[.!?]+(?:\s|$)")
_CODE = re.compile(r"```.*?```|`[^`]*`", re.DOTALL)
_VOWEL_GROUP = re.compile(r"[aeiouy]+")


def count_syllables(word: str) -> int:
    """Vowel-group heuristic: drop a silent final 'e' (not 'le'), at least one syllable."""
    w = word.lower().replace("'", "")
    n = len(_VOWEL_GROUP.findall(w))
    if w.endswith("e") and not w.endswith("le") and n > 1:
        n -= 1
    return max(n, 1)


def flesch_reading_ease(text: str) -> float | None:
    """206.835 - 1.015 * words/sentences - 84.6 * syllables/words, over prose only
    (inline and fenced code removed); None when the text has no words."""
    prose = _CODE.sub(" ", text)
    words = _WORD.findall(prose)
    if not words:
        return None
    sentences = max(len(_SENTENCE_END.findall(prose)), 1)
    syllables = sum(count_syllables(w) for w in words)
    return 206.835 - 1.015 * (len(words) / sentences) - 84.6 * (syllables / len(words))


# --- turn scoring ---------------------------------------------------------------------------

_EMPTY = TurnScore(False, 0, 0, 0, None)


def score_turn(raw: str, snapshot_root: Path) -> TurnScore:
    """Score one raw model reply. Not valid JSON for the answer wire model scores `_EMPTY`.
    Refs are checked by the harness's own `verify_refs`."""
    try:
        turn = turn_adapter.validate_json(raw)
    except ValidationError:
        return _EMPTY
    if not isinstance(turn, AnswerTurn):
        return _EMPTY
    wp = verify_refs(snapshot_root, turn.answer)
    if not isinstance(wp, Waypoint):  # an AnswerTurn always carries a waypoint
        return _EMPTY
    return TurnScore(
        valid_json=True,
        refs_valid=sum(r.valid for r in wp.refs),
        refs_total=len(wp.refs),
        summary_words=len(wp.summary.split()),
        flesch=flesch_reading_ease(wp.summary),
    )


def score_doc_turn(raw: str, doc: ExtractedDocument) -> TurnScore:
    """Score a document answer using the production quote and anchor check."""
    try:
        turn = turn_adapter.validate_json(raw)
    except ValidationError:
        return _EMPTY
    if not isinstance(turn, AnswerTurn):
        return _EMPTY
    refs = turn.answer.refs
    return TurnScore(
        valid_json=True,
        refs_valid=sum(isinstance(ref, DocRef) and check_doc_ref(doc, ref) for ref in refs),
        refs_total=len(refs),
        summary_words=len(turn.answer.summary.split()),
        flesch=flesch_reading_ease(turn.answer.summary),
    )


def score_doc_intake(raw: str, doc: ExtractedDocument) -> tuple[int, int]:
    """Count valid and total document refs in one valid Intake answer."""
    try:
        turn = IntakeTurn.model_validate_json(raw)
    except ValidationError:
        return 0, 0
    refs = [ref for claim in turn.intake.claims for ref in claim.refs]
    return sum(isinstance(ref, DocRef) and check_doc_ref(doc, ref) for ref in refs), len(refs)


# Fixed labels combine spec/steering.md's first ring with the system prompt's Learn ring.
_FIXED_MOVES = {
    "deeper",
    "zoom out",
    "show source",
    "learn",
    "explore",
    "custom",
    "allow blocked",
    "simpler",
    "explain it back",
    "quiz me",
    "challenge",
}


def _move_label(label: str) -> str:
    words = []
    for char in unicodedata.normalize("NFKC", label).casefold():
        words.append(char if char.isalnum() else " ")
    return " ".join(word for word in "".join(words).split() if word not in {"a", "an", "the"})


def _fixed_move(label: str) -> str | None:
    """The fixed verb whose phrase appears in `label`, if any (first in sorted order)."""
    words = _move_label(label).split()
    for move in sorted(_FIXED_MOVES):
        phrase = _move_label(move).split()
        if any(words[i : i + len(phrase)] == phrase for i in range(len(words) - len(phrase) + 1)):
            return move
    return None


def explore_directions(waypoints: Sequence[Waypoint]) -> dict[str, Any]:
    """Report whether each waypoint has 2-5 short Explore directions with new labels."""
    per_waypoint = []
    for waypoint in waypoints:
        moves = waypoint.next_moves
        count_valid = 2 <= len(moves) <= 5
        labels_valid = all(1 <= len(move.label.split()) <= 5 for move in moves)
        fixed = [
            {"label": move.label, "verb": verb}
            for move in moves
            if (verb := _fixed_move(move.label)) is not None
        ]
        no_fixed_verb = not fixed
        per_waypoint.append(
            {
                # The labels and any fixed verb they repeat, so a failure can be inspected.
                "labels": [move.label for move in moves],
                "fixed_verbs": fixed,
                "directions_count": len(moves),
                "count_valid": count_valid,
                "labels_valid": labels_valid,
                "no_fixed_verb": no_fixed_verb,
                "compliant": count_valid and labels_valid and no_fixed_verb,
            }
        )
    compliant = sum(item["compliant"] for item in per_waypoint)
    total = len(per_waypoint)
    return {
        "waypoint_count": total,
        "compliant_count": compliant,
        "share_pct": 100.0 * compliant / total if total else 0.0,
        "per_waypoint": per_waypoint,
    }


# --- facts ----------------------------------------------------------------------------------


def waypoint_text(wp: Waypoint) -> str:
    """Everything a captain reads in a waypoint, for fact matching."""
    parts = [wp.title, wp.summary, *(p.text for p in wp.key_points)]
    parts += [f"{r.path} {r.note}" for r in wp.refs if isinstance(r, CodeRef)]
    return "\n".join(parts)


def _norm(text: str) -> str:
    text = re.sub(r"(?<=\d)_(?=\d)", "", text.lower())
    return re.sub(r"[\s`]+", "", text)


def facts_recalled(texts: list[str], facts: list[Fact]) -> list[bool]:
    """One flag per fact: every keyword appears in the joined texts (see module docstring)."""
    haystack = _norm("\n".join(texts))
    return [all(_norm(k) in haystack for k in f.keywords) for f in facts]
