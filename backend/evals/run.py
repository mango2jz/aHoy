"""`ahoy-eval --model mock|gemini/<id> [--out report.json]` (T57).

Runs Intake and a fixed five-waypoint repo script plus document Intake, Overview and three
fixed document steers through the production step loop. Persistence is in memory. The repo
uses MockGitHub for repository metadata and the checked-in fixture snapshot. The document
uses the extracted paper fixture through production document tools. Both retain the model
turns, tools, answer validation, one-retry and reference checks.

`--model mock` replays canned answers (it proves the plumbing, not the model). Real Gemini
reads GEMINI_API_KEY from settings like the app does; the key is never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import statistics
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4, uuid5

from ahoy.epistemic.claims import DECLARATION_OF_MARK, ClaimOnPath
from ahoy.epistemic.status import derive_status
from ahoy.github.app_client import RepoTarget
from ahoy.github.mock import INSTALLATION_ID, MockGitHub
from ahoy.harness.context import captain_frame
from ahoy.harness.events import EventBus
from ahoy.harness.loop import StepContext, _Run
from ahoy.harness.runner import (
    INTAKE_INSTRUCTION,
    OVERVIEW_DOCUMENT_INSTRUCTION,
    OVERVIEW_INSTRUCTION,
    OVERVIEW_WEDGE,
)
from ahoy.harness.schemas import (
    INTAKE_WEDGE,
    AnswerTurn,
    AnyAnswerTurn,
    Claim,
    ClaimEvent,
    ClaimEventKind,
    ClaimKind,
    ClaimOrigin,
    DocRef,
    GraphNode,
    Intake,
    IntakeTurn,
    Session,
    Step,
    ToolTurn,
    TurnSchema,
    Waypoint,
)
from ahoy.providers.base import Message, Provider, ProviderError
from ahoy.providers.mock import MockProvider
from ahoy.sources.models import ExtractedDocument

try:  # `python evals/run.py` and `ahoy-eval` (via ahoy.eval_cli)
    from evals.score import (
        Fact,
        TurnScore,
        explore_directions,
        facts_recalled,
        load_facts,
        score_doc_intake,
        score_doc_turn,
        score_turn,
        waypoint_text,
    )
except ImportError:  # pragma: no cover
    from score import (
        Fact,
        TurnScore,
        explore_directions,
        facts_recalled,
        load_facts,
        score_doc_intake,
        score_doc_turn,
        score_turn,
        waypoint_text,
    )

EVALS_DIR = Path(__file__).resolve().parent
FIXTURE = EVALS_DIR / "fixture"
FACTS = EVALS_DIR / "facts.yaml"
DOC_FIXTURE = EVALS_DIR / "doc_fixture"
DOC_FACTS = EVALS_DIR / "doc_facts.yaml"
DOC_EXTRACTED = DOC_FIXTURE / "extracted.json"

# Fixed script: the Overview, then four steers that between them probe all 10 facts.
STEERS: list[tuple[str, str]] = [
    (OVERVIEW_WEDGE, OVERVIEW_INSTRUCTION),
    (
        "custom",
        "How long can a live attempt run before the hard cap stops it, how many active "
        "sessions may one user hold, and after how long idle is a session treated as stale? "
        "Name the constants.",
    ),
    (
        "custom",
        "How is speaking time credited? Give the fallback minimum duration, how many words "
        "per second count, and the end gate's tolerance below the floor. Name the constants.",
    ),
    (
        "custom",
        "How does the audio path work? Give the sample rate of the WAV fallback and the "
        "MediaRecorder mime types it tries, and name the function that picks one.",
    ),
    (
        "custom",
        "How does the app detect that the examiner said goodbye, and which helper makes "
        "session finalize run once per attempt? Name the functions.",
    ),
]


@dataclass(frozen=True)
class StepResult:
    wedge: str
    ok: bool  # the step produced a waypoint (after the loop's one retry)
    score: TurnScore
    first_try_valid: bool = False  # the first answer-shaped reply was already valid JSON
    waypoint: Waypoint | None = None
    intake: Intake | None = None
    error: str | None = None  # exception kind when the step failed


RATE_LIMIT_TRIES = 8
RATE_LIMIT_MAX_WAIT_S = 120
_RETRY_IN = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)


class _Recording:
    """Wraps a provider and keeps the raw text of the latest answer-shaped reply."""

    def __init__(self, inner: Provider) -> None:
        self._inner = inner
        self.name = inner.name
        self.model = inner.model
        self.last_answer_raw: str | None = None
        self.first_answer_raw: str | None = None
        self.first_answer_valid = False
        self.events: list[dict[str, Any]] = []  # for --dump-raw: one entry per provider call

    async def _call(
        self, messages: list[Message], schema: TurnSchema, wanted: str
    ) -> ToolTurn | AnyAnswerTurn:
        """One provider call; waits out a 429 (free-tier rpm limit) a few times. The eval
        paces itself here so the harness under test is not blamed for quota errors."""
        for attempt in range(RATE_LIMIT_TRIES):
            try:
                return await self._inner.next_turn(messages, schema)
            except ProviderError as exc:
                if "429" not in str(exc) or attempt == RATE_LIMIT_TRIES - 1:
                    raise
                m = _RETRY_IN.search(str(exc))
                delay = float(m.group(1)) + 2 if m else 20.0
                if "per day" in str(exc) or delay > RATE_LIMIT_MAX_WAIT_S:
                    raise  # a daily quota will not clear within a run
                self.events.append({"schema": wanted, "rate_limited_wait_s": delay})
                print(f"rate limited; waiting {delay:.0f}s", file=sys.stderr)
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def next_turn(
        self, messages: list[Message], schema: TurnSchema
    ) -> ToolTurn | AnyAnswerTurn:
        wanted = "answer" if schema is AnswerTurn else "any"
        try:
            turn = await self._call(messages, schema, wanted)
        except ProviderError as exc:
            self.events.append(
                {
                    "schema": wanted,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                    "raw": exc.raw,
                }
            )
            if exc.raw is not None:
                self.last_answer_raw = exc.raw
                if self.first_answer_raw is None:
                    self.first_answer_raw = exc.raw
            raise
        response = getattr(self._inner, "last_response", None)
        self.events.append(
            {
                "schema": wanted,
                "turn": turn.action,
                "raw": getattr(response, "text", None) or turn.model_dump_json(),
            }
        )
        if isinstance(turn, (AnswerTurn, IntakeTurn)):
            self.last_answer_raw = turn.model_dump_json()
            if self.first_answer_raw is None:
                self.first_answer_valid = True
                self.first_answer_raw = self.last_answer_raw
        return turn


# The eval captain's intake: the first candidate known, the second unsure, one claim added.
EVAL_ADDED_CLAIM = "The captain suspects the source has a caveat the claims leave out."
_EVAL_DECLARATIONS: list[ClaimEventKind] = [
    DECLARATION_OF_MARK["known"],
    DECLARATION_OF_MARK["unsure"],
]


def captain_marks(intake_node: GraphNode) -> list[ClaimOnPath]:
    """Claims as repo.submit_intake leaves them on the intake node's path: each candidate
    plus the captain's added claim, with the declaration events the marks write (ids are
    deterministic, so every step sees the same claims)."""
    if intake_node.intake is None:
        return []
    rows: list[tuple[ClaimOrigin, ClaimKind, bool, str, ClaimEventKind | None]] = []
    for index, c in enumerate(intake_node.intake.claims):
        declared = _EVAL_DECLARATIONS[index] if index < len(_EVAL_DECLARATIONS) else None
        rows.append(("intake_candidate", c.kind, c.load_bearing, c.text, declared))
    rows.append(
        ("captain_added", "captain", False, EVAL_ADDED_CLAIM, DECLARATION_OF_MARK["unknown"])
    )
    out: list[ClaimOnPath] = []
    for index, (origin, kind, bearing, text, declared) in enumerate(rows, start=1):
        claim = Claim(
            id=uuid5(intake_node.id, f"claim-{index}"),
            session_id=intake_node.session_id,
            origin=origin,
            origin_node_id=intake_node.id,
            key_point_index=None,
            alias_no=index,
            text=text,
            kind=kind,
            load_bearing=bearing,
            created_at=intake_node.created_at,
        )
        events = (
            []
            if declared is None
            else [
                ClaimEvent(
                    id=uuid5(intake_node.id, f"event-{index}"),
                    session_id=intake_node.session_id,
                    claim_id=claim.id,
                    node_id=intake_node.id,
                    step_id=None,
                    kind=declared,
                    method="intake",
                    actor="captain",
                    created_at=intake_node.created_at,
                )
            ]
        )
        out.append(ClaimOnPath(claim, events, derive_status(events, {intake_node.id})))
    return out


class _MemoryRun(_Run):
    """`_Run` with the DB calls replaced by memory: the narrowest seam in the loop."""

    def __init__(self, ctx: StepContext, path: list[GraphNode]) -> None:
        super().__init__(sessionmaker=None, ctx=ctx, bus=EventBus())  # type: ignore[arg-type]
        self._base_path = path
        intake_node = next((node for node in path if node.kind == "intake"), None)
        self._claims_on_path = [] if intake_node is None else captain_marks(intake_node)

    async def start(self) -> None:
        self.path = list(self._base_path)
        self.frame = captain_frame(self.step.wedge, self.ctx.session.goal, self._claims_on_path)

    async def append(self, node: GraphNode) -> GraphNode:
        self.nodes.append(node)
        return node


def _mock_provider(index: int) -> MockProvider:
    """Canned answer per step: one look at the repo root, then an answer with valid refs."""
    answers = [
        ("Speak-lab overview", "src/hooks/liveSession/constants.ts", "It lives in speak-lab."),
        ("Session limits", "src/utils/sessionLifecycle.ts", "MAX_ACTIVE_SESSIONS = 3 caps it."),
        ("Speaking time credit", "src/utils/flowState.ts", "WORDS_PER_SECOND is 2.0."),
        ("Audio helpers", "src/utils/audio/pcm.ts", "WAV_TARGET_RATE is 16_000."),
        ("Examiner goodbye", "src/utils/closingDetector.ts", "looksLikeFarewell decides."),
    ]
    title, path, point = answers[index]
    return MockProvider(
        [
            ToolTurn(action="tool", tool="list_dir", args={"path": "."}, why="See the layout."),
            AnswerTurn.model_validate(
                {
                    "action": "answer",
                    "answer": {
                        "title": title,
                        "summary": "This answer comes from the mock provider. It is canned. "
                        "No model was called.",
                        "key_points": [
                            {"text": point, "ref_ids": [0]},
                            {"text": "It cites one real file.", "ref_ids": [0]},
                        ],
                        "refs": [
                            {
                                "kind": "code",
                                "path": path,
                                "start_line": 1,
                                "end_line": 3,
                                "note": "Top of file.",
                            }
                        ],
                        "next_moves": [
                            {
                                "label": "Goal alignment",
                                "instruction": "How does this serve the goal?",
                                "target": "goal",
                            },
                            {
                                "label": "Check assumption",
                                "instruction": "Which assumption could change this?",
                                "target": "assumption",
                            },
                        ],
                        "confidence": "low",
                    },
                }
            ),
        ]
    )


def make_provider(model: str) -> tuple[Provider, str]:
    """(provider, model id) for `mock` or `gemini/<id>`. Raises ValueError otherwise."""
    if model == "mock":
        return MockProvider([]), "mock"
    if model.startswith("gemini/") and len(model) > len("gemini/"):
        from ahoy.config import Settings
        from ahoy.providers.gemini import GeminiProvider

        provider = GeminiProvider(Settings())  # GEMINI_API_KEY from settings; never logged
        provider.model = model.removeprefix("gemini/")
        return provider, provider.model
    raise ValueError("--model must be 'mock' or 'gemini/<model id>'")


def _now() -> datetime:
    return datetime.now(UTC)


async def _run_intake(
    run: _MemoryRun, recording: _Recording, dump_dir: Path | None
) -> Intake | StepResult:
    """Run the Intake step; a failure comes back as a failed row (ok=False) instead of
    aborting the whole eval."""
    try:
        intake = await run.loop()
        if not isinstance(intake, Intake):
            raise RuntimeError("Intake step returned a waypoint")
    except Exception as exc:
        kind = type(exc).__name__
        print(f"intake failed: {kind}", file=sys.stderr)
        _dump(dump_dir, 0, recording, f"{kind}: {exc}")
        return StepResult(INTAKE_WEDGE, False, _INVALID, False, error=kind)
    return intake


async def run_script(
    model: str, snapshot_root: Path, dump_dir: Path | None = None
) -> tuple[list[StepResult], list[str]]:
    """Run Intake, then the five repo waypoints; return the latter and their text."""
    provider, model_id = make_provider(model)
    owner = uuid4()
    github = MockGitHub(ahoy_env="test")
    repo = await github.lookup(RepoTarget(id=7002, installation_id=INSTALLATION_ID))
    session = Session(
        id=uuid4(),
        owner_id=owner,
        source_kind="github_repo",
        installation_id=INSTALLATION_ID,
        repo_id=repo.id,
        repo_full_name=repo.full_name,
        ref=repo.default_branch,
        commit_sha="vendored-eval-fixture",
        private=repo.private,
        status="ready",
        created_at=_now(),
    )
    path: list[GraphNode] = [
        GraphNode(
            id=uuid4(),
            session_id=session.id,
            step_id=None,
            parent_id=None,
            kind="root",
            model=model_id,
            created_at=_now(),
        )
    ]
    results: list[StepResult] = []
    texts: list[str] = []

    intake_provider = (
        MockProvider(
            [
                IntakeTurn.model_validate(
                    {
                        "action": "answer",
                        "intake": {
                            "title": "Speak-lab",
                            "summary": "A browser tool for oral practice.",
                            "claims": [
                                {
                                    "text": "A browser tool supports oral practice.",
                                    "kind": "core",
                                    "load_bearing": True,
                                    "refs": [],
                                },
                                {
                                    "text": "Practice attempts have a fixed duration.",
                                    "kind": "core",
                                    "load_bearing": False,
                                    "refs": [],
                                },
                                {
                                    "text": "Speech time uses a word-rate estimate.",
                                    "kind": "core",
                                    "load_bearing": False,
                                    "refs": [],
                                },
                                {
                                    "text": "Audio capture can fall back to WAV.",
                                    "kind": "core",
                                    "load_bearing": False,
                                    "refs": [],
                                },
                                {
                                    "text": "A helper detects examiner farewells.",
                                    "kind": "core",
                                    "load_bearing": False,
                                    "refs": [],
                                },
                            ],
                        },
                    }
                )
            ]
        )
        if model == "mock"
        else provider
    )
    intake_step = Step(
        id=uuid4(),
        session_id=session.id,
        parent_node_id=None,
        steered_by=owner,
        wedge=INTAKE_WEDGE,
        instruction=INTAKE_INSTRUCTION,
        mode="read_only",
        provider=provider.name,
        model=model_id,
        status="queued",
        created_at=_now(),
    )
    intake_recording = _Recording(intake_provider)
    intake_run = _MemoryRun(
        StepContext(
            step=intake_step,
            session=session,
            mode="read_only",
            allowlist=(),
            model=model_id,
            provider=intake_recording,
            snapshot_root=snapshot_root,
        ),
        path,
    )
    intake = await _run_intake(intake_run, intake_recording, dump_dir)
    if isinstance(intake, StepResult):  # the Intake failed: one failed row, no script
        return [intake], []
    _dump(dump_dir, 0, intake_recording, None)
    results.append(
        StepResult(
            INTAKE_WEDGE,
            True,
            TurnScore(True, 0, 0, 0, None),
            intake_recording.first_answer_valid,
            intake=intake,
        )
    )
    intake_node = intake_run.final_node(answer=intake)
    path.extend(intake_run.nodes)
    path.append(intake_node)
    session = session.model_copy(
        update={"goal": "Understand how the practice harness works.", "intake_submitted_at": _now()}
    )
    print("intake claims for hand judging:")
    for claim in intake.claims:
        print(f"- {claim.text}")

    waypoint_results, waypoint_texts = await run_waypoint_script(
        model_id=model_id,
        provider=provider,
        session=session,
        owner=owner,
        path=path,
        snapshot_root=snapshot_root,
        dump_dir=dump_dir,
        script=[(wedge, instruction, i) for i, (wedge, instruction) in enumerate(STEERS)],
        provider_for_step=lambda i, _w, _details: (
            _mock_provider(i) if model == "mock" else provider
        ),
        scorer=lambda raw: score_turn(raw, snapshot_root),
    )
    results.extend(waypoint_results)
    texts.extend(waypoint_texts)
    return results, texts


async def run_waypoint_script(
    *,
    model_id: str,
    provider: Provider,
    session: Session,
    owner: UUID,
    path: list[GraphNode],
    snapshot_root: Path,
    dump_dir: Path | None,
    script: list[tuple[str, str, Any]],
    provider_for_step: Callable[[int, str, Any], Provider],
    scorer: Callable[[str], TurnScore],
) -> tuple[list[StepResult], list[str]]:
    """Run fixed waypoint steps for either source kind against the same harness loop."""
    results: list[StepResult] = []
    texts: list[str] = []
    for index, (wedge, instruction, details) in enumerate(script):
        step = Step(
            id=uuid4(),
            session_id=session.id,
            parent_node_id=path[-1].id,
            steered_by=owner,
            wedge=wedge,
            instruction=instruction,
            mode="read_only",
            provider=provider.name,
            model=model_id,
            status="queued",
            created_at=_now(),
        )
        recording = _Recording(provider_for_step(index, wedge, details))
        run = _MemoryRun(
            StepContext(
                step=step,
                session=session,
                mode="read_only",
                allowlist=(),
                model=model_id,
                provider=recording,
                snapshot_root=snapshot_root,
                doc_store_dir=snapshot_root if session.source_kind != "github_repo" else None,
            ),
            path,
        )
        try:
            waypoint = await run.loop()
        except Exception as exc:
            print(f"step {index + 1} ({wedge}) failed: {type(exc).__name__}", file=sys.stderr)
            _dump(dump_dir, index + 1, recording, f"{type(exc).__name__}: {exc}")
            results.append(StepResult(wedge, False, _INVALID, False))
            break
        if not isinstance(waypoint, Waypoint):
            raise RuntimeError("waypoint step returned Intake")
        _dump(dump_dir, index + 1, recording, None)
        raw = (
            recording.last_answer_raw
            or AnswerTurn(action="answer", answer=waypoint).model_dump_json()
        )
        score = scorer(raw)
        first = recording.first_answer_raw
        results.append(
            StepResult(
                wedge,
                True,
                score,
                scorer(first).valid_json if first is not None else False,
                waypoint=waypoint,
            )
        )
        texts.append(waypoint_text(waypoint))
        path.extend(run.nodes)
        path.append(run.final_node(answer=waypoint))
    return results, texts


DOC_STEERS = [
    (OVERVIEW_WEDGE, OVERVIEW_DOCUMENT_INSTRUCTION, ("s1",)),
    (
        "custom",
        "What light schedule, lamp distance, and heat stop threshold does the guide recommend?",
        ("s4", "s5"),
    ),
    (
        "custom",
        "How much water is added daily, and how large are dry-soil adjustments?",
        ("s6", "s7"),
    ),
    (
        "custom",
        "When are photographs taken, and what median coverage did the trial reach by week twelve?",
        ("s8", "s10"),
    ),
]


def _doc_refs(doc: ExtractedDocument, section_ids: tuple[str, ...]) -> list[DocRef]:
    refs = []
    for section_id in section_ids:
        section = next(section for section in doc.sections if section.id == section_id)
        paragraph = section.paragraphs[0]
        refs.append(
            DocRef(
                section_id=section_id,
                start_par=paragraph.n,
                end_par=paragraph.n,
                quote=paragraph.text[:240],
                note=f"Section {section_id} supports this point.",
            )
        )
    return refs


def _doc_mock_turn(
    doc: ExtractedDocument, facts: list[Fact], wedge: str, section_ids: tuple[str, ...]
) -> MockProvider:
    refs = _doc_refs(doc, section_ids)
    ref_ids = {ref.section_id: i for i, ref in enumerate(refs)}
    selected = [fact for fact in facts if fact.expected_file in section_ids]
    key_points = [
        {
            "text": ", ".join(fact.keywords),
            "ref_ids": [ref_ids[fact.expected_file]],
        }
        for fact in selected
    ]
    if len(key_points) < 2:
        key_points = [
            {"text": "The guide describes lumen gardens.", "ref_ids": [0]},
            {"text": "The trial is described in the source.", "ref_ids": [0]},
        ]
    response = AnswerTurn.model_validate(
        {
            "action": "answer",
            "answer": {
                "title": "Lumen garden notes" if wedge != OVERVIEW_WEDGE else "Lumen gardens",
                "summary": "The guide reports "
                + "; ".join(", ".join(f.keywords) for f in selected)
                + ".",
                "key_points": key_points[:5],
                "refs": [ref.model_dump(exclude={"valid"}) for ref in refs],
                "next_moves": [
                    {
                        "label": "Water balance",
                        "instruction": "How does water availability shape growth?",
                        "target": "goal",
                    },
                    {
                        "label": "Compare light bands",
                        "instruction": "How do light colors compare?",
                        "target": "tangent",
                    },
                ],
                "confidence": "medium",
            },
        }
    )
    return MockProvider(
        [
            ToolTurn(action="tool", tool="outline", args={}, why="Find the relevant sections."),
            *[
                ToolTurn(
                    action="tool",
                    tool="read_section",
                    args={"section_id": section_id},
                    why="Read the cited section.",
                )
                for section_id in section_ids
            ],
            response,
        ]
    )


async def run_document_script(
    model: str, doc_store_dir: Path, dump_dir: Path | None = None
) -> tuple[list[StepResult], list[str], Intake | None]:
    """Run document Intake, submit it, then Overview and three fixed steers."""
    doc = ExtractedDocument.model_validate_json(DOC_EXTRACTED.read_text(encoding="utf-8"))
    facts = load_facts(DOC_FACTS)
    provider, model_id = make_provider(model)
    owner = uuid4()
    session = Session(
        id=uuid4(),
        owner_id=owner,
        source_kind="web_url",
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        status="ready",
        created_at=_now(),
    )
    doc_path = doc_store_dir / str(session.id)
    doc_path.mkdir(parents=True)
    (doc_path / "extracted.json").write_text(doc.model_dump_json(), encoding="utf-8")
    path = [
        GraphNode(
            id=uuid4(),
            session_id=session.id,
            step_id=None,
            parent_id=None,
            kind="root",
            model=model_id,
            created_at=_now(),
        )
    ]

    intake_refs = {
        ref.section_id: ref
        for ref in _doc_refs(doc, tuple(dict.fromkeys(f.expected_file for f in facts)))
    }
    claim_texts = [f"The guide states {', '.join(f.keywords)}." for f in facts]
    claims = [
        {
            "text": text,
            "kind": "core",
            "load_bearing": index < 3,
            "refs": [intake_refs[facts[index].expected_file]],
        }
        for index, text in enumerate(claim_texts)
    ]
    intake_provider: Provider = (
        MockProvider(
            [
                ToolTurn(action="tool", tool="outline", args={}, why="Map the paper."),
                IntakeTurn.model_validate(
                    {
                        "action": "answer",
                        "intake": {
                            "title": doc.title,
                            "summary": "Claims the paper relies on, for the captain to mark.",
                            "claims": claims,
                        },
                    }
                ),
            ]
        )
        if model == "mock"
        else provider
    )
    intake_step = Step(
        id=uuid4(),
        session_id=session.id,
        parent_node_id=None,
        steered_by=owner,
        wedge=INTAKE_WEDGE,
        instruction=INTAKE_INSTRUCTION,
        mode="read_only",
        provider=intake_provider.name,
        model=model_id,
        status="queued",
        created_at=_now(),
    )
    intake_recording = _Recording(intake_provider)
    intake_run = _MemoryRun(
        StepContext(
            step=intake_step,
            session=session,
            mode="read_only",
            allowlist=(),
            model=model_id,
            provider=intake_recording,
            snapshot_root=doc_store_dir,
            doc_store_dir=doc_store_dir,
        ),
        path,
    )
    intake = await _run_intake(intake_run, intake_recording, dump_dir)
    if isinstance(intake, StepResult):  # the Intake failed: one failed row, no script
        return [intake], [], None
    intake_raw = (
        intake_recording.last_answer_raw
        or IntakeTurn(action="answer", intake=intake).model_dump_json()
    )
    _dump(dump_dir, 0, intake_recording, None)
    intake_node = intake_run.final_node(answer=intake)
    path.extend(intake_run.nodes)
    path.append(intake_node)
    session = session.model_copy(
        update={"goal": "Understand the lumen garden study.", "intake_submitted_at": _now()}
    )
    intake_refs_valid = score_doc_intake(intake_raw, doc)

    results: list[StepResult] = [
        StepResult(
            INTAKE_WEDGE,
            True,
            TurnScore(True, *intake_refs_valid, 0, None),
            intake_recording.first_answer_valid,
            intake=intake,
        )
    ]
    waypoint_results, texts = await run_waypoint_script(
        model_id=model_id,
        provider=provider,
        session=session,
        owner=owner,
        path=path,
        snapshot_root=doc_store_dir,
        dump_dir=dump_dir,
        script=DOC_STEERS,
        provider_for_step=lambda _i, wedge, sections: (
            _doc_mock_turn(doc, facts, wedge, sections) if model == "mock" else provider
        ),
        scorer=lambda raw: score_doc_turn(raw, doc),
    )
    results.extend(waypoint_results)
    return results, texts, intake


def _dump(dump_dir: Path | None, index: int, rec: _Recording, failure: str | None) -> None:
    """Raw provider replies of one step (never the key or request headers)."""
    if dump_dir is None:
        return
    dump_dir.mkdir(parents=True, exist_ok=True)
    body = {"step": index + 1, "failure": failure, "calls": rec.events}
    (dump_dir / f"step{index + 1}.json").write_text(json.dumps(body, indent=2) + "\n")


# A step that never produced an accepted answer scores nothing: no refs, no text.
_INVALID = TurnScore(False, 0, 0, 0, None)


def summarize(
    results: list[StepResult],
    recalled: list[bool],
    facts: list[Fact],
    model: str,
    ref_key: str = "code_refs",
    ref_pct_key: str = "valid_code_ref_pct",
) -> dict[str, Any]:
    n = len(results)
    ok = [r for r in results if r.ok]  # failed steps count toward neither refs nor text means
    refs_total = sum(r.score.refs_total for r in ok)
    refs_valid = sum(r.score.refs_valid for r in ok)
    flesch = [r.score.flesch for r in ok if r.score.flesch is not None]
    words = [r.score.summary_words for r in results if r.ok and r.wedge != INTAKE_WEDGE]
    return {
        "model": model,
        "steps": n,
        "valid_json_pct": 100.0 * sum(r.score.valid_json for r in results) / n if n else 0.0,
        "valid_json_first_try_pct": 100.0 * sum(r.first_try_valid for r in results) / n
        if n
        else 0.0,
        ref_pct_key: 100.0 * refs_valid / refs_total if refs_total else 0.0,
        ref_key: {"valid": refs_valid, "total": refs_total},
        "facts_recalled": sum(recalled),
        "facts_total": len(facts),
        "facts": {f.id: ok for f, ok in zip(facts, recalled, strict=True)},
        "mean_flesch": statistics.fmean(flesch) if flesch else None,
        "mean_summary_words": statistics.fmean(words) if words else None,
        "per_step": [
            {
                "wedge": r.wedge,
                "ok": r.ok,
                "first_try_valid": r.first_try_valid,
                **({"error": r.error} if r.error else {}),
                **asdict(r.score),
            }
            for r in results
        ],
        "explore_directions": explore_directions(
            [r.waypoint for r in results if r.waypoint is not None]
        ),
    }


TARGETS = "targets (SPEC criterion 12): valid JSON >= 95%, valid code refs >= 90%, facts >= 8/10"


def format_table(
    rep: dict[str, Any],
    ref_label: str = "valid code refs",
    targets: str = TARGETS,
    ref_key: str = "code_refs",
    ref_pct_key: str = "valid_code_ref_pct",
) -> str:
    flesch = rep["mean_flesch"]
    words = rep["mean_summary_words"]
    rows = [
        ("model", rep["model"]),
        ("valid JSON (after retry)", f"{rep['valid_json_pct']:.0f}%  ({rep['steps']} steps)"),
        ("valid JSON (first try)", f"{rep['valid_json_first_try_pct']:.0f}%  (diagnostic)"),
        (
            ref_label,
            f"{rep[ref_pct_key]:.0f}%  ({rep[ref_key]['valid']}/{rep[ref_key]['total']})",
        ),
        (
            "facts recalled",
            f"{rep['facts_recalled']}/{rep['facts_total']}"
            + ("  (mock: plumbing only)" if rep["model"] == "mock" else ""),
        ),
        ("mean Flesch", "n/a" if flesch is None else f"{flesch:.1f}"),
        ("mean summary words", "n/a" if words is None else f"{words:.1f}"),
        (
            "Explore directions",
            f"{rep['explore_directions']['share_pct']:.0f}% compliant "
            f"({rep['explore_directions']['compliant_count']}/"
            f"{rep['explore_directions']['waypoint_count']} waypoints)",
        ),
    ]
    width = max(len(k) for k, _ in rows)
    lines = [f"{k.ljust(width)}  {v}" for k, v in rows]
    missed = [k for k, ok in rep["facts"].items() if not ok]
    if missed:
        lines.append(f"{'missed facts'.ljust(width)}  {', '.join(missed)}")
    lines.append(targets)
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ahoy-eval", description=__doc__)
    parser.add_argument("--model", required=True, help="mock or gemini/<model id>")
    parser.add_argument("--out", type=Path, help="write the report as JSON to this file")
    parser.add_argument("--dump-raw", type=Path, help="write every raw provider reply here")
    args = parser.parse_args(argv)
    try:
        make_provider(args.model)
    except (ValueError, ProviderError) as exc:
        print(f"ahoy-eval: {exc}", file=sys.stderr)
        return 2
    repo_facts = load_facts(FACTS)
    doc_facts = load_facts(DOC_FACTS)
    with tempfile.TemporaryDirectory(prefix="ahoy-eval-") as tmp:
        tmp_path = Path(tmp)
        snapshot = tmp_path / "snapshot"
        shutil.copytree(FIXTURE, snapshot)  # the denylisted bait is never in fixture/
        repo_results, repo_texts = asyncio.run(
            run_script(args.model, snapshot, args.dump_raw / "repo" if args.dump_raw else None)
        )
        doc_results, doc_texts, intake = asyncio.run(
            run_document_script(
                args.model,
                tmp_path / "doc-store",
                args.dump_raw / "document" if args.dump_raw else None,
            )
        )

    repo_report = summarize(
        repo_results, facts_recalled(repo_texts, repo_facts), repo_facts, args.model
    )
    doc_report = summarize(
        doc_results,
        facts_recalled(doc_texts, doc_facts),
        doc_facts,
        args.model,
        ref_key="doc_refs",
        ref_pct_key="valid_doc_ref_pct",
    )
    doc_report["intake_claims"] = [] if intake is None else [claim.text for claim in intake.claims]

    print("REPO RUN")
    print(format_table(repo_report))
    print("DOCUMENT RUN")
    print(
        format_table(
            doc_report,
            ref_label="valid document refs",
            targets=(
                "document fixture targets: >= 8/10 facts recalled; intake claims judged by hand"
            ),
            ref_key="doc_refs",
            ref_pct_key="valid_doc_ref_pct",
        )
    )
    print("document intake claims for hand judging:")
    for claim in [] if intake is None else intake.claims:
        print(f"- {claim.text}")
    if args.out:
        args.out.write_text(
            json.dumps({"repo": repo_report, "document": doc_report}, indent=2) + "\n"
        )
    return (
        0
        if len(repo_results) == len(STEERS) + 1
        and len(doc_results) == len(DOC_STEERS) + 1
        and all(result.ok for result in repo_results)
        and all(result.ok for result in doc_results)
        else 1
    )


if __name__ == "__main__":
    sys.exit(main())
