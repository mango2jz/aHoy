"""The eval scorer (T16) on canned model outputs. Never calls a model."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from evals import run as eval_run
from evals.run import _MemoryRun, captain_marks
from evals.score import (
    Fact,
    count_syllables,
    explore_directions,
    facts_recalled,
    flesch_reading_ease,
    load_facts,
    score_doc_intake,
    score_doc_turn,
    score_turn,
)

from ahoy.harness.loop import StepContext
from ahoy.harness.runner import OVERVIEW_WEDGE
from ahoy.harness.schemas import INTAKE_WEDGE, GraphNode, Intake, Session, Step, Waypoint
from ahoy.providers.mock import MockProvider
from ahoy.sources.models import ExtractedDocument, Paragraph, Section

FACTS_YAML = Path(__file__).resolve().parents[1] / "evals" / "facts.yaml"
DOC_FIXTURE = Path(__file__).resolve().parents[1] / "evals" / "doc_fixture"


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.ts").write_text("".join(f"line {i}\n" for i in range(1, 11)))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "dev.pem").write_text("secret\n")
    return tmp_path


def answer(*refs: tuple[str, int, int], summary: str = "It reads the file. It is short.") -> str:
    return json.dumps(
        {
            "action": "answer",
            "answer": {
                "title": "T",
                "summary": summary,
                "key_points": [{"text": "a"}, {"text": "b"}],
                "refs": [
                    {"kind": "code", "path": p, "start_line": s, "end_line": e, "note": "n"}
                    for p, s, e in refs
                ],
                "next_moves": [],
                "confidence": "high",
            },
        }
    )


def doc_answer(*refs: tuple[str, int, int, str]) -> str:
    return json.dumps(
        {
            "action": "answer",
            "answer": {
                "title": "T",
                "summary": "This document explains the result.",
                "key_points": [{"text": "a"}, {"text": "b"}],
                "refs": [
                    {
                        "kind": "doc",
                        "section_id": section,
                        "start_par": start,
                        "end_par": end,
                        "quote": quote,
                        "note": "n",
                    }
                    for section, start, end, quote in refs
                ],
                "next_moves": [],
                "confidence": "high",
            },
        }
    )


@pytest.fixture
def extracted_doc() -> ExtractedDocument:
    paragraph = "The blueglass lattice stores heat in folded ceramic cells."
    return ExtractedDocument(
        extractor="trafilatura/2.0.0",
        title="Blueglass lattices",
        sections=[Section(id="s1", title="Findings", paragraphs=[Paragraph(n=1, text=paragraph)])],
        char_count=len(paragraph),
    )


def test_good_answer(snapshot: Path) -> None:
    s = score_turn(answer(("src/app.ts", 1, 10)), snapshot)
    assert (s.valid_json, s.refs_valid, s.refs_total, s.summary_words) == (True, 1, 1, 7)
    assert s.flesch is not None


def test_malformed_json(snapshot: Path) -> None:
    s = score_turn('{"action": "answer", "answer": {', snapshot)
    assert (s.valid_json, s.refs_total, s.summary_words, s.flesch) == (False, 0, 0, None)


def test_schema_invalid_json(snapshot: Path) -> None:
    raw = json.dumps({"action": "answer", "answer": {"title": "T"}})
    assert not score_turn(raw, snapshot).valid_json


def test_tool_turn_is_not_an_answer(snapshot: Path) -> None:
    raw = json.dumps({"action": "tool", "tool": "list_dir", "args": {}, "why": "w"})
    assert not score_turn(raw, snapshot).valid_json


@pytest.mark.parametrize(
    "ref",
    [
        ("src/missing.ts", 1, 2),  # missing file
        ("src/app.ts", 5, 11),  # past the last line
        ("src/app.ts", 0, 3),  # lines start at 1
        ("src/app.ts", 4, 3),  # reversed
        ("config/dev.pem", 1, 1),  # denylisted
        ("../etc/passwd", 1, 1),  # escapes the snapshot
    ],
)
def test_bad_code_ref(snapshot: Path, ref: tuple[str, int, int]) -> None:
    s = score_turn(answer(("src/app.ts", 1, 2), ref), snapshot)
    assert (s.valid_json, s.refs_valid, s.refs_total) == (True, 1, 2)


def test_document_refs_use_production_quote_check(extracted_doc: ExtractedDocument) -> None:
    score = score_doc_turn(
        doc_answer(
            ("s1", 1, 1, "BLUEGLASS lattice stores heat"),
            ("s1", 1, 1, "blueglass lattice stores cold"),
            ("s2", 1, 1, "blueglass lattice stores heat"),
        ),
        extracted_doc,
    )
    assert (score.valid_json, score.refs_valid, score.refs_total) == (True, 1, 3)


def test_document_scorer_counts_code_refs_as_invalid(extracted_doc: ExtractedDocument) -> None:
    raw = json.loads(doc_answer(("s1", 1, 1, "blueglass lattice stores heat")))
    raw["answer"]["refs"].append(
        {"kind": "code", "path": "src/a.py", "start_line": 1, "end_line": 1, "note": "n"}
    )
    score = score_doc_turn(json.dumps(raw), extracted_doc)
    assert (score.refs_valid, score.refs_total) == (1, 2)


def test_intake_document_refs_use_production_quote_check(extracted_doc: ExtractedDocument) -> None:
    raw = json.dumps(
        {
            "action": "answer",
            "intake": {
                "title": "Intake",
                "summary": "Summary",
                "claims": [
                    {
                        "text": "The lattice stores heat.",
                        "kind": "core",
                        "load_bearing": True,
                        "refs": [
                            {
                                "kind": "doc",
                                "section_id": "s1",
                                "start_par": 1,
                                "end_par": 1,
                                "quote": "the blueglass lattice stores heat",
                                "note": "n",
                            }
                        ],
                    },
                    {
                        "text": "The lattice stores cold.",
                        "kind": "core",
                        "load_bearing": True,
                        "refs": [
                            {
                                "kind": "doc",
                                "section_id": "s1",
                                "start_par": 1,
                                "end_par": 1,
                                "quote": "the lattice stores cold",
                                "note": "n",
                            }
                        ],
                    },
                ],
            },
        }
    )
    assert score_doc_intake(raw, extracted_doc) == (1, 2)


def test_planted_fabricated_document_quotes_all_fail(extracted_doc: ExtractedDocument) -> None:
    planted = [
        ("s1", 1, 1, "the lattice stores sunlight"),
        ("s1", 1, 1, "ceramic cells release no heat"),
        ("s9", 1, 1, "the blueglass lattice stores heat"),
    ]
    score = score_doc_turn(doc_answer(*planted), extracted_doc)
    assert score.refs_total == len(planted)
    assert score.refs_valid == 0


def test_fixture_planted_fabricated_quotes_all_fail() -> None:
    doc = ExtractedDocument.model_validate_json((DOC_FIXTURE / "extracted.json").read_text())
    refs = json.loads((DOC_FIXTURE / "fabricated_refs.json").read_text())
    raw = json.dumps(
        {
            "action": "answer",
            "answer": {
                "title": "Fabricated references",
                "summary": "These references are deliberately false.",
                "key_points": [{"text": "a"}, {"text": "b"}],
                "refs": refs,
                "next_moves": [],
                "confidence": "low",
            },
        }
    )
    score = score_doc_turn(raw, doc)
    assert score.refs_total == len(refs) == 3
    assert score.refs_valid == 0


def _waypoint(labels: list[str]) -> Waypoint:
    return Waypoint.model_validate(
        {
            "title": "T",
            "summary": "S",
            "key_points": [{"text": "a"}, {"text": "b"}],
            "refs": [],
            "next_moves": [
                {"label": label, "instruction": f"Ask about {label}.", "target": "goal"}
                for label in labels
            ],
            "confidence": "high",
        }
    )


def test_explore_direction_metrics() -> None:
    metrics = explore_directions(
        [
            _waypoint(["Heat transfer", "Cell geometry"]),
            _waypoint(["Deeper", "A very long exploratory label for geometry"]),
            _waypoint(["Deeper", "Cell geometry", "Novel materials"]),
        ]
    )
    assert (metrics["waypoint_count"], metrics["compliant_count"], metrics["share_pct"]) == (
        3,
        1,
        pytest.approx(100 / 3),
    )
    assert metrics["per_waypoint"] == [
        {
            "labels": ["Heat transfer", "Cell geometry"],
            "fixed_verbs": [],
            "directions_count": 2,
            "count_valid": True,
            "labels_valid": True,
            "no_fixed_verb": True,
            "compliant": True,
        },
        {
            "labels": ["Deeper", "A very long exploratory label for geometry"],
            "fixed_verbs": [{"label": "Deeper", "verb": "deeper"}],
            "directions_count": 2,
            "count_valid": True,
            "labels_valid": False,
            "no_fixed_verb": False,
            "compliant": False,
        },
        {
            "labels": ["Deeper", "Cell geometry", "Novel materials"],
            "fixed_verbs": [{"label": "Deeper", "verb": "deeper"}],
            "directions_count": 3,
            "count_valid": True,
            "labels_valid": True,
            "no_fixed_verb": False,
            "compliant": False,
        },
    ]


def test_explore_fixed_move_near_matches_are_not_duplicates() -> None:
    metrics = explore_directions([_waypoint(["Deepers", "Show sources café"])])
    assert metrics["per_waypoint"][0]["no_fixed_verb"] is True


@pytest.mark.parametrize("labels", [[], ["One"], ["One", "Two", "Three", "Four", "Five", "Six"]])
def test_explore_direction_count_must_be_two_through_five(labels: list[str]) -> None:
    metrics = explore_directions([_waypoint(labels)])
    assert metrics["per_waypoint"][0]["count_valid"] is False


def test_facts_hit_and_miss() -> None:
    facts = [
        Fact("a", "q", ("HARD_CAP_MS", "14 * 60 * 1000"), "f"),
        Fact("b", "q", ("MAX_ACTIVE_SESSIONS", "= 3"), "f"),
        Fact("c", "q", ("WAV_TARGET_RATE", "16_000"), "f"),
    ]
    texts = ["`hard_cap_ms` is 14*60*1000.", "MAX_ACTIVE_SESSIONS is set to 5", "rate 16000"]
    assert facts_recalled(texts, facts) == [True, False, False]
    assert facts_recalled(["WAV_TARGET_RATE = 16000"], facts) == [False, False, True]


def test_facts_file_loads() -> None:
    facts = load_facts(FACTS_YAML)
    assert len(facts) == 10
    assert facts_recalled([], facts) == [False] * 10


def test_flesch_and_syllables() -> None:
    assert [count_syllables(w) for w in ("cat", "make", "table", "reading")] == [1, 1, 2, 2]
    easy = flesch_reading_ease("The cat sat. The dog ran.")
    hard = flesch_reading_ease(
        "Idempotent reconciliation necessitates deterministic serialization."
    )
    assert easy is not None and hard is not None and easy > 90 > 0 > hard
    assert flesch_reading_ease("") is None
    assert flesch_reading_ease("`code` ```x = 1```") is None


def test_failed_steps_leave_refs_and_flesch_out() -> None:
    from evals.run import StepResult, format_table, summarize
    from evals.score import TurnScore

    good = StepResult("custom", True, TurnScore(True, 1, 2, 10, 60.0), True)
    bad = StepResult("custom", False, TurnScore(False, 5, 5, 99, 10.0), False)
    rep = summarize([good, bad], [], [], "mock")
    assert rep["code_refs"] == {"valid": 1, "total": 2}
    assert rep["mean_flesch"] == 60.0
    assert rep["mean_summary_words"] == 10
    assert rep["valid_json_pct"] == 50.0
    assert rep["valid_json_first_try_pct"] == 50.0
    assert "mock: plumbing only" in format_table(rep)


@pytest.mark.parametrize(
    ("label", "compliant"),
    [
        ("Go deeper", False),
        ("Simpler explanation", False),
        ("Show the source", False),
        ("Heat transfer", True),
    ],
)
def test_explore_fixed_verb_phrase_inside_label_is_a_duplicate(label: str, compliant: bool) -> None:
    metrics = explore_directions([_waypoint([label, "Cell geometry"])])
    assert metrics["per_waypoint"][0]["no_fixed_verb"] is compliant
    assert [f["label"] for f in metrics["per_waypoint"][0]["fixed_verbs"]] == (
        [] if compliant else [label]
    )


def _intake_node() -> GraphNode:
    claims = [
        {"text": f"Claim number {i}.", "kind": "core", "load_bearing": i == 1, "refs": []}
        for i in range(1, 5)
    ]
    return GraphNode(
        id=uuid4(),
        session_id=uuid4(),
        step_id=uuid4(),
        parent_id=uuid4(),
        kind="intake",
        model="mock",
        created_at=datetime.now(UTC),
        intake=Intake.model_validate({"title": "T", "summary": "S", "claims": claims}),
    )


def test_eval_captain_marks_claims_like_the_intake_route() -> None:
    marked = captain_marks(_intake_node())
    assert [c.status for c in marked] == [
        "declared_known",
        "declared_unsure",
        "unassessed",
        "unassessed",
        "declared_unknown",
    ]
    assert marked[-1].claim.origin == "captain_added"
    assert [e.kind for c in marked for e in c.events] == [
        "declared_known",
        "declared_unsure",
        "declared_unknown",
    ]


def test_overview_frame_holds_the_declared_statuses(tmp_path: Path) -> None:
    node = _intake_node()
    session = Session(
        id=node.session_id,
        owner_id=uuid4(),
        source_kind="web_url",
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        status="ready",
        created_at=datetime.now(UTC),
        goal="A goal.",
        intake_submitted_at=datetime.now(UTC),
    )
    step = Step(
        id=uuid4(),
        session_id=session.id,
        parent_node_id=node.id,
        steered_by=session.owner_id,
        wedge=OVERVIEW_WEDGE,
        instruction="Overview.",
        mode="read_only",
        provider="mock",
        model="mock",
        status="queued",
        created_at=datetime.now(UTC),
    )
    ctx = StepContext(
        step=step,
        session=session,
        mode="read_only",
        allowlist=(),
        model="mock",
        provider=MockProvider([]),
        snapshot_root=tmp_path,
    )
    run = _MemoryRun(ctx, [node])
    asyncio.run(run.start())
    assert run.frame is not None
    assert run.frame.goal == "A goal."
    assert [c.status for c in run.frame.claims] == [
        "declared_known",
        "declared_unsure",
        "unassessed",
        "unassessed",
        "declared_unknown",
    ]


def test_intake_failure_is_a_failed_row_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(eval_run, "make_provider", lambda _model: (MockProvider([]), "mock-x"))
    results, texts = asyncio.run(eval_run.run_script("gemini/fake", tmp_path))
    assert texts == []
    assert [(r.wedge, r.ok) for r in results] == [(INTAKE_WEDGE, False)]
    assert results[0].error
    report = eval_run.summarize(results, [], [], "gemini/fake")
    assert report["per_step"][0]["ok"] is False
    assert "valid JSON" in eval_run.format_table(report)
