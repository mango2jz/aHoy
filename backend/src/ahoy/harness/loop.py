"""The step loop (SPEC -> Agent step, steps 1-4): read tools and the gated shell, no pauses.

`run_step` drives one admitted step from `running` to exactly one final node (a waypoint,
an intake node for an Intake step, or an error node), written with `store.close_step` so
the node and the step's closed status land in one transaction. Every node is committed
before its event is published.

Seq scheme and events: see `harness/events.py`. The loop counts its own persisted nodes;
the final node's seq is re-counted from the DB, because a cancellation can interrupt an
insert whose commit already happened.

Errors. Tool refusals (`PathError`, `ToolError`, bad arguments) are tool output for the
model, not step errors. Anything else (provider, store, GitHub, a bug) ends the step in an
error node with a short fixed text; exception text never reaches the node, since it can
carry secrets. Cancellation ends the step in an error node and is then re-raised.

Shell. Each `shell` call goes through the gate with the mode and allowlist captured at
admission. A block is a `blocked` node and the step goes on; a run goes to the step's
sandbox (`tools/shell.py`), started at the first run decision and ended in `run_step`'s
`finally` whatever way the step ends. Runner failures are tool output (D3).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter, OrderedDict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ahoy.epistemic.checks import CheckTargetError, resolve_targets
from ahoy.epistemic.claims import CheckEvent, KeyPointClaim, KeyPointRef, alias
from ahoy.github.http import GitHubError
from ahoy.harness.context import (
    CaptainFrame,
    ContextLimits,
    build_messages,
    captain_frame,
    document_map,
    load_system_prompt,
    repo_map,
)
from ahoy.harness.events import EventBus, node_event, node_seq, tool_started_seq
from ahoy.harness.gate import Policy
from ahoy.harness.gate import check as gate_check
from ahoy.harness.schemas import (
    INTAKE_WEDGE,
    AnyAnswerTurn,
    AnyWaypoint,
    Blocked,
    CodeRef,
    CommandMode,
    GradingWaypoint,
    GraphNode,
    Intake,
    IntakeTurn,
    KeyPoint,
    QuizWaypoint,
    Session,
    SourceKind,
    SourceRef,
    Steer,
    Step,
    StepStatus,
    ToolCall,
    ToolStartedEvent,
    ToolTurn,
    TurnSchema,
    Waypoint,
    answer_turn_for,
    any_turn_for,
    scrub_harness_set,
)
from ahoy.providers.base import Message, Provider, ProviderError
from ahoy.sandbox.paths import PathError, Snapshot
from ahoy.sandbox.runner_client import snapshot_id_for
from ahoy.sources import doc_tools
from ahoy.sources.doc_tools import check_doc_ref
from ahoy.sources.models import ExtractedDocument
from ahoy.store import repo as store
from ahoy.store.repo import NotFoundError, StepClosedError, StepStateError
from ahoy.tools import ToolError
from ahoy.tools.fs import list_dir, read_file
from ahoy.tools.search import search
from ahoy.tools.shell import (
    ShellClient,
    StepSandbox,
    clean_args,
    clean_text,
    model_output,
    run_shell,
)

log = logging.getLogger("ahoy.loop")

MAX_TOOL_TURNS = 15

# User-safe error texts (never exception text).
ERR_INVALID_TWICE: Final = "The model gave an invalid answer twice."
ERR_CANCELLED: Final = "The step was cancelled."
ERR_PROVIDER: Final = "The model provider failed. Try steering again."
ERR_GITHUB: Final = "GitHub could not be reached. Try steering again."
ERR_INTERNAL: Final = "The step failed because of an internal error."

FORCE_ANSWER_NOTE: Final = (
    "You have used all your tool calls for this step. Answer now with what you have; "
    "tools are no longer available."
)
RETRY_NOTE: Final = (
    "Your answer was not accepted:\n{problems}\n"
    "Answer again with a corrected, complete answer. Tools are no longer available."
)
RAW_ECHO_CHARS = 4000  # how much of a malformed reply is echoed back on retry
REPAIR_NOTE: Final = (
    "Your last reply was not a valid turn:\n{error}\n"
    'Every reply must set "action" to exactly "tool" (one tool call with "tool", "args" '
    'and "why") or "answer" (with "{answer_key}"); no other value is allowed. '
    "Tools are still available. Reply again with one corrected turn."
)
REPAIR_ERROR_CHARS = 1000  # how much of the parse error the repair note carries

# Waypoint limits (SPEC -> Agent step, Waypoint comments).
TITLE_MAX_WORDS = 8
SUMMARY_MAX_WORDS = 150
KEY_POINTS_MAX = 5
NEXT_MOVES_MAX = 5  # SPEC v6.1: up to 5 Explore... directions

REPO_MAP_FORMAT_VERSION = 1
REPO_MAP_CACHE_SIZE = 32


@dataclass(frozen=True)
class StepContext:
    """Everything a step needs, captured at admission (T7). Never re-read mid-step."""

    step: Step
    session: Session
    mode: CommandMode  # owner's command mode at admission
    allowlist: tuple[str, ...]  # owner's Safe-mode allowlist at admission
    model: str
    provider: Provider
    snapshot_root: Path  # leased by the caller for the whole step
    limits: ContextLimits = field(default_factory=ContextLimits)
    max_tool_turns: int = MAX_TOOL_TURNS
    # The sandbox runner; None (no AHOY_RUNNER_SOCKET) fails every shell call closed.
    shell: ShellClient | None = None
    # The command the owner approved with "Allow blocked…"; the loop runs it at most once.
    pre_authorized: frozenset[str] = frozenset()
    # `${DOC_STORE_DIR}`: where a document session's `extracted.json` lives (document sessions).
    doc_store_dir: Path | None = None


# --- answer validation and code-ref checks ----------------------------------------------


def _words(text: str) -> int:
    return len(text.split())


def _ref_problems(refs: list[SourceRef], where: str) -> list[str]:
    problems: list[str] = []
    for i, ref in enumerate(refs, start=1):
        if isinstance(ref, CodeRef):
            if not ref.path.strip() or not ref.note.strip():
                problems.append(f"{where}code ref {i} needs a path and a note")
        elif not ref.section_id.strip() or not ref.quote.strip() or not ref.note.strip():
            problems.append(f"{where}doc ref {i} needs a section_id, a quote and a note")
    return problems


def validate_waypoint(
    wp: Waypoint, *, answered_question_ids: Collection[str] | None = None
) -> list[str]:
    """Reasons to reject an answer that passed Pydantic: empty fields (SPEC: "check that it
    is not empty"). Limits are not rejections: see `normalize_waypoint`."""
    problems: list[str] = []
    if not wp.title.strip():
        problems.append("title is empty")
    if not wp.summary.strip():
        problems.append("summary is empty")
    if not wp.key_points:
        problems.append("key_points is empty; give 2 to 5 key points")
    if any(not p.text.strip() for p in wp.key_points):
        problems.append("a key point is empty")
    for i, move in enumerate(wp.next_moves, start=1):
        if not move.label.strip() or not move.instruction.strip():
            problems.append(f"next move {i} needs a label and an instruction")
    problems += _ref_problems(wp.refs, "")
    if isinstance(wp, QuizWaypoint):
        if not wp.quiz:
            problems.append("quiz is empty; give 2 to 3 questions")
        if any(not q.id.strip() or not q.question.strip() for q in wp.quiz):
            problems.append("a quiz question needs an id and a question")
        if len({question.id for question in wp.quiz}) != len(wp.quiz):
            problems.append("quiz question ids must be unique")
    if isinstance(wp, GradingWaypoint):
        # quiz_answer: verdicts for unanswered or blank question ids are dropped first.
        verdicts = (
            wp.verdicts
            if answered_question_ids is None
            else [v for v in wp.verdicts if v.question_id in answered_question_ids]
        )
        if answered_question_ids is None:
            if not verdicts:
                problems.append("verdicts is empty; give at least one verdict")
        else:
            graded = Counter(v.question_id for v in verdicts)
            if set(answered_question_ids) - set(graded):
                problems.append(
                    "quiz-answer grading must include a verdict for every answered question"
                )
            if any(count > 1 for count in graded.values()):
                problems.append("give exactly one verdict per answered question")
        if any(not v.explanation.strip() for v in verdicts):
            problems.append("a verdict needs an explanation")
    return problems


def validate_intake(intake: Intake) -> list[str]:
    """`validate_waypoint` for an Intake step's answer."""
    problems: list[str] = []
    if not intake.title.strip():
        problems.append("title is empty")
    if not intake.summary.strip():
        problems.append("summary is empty")
    if not intake.claims:
        problems.append("claims is empty; give 5 to 12 candidate claims")
    for i, claim in enumerate(intake.claims, start=1):
        if not claim.text.strip():
            problems.append(f"claim {i} is empty")
        problems += _ref_problems(claim.refs, f"claim {i}: ")
    return problems


Answer = AnyWaypoint | Intake  # the payload of a step's final node


def answer_payload(turn: AnyAnswerTurn) -> Answer:
    return turn.intake if isinstance(turn, IntakeTurn) else turn.answer


def validate_answer(
    answer: Answer, *, answered_question_ids: Collection[str] | None = None
) -> list[str]:
    return (
        validate_intake(answer)
        if isinstance(answer, Intake)
        else validate_waypoint(answer, answered_question_ids=answered_question_ids)
    )


def normalize_waypoint[W: Waypoint](wp: W) -> W:
    """Clamp list limits (key points to 5, next moves to 5); over-long title or summary are
    kept and only logged (counts only, never the text)."""
    if _words(wp.title) > TITLE_MAX_WORDS or _words(wp.summary) > SUMMARY_MAX_WORDS:
        log.warning(
            "waypoint over the word limits: title %d words, summary %d words",
            _words(wp.title),
            _words(wp.summary),
        )
    return wp.model_copy(
        update={
            "key_points": wp.key_points[:KEY_POINTS_MAX],
            "next_moves": wp.next_moves[:NEXT_MOVES_MAX],
        }
    )


def _ref_valid(snapshot: Snapshot, ref: CodeRef) -> bool:
    """The path is a readable text file in the snapshot and the lines are inside it."""
    if not 1 <= ref.start_line <= ref.end_line:
        return False
    try:
        # read_file resolves through the denylist / escape checks and refuses non-files
        # and binary files; total_lines counts the whole file.
        total = read_file(snapshot, ref.path, 1).total_lines
    except (PathError, ToolError, OSError):
        return False
    return ref.end_line <= total


def _checked(
    snapshot: Snapshot | None,
    doc: ExtractedDocument | None,
    refs: list[SourceRef],
    source_kind: SourceKind,
) -> list[SourceRef]:
    """Each ref with `valid` set. A ref of the wrong kind for the source is invalid: a doc
    ref in a repo session, a code ref in a document session."""
    out: list[SourceRef] = []
    for ref in refs:
        if isinstance(ref, CodeRef):
            ok = source_kind == "github_repo" and snapshot is not None and _ref_valid(snapshot, ref)
        else:
            ok = source_kind != "github_repo" and doc is not None and check_doc_ref(doc, ref)
        out.append(ref.model_copy(update={"valid": ok}))
    return out


def _with_basis(points: list[KeyPoint], refs: list[SourceRef]) -> list[KeyPoint]:
    """Each key point's basis from its `ref_ids` (an out-of-range index is not valid)."""
    out: list[KeyPoint] = []
    for point in points:
        if not point.ref_ids:
            basis = "inference"
        elif any(0 <= i < len(refs) and refs[i].valid for i in point.ref_ids):
            basis = "source_verified"
        else:
            basis = "source_unverified"
        out.append(point.model_copy(update={"basis": basis}))
    return out


def verify_refs(
    snapshot_root: Path,
    answer: Answer,
    source_kind: SourceKind = "github_repo",
    doc: ExtractedDocument | None = None,
) -> Answer:
    """A copy of `answer` with every ref's `valid` and every key point's `basis` set."""
    snapshot = Snapshot(snapshot_root) if source_kind == "github_repo" else None
    if isinstance(answer, Intake):
        claims = [
            c.model_copy(update={"refs": _checked(snapshot, doc, c.refs, source_kind)})
            for c in answer.claims
        ]
        return answer.model_copy(update={"claims": claims})
    refs = _checked(snapshot, doc, answer.refs, source_kind)
    return answer.model_copy(
        update={"refs": refs, "key_points": _with_basis(answer.key_points, refs)}
    )


# --- tools -----------------------------------------------------------------------------


class _ListDirArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: StrictStr = "."
    depth: StrictInt = 1


class _ReadFileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: StrictStr
    start_line: StrictInt = 1


class _SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: StrictStr
    glob: StrictStr | None = None


def _bad_args(tool: str, exc: ValidationError) -> str:
    problems = "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'args'}: {e['msg']}" for e in exc.errors()
    )
    return f"error: invalid arguments for {tool}: {problems}"


def _format_read(result: Any) -> str:
    head = f"{result.path}: lines {result.start_line}-{result.end_line} of {result.total_lines}"
    if result.truncated:
        head += f" (more follows; continue with start_line={result.end_line + 1})"
    if result.clipped_lines:
        head += f" ({result.clipped_lines} long lines clipped)"
    if result.note:
        head += f" [{result.note}]"
    numbered = [
        f"{n}: {line}"
        for n, line in enumerate(result.content.splitlines(), start=result.start_line)
    ]
    return "\n".join([head, *numbered])


class _ShellArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: StrictStr


def run_tool(snapshot_root: Path, tool: str, args: dict[str, Any]) -> str:
    """Run a read-only tool synchronously; refusals come back as `error: ...` text.

    Raises only for unexpected failures (which end the step).
    """
    snapshot = Snapshot(snapshot_root)
    try:
        if tool == "list_dir":
            a = _ListDirArgs.model_validate(args)
            return list_dir(snapshot, a.path, a.depth).model_dump_json(exclude_none=True)
        if tool == "read_file":
            r = _ReadFileArgs.model_validate(args)
            return _format_read(read_file(snapshot, r.path, r.start_line))
        if tool == "search":
            s = _SearchArgs.model_validate(args)
            return search(snapshot, s.query, s.glob).model_dump_json(exclude_none=True)
    except ValidationError as exc:
        return _bad_args(tool, exc)
    except (PathError, ToolError) as exc:
        return f"error: {exc}"
    raise ValueError(f"not a read-only tool: {tool}")


class _OutlineArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ReadSectionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    section_id: StrictStr
    start_par: StrictInt = 1


class _DocSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: StrictStr


REPO_TOOLS: Final = ("list_dir", "read_file", "search", "shell")
REPO_READ_TOOLS: Final = ("list_dir", "read_file", "search")
DOC_TOOLS: Final = ("outline", "read_section", "search")


def tools_for(source_kind: SourceKind, wedge: str = "") -> tuple[str, ...]:
    """The tools of a step: an Intake step has read tools only, in every source kind."""
    if source_kind != "github_repo":
        return DOC_TOOLS
    return REPO_READ_TOOLS if wedge == INTAKE_WEDGE else REPO_TOOLS


def run_doc_tool(doc: ExtractedDocument, tool: str, args: dict[str, Any]) -> str:
    """Run a document tool synchronously; refusals come back as `error: ...` text."""
    try:
        if tool == "outline":
            _OutlineArgs.model_validate(args)
            return doc_tools.outline(doc)
        if tool == "read_section":
            r = _ReadSectionArgs.model_validate(args)
            return doc_tools.read_section(doc, r.section_id, r.start_par)
        if tool == "search":
            s = _DocSearchArgs.model_validate(args)
            return doc_tools.search(doc, s.query)
    except ValidationError as exc:
        return _bad_args(tool, exc)
    except ToolError as exc:
        return f"error: {exc}"
    raise ValueError(f"not a document tool: {tool}")


# --- repo map cache ----------------------------------------------------------------------

_MapKey = tuple[int, str, ContextLimits, int]
_repo_maps: OrderedDict[_MapKey, str] = OrderedDict()


async def cached_repo_map(session: Session, snapshot_root: Path, limits: ContextLimits) -> str:
    """The repo map, cached in-process by (repo id, commit SHA, limits, format version)."""
    pin = session.repo_pin()
    key: _MapKey = (pin.repo_id, pin.commit_sha, limits, REPO_MAP_FORMAT_VERSION)
    cached = _repo_maps.get(key)
    if cached is not None:
        _repo_maps.move_to_end(key)
        return cached
    text = await asyncio.to_thread(repo_map, snapshot_root, limits)
    _repo_maps[key] = text
    _repo_maps.move_to_end(key)
    while len(_repo_maps) > REPO_MAP_CACHE_SIZE:
        _repo_maps.popitem(last=False)
    return text


def clear_repo_map_cache() -> None:
    _repo_maps.clear()


# --- the loop ----------------------------------------------------------------------------


MALFORMED_REPLY: Final = "the reply did not match the required JSON schema"
TOOL_NOT_ALLOWED: Final = "a tool call was returned where an answer was required"
WRONG_ANSWER_KIND: Final = "the answer does not have the shape this step asks for"


@dataclass(frozen=True)
class _Malformed:
    """A reply that is not a usable answer: what was wrong, and the reply to echo back."""

    problem: str
    reply: str


_Attempt = AnyAnswerTurn | _Malformed


def wants_tools(raw: str) -> bool:
    """Is a malformed reply evidently a tool-turn attempt (or unclassifiable JSON)?

    Not JSON at all, or answer-shaped (`action` "answer", or an `answer` / `intake` /
    waypoint body under any tag but "tool"), keeps the answer-retry path.
    """
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):  # not JSON, or nested too deep to parse
        return False
    if not isinstance(obj, dict):
        return True
    action = obj.get("action")
    if action == "answer":
        return False
    answer_body = "answer" in obj or "intake" in obj or {"title", "summary"} <= obj.keys()
    return action == "tool" or not answer_body


def repair_note(error: str, wedge: str) -> str:
    """The repair note for a step of `wedge`: Intake answers carry `intake`."""
    key = "intake" if answer_turn_for(wedge) is IntakeTurn else "answer"
    return REPAIR_NOTE.format(error=error, answer_key=key)


class _InvalidTwiceError(Exception):
    """The model's answer failed validation on the first try and on the retry."""


def _user_message(exc: BaseException) -> str:
    if isinstance(exc, _InvalidTwiceError):
        return ERR_INVALID_TWICE
    if isinstance(exc, ProviderError):
        return ERR_PROVIDER
    if isinstance(exc, GitHubError):
        return ERR_GITHUB
    return ERR_INTERNAL


@dataclass
class _Run:
    sessionmaker: async_sessionmaker[AsyncSession]
    ctx: StepContext
    bus: EventBus
    path: list[GraphNode] = field(default_factory=list)
    nodes: list[GraphNode] = field(default_factory=list)  # this step's tool/blocked nodes
    finish: asyncio.Task[GraphNode] | None = None
    refused: bool = False  # start_step refused: the step is not this run's to close
    sandbox: StepSandbox | None = None  # created at the step's first run decision
    # "Allow blocked…": the approved command, until its first run uses it up (once-only).
    pre_authorized: frozenset[str] = frozenset()
    doc: ExtractedDocument | None = None  # loaded at first use (document sessions)
    frame: CaptainFrame | None = None  # computed before start_step; None for the Intake step
    key_point_claims: list[KeyPointClaim] = field(default_factory=list)
    check_events: list[CheckEvent] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.pre_authorized = self.ctx.pre_authorized

    @property
    def is_document(self) -> bool:
        return self.ctx.session.source_kind != "github_repo"

    @property
    def mode(self) -> CommandMode:
        """Document steps are always read-only, whatever the owner's setting."""
        return "read_only" if self.is_document else self.ctx.mode

    async def document(self) -> ExtractedDocument:
        if self.doc is None:
            if self.ctx.doc_store_dir is None:
                raise ValueError("no document store for a document session")
            self.doc = await asyncio.to_thread(
                doc_tools.load_extracted, self.ctx.doc_store_dir, self.step.session_id
            )
        return self.doc

    @property
    def step(self) -> Step:
        return self.ctx.step

    @property
    def steer(self) -> Steer:
        s = self.ctx.step
        return Steer(
            wedge=s.wedge,
            instruction=s.instruction,
            allow_command=s.allow_command,
            answers=s.answers,
            steered_by=s.steered_by,
        )

    def _parent_id(self) -> UUID | None:
        if self.nodes:
            return self.nodes[-1].id
        return self.path[-1].id if self.path else self.step.parent_node_id

    def _node(self, **payload: Any) -> GraphNode:
        return GraphNode(
            id=uuid4(),
            session_id=self.step.session_id,
            step_id=self.step.id,
            parent_id=self._parent_id(),
            model=self.ctx.model,
            created_at=datetime.now(UTC),  # replaced by the DB clock on insert
            **payload,
        )

    def final_node(self, *, answer: Answer | None = None, error: str | None = None) -> GraphNode:
        if isinstance(answer, Intake):
            return self._node(kind="intake", intake=answer, steer=self.steer, mode=self.mode)
        if answer is not None:
            return self._node(kind="waypoint", waypoint=answer, steer=self.steer, mode=self.mode)
        return self._node(kind="error", error=error, steer=self.steer, mode=self.mode)

    # --- DB --------------------------------------------------------------------------

    async def start(self) -> None:
        async with self.sessionmaker() as db:
            anchor = self.step.parent_node_id
            if anchor is None:  # the Intake step hangs off the root
                anchor = next(
                    n.id
                    for n in await store.load_nodes(db, self.step.session_id)
                    if n.kind == "root"
                )
            # The frame comes before the start: its claim ids are saved by start_step.
            path = await store.root_path(db, anchor)
            claims = (
                await store.claims_on_path(db, self.step.session_id, anchor)
                if path and self.step.wedge != INTAKE_WEDGE
                else []
            )
            frame = captain_frame(self.step.wedge, self.ctx.session.goal, claims)
            frame_ids = [] if frame is None else frame.claim_ids
            try:
                started = await store.start_step(db, self.step.id, frame_claim_ids=frame_ids)
            except (StepStateError, NotFoundError):
                # Not queued (started or closed elsewhere) or gone: not this run's step.
                self.refused = True
                raise
            self.path = path
            self.frame = frame
            self.ctx = replace(self.ctx, step=started)
        if not self.path:
            raise NotFoundError("the steered node does not exist")

    async def append(self, node: GraphNode) -> GraphNode:
        async with self.sessionmaker() as db:
            stored = await store.append_node(db, node)
        self.nodes.append(stored)
        return stored

    async def close(self, node: GraphNode, status: StepStatus) -> GraphNode:
        """Write the final node and close the step in one transaction, then publish it.

        The node's parent and seq come from the DB inside that transaction (the step's
        latest node), so they are right even if an earlier insert committed unseen. An
        intake node is written with its candidate claim rows (the step closes `done`).
        """
        async with self.sessionmaker() as db:
            if node.kind == "intake":
                stored, _claims, k = await store.insert_intake_node_with_claims(
                    db, self.step.id, node
                )
            elif isinstance(node.waypoint, (QuizWaypoint, GradingWaypoint)):
                parent_id = self.step.parent_node_id
                if parent_id is None:
                    raise ValueError("a check step must have a waypoint parent")

                def resolve_node(
                    final: GraphNode, key_point_ids: Mapping[KeyPointRef, UUID]
                ) -> GraphNode:
                    waypoint = final.waypoint
                    if isinstance(waypoint, QuizWaypoint):
                        questions = [
                            question.model_copy(
                                update={
                                    "claim_id": key_point_ids[
                                        KeyPointRef(parent_id, question.target.key_point)
                                    ]
                                }
                            )
                            if question.target.key_point is not None
                            else question
                            for question in waypoint.quiz
                        ]
                        waypoint = waypoint.model_copy(update={"quiz": questions})
                    elif isinstance(waypoint, GradingWaypoint):
                        verdicts = [
                            verdict.model_copy(
                                update={
                                    "claim_id": key_point_ids[
                                        KeyPointRef(parent_id, verdict.target.key_point)
                                    ]
                                }
                            )
                            if verdict.target is not None and verdict.target.key_point is not None
                            else verdict
                            for verdict in waypoint.verdicts
                        ]
                        waypoint = waypoint.model_copy(update={"verdicts": verdicts})
                    return final.model_copy(update={"waypoint": waypoint})

                stored, _claims, _events, k = await store.insert_grading_node(
                    db,
                    self.step.id,
                    node,
                    self.key_point_claims,
                    self.check_events,
                    resolve_node=resolve_node,
                )
            else:
                _step, stored, k = await store.close_step_at_tip(db, self.step.id, status, node)
        self.bus.publish(self.step.id, node_event(stored, node_seq(k)))
        return stored

    # --- model turns -------------------------------------------------------------------

    async def messages(self) -> list[Message]:
        if self.is_document:
            smap = document_map(await self.document(), self.ctx.limits)
        else:
            smap = await cached_repo_map(self.ctx.session, self.ctx.snapshot_root, self.ctx.limits)
        kind = self.ctx.session.source_kind
        return build_messages(
            system_prompt=load_system_prompt(kind, self.step.wedge),
            source_map=smap,
            path=self.path,
            step_nodes=[_model_view(n) for n in self.nodes],
            steer=self.steer,
            limits=self.ctx.limits,
            source_kind=kind,
            frame=self.frame,
        )

    async def tool_turn(self, turn: ToolTurn) -> None:
        k = len(self.nodes) + 1
        self.bus.publish(
            self.step.id,
            ToolStartedEvent(
                seq=tool_started_seq(k),
                name=turn.tool,
                args=clean_args(turn.args),
                why=clean_text(turn.why),
            ),
        )
        if self.is_document:
            doc = await self.document()
            output = await asyncio.to_thread(run_doc_tool, doc, turn.tool, turn.args)
            node = self._node(
                kind="tool",
                tool=ToolCall(name=turn.tool, args=clean_args(turn.args), output=output),
            )
        elif turn.tool == "shell":
            node = await self.shell_turn(turn)
        else:
            output = await asyncio.to_thread(run_tool, self.ctx.snapshot_root, turn.tool, turn.args)
            node = self._node(
                kind="tool",
                tool=ToolCall(name=turn.tool, args=clean_args(turn.args), output=output),
            )
        stored = await self.append(node)
        self.bus.publish(self.step.id, node_event(stored, node_seq(k)))

    async def shell_turn(self, turn: ToolTurn) -> GraphNode:
        """Gate the command; a block is a `blocked` node, a run goes to the sandbox."""
        try:
            command = _ShellArgs.model_validate(turn.args).command
        except ValidationError as exc:
            output = _bad_args("shell", exc)
            return self._node(
                kind="tool", tool=ToolCall(name="shell", args=clean_args(turn.args), output=output)
            )
        decision = gate_check(
            command, self.ctx.mode, Policy(self.ctx.allowlist), self.pre_authorized
        )
        if decision.blocked:
            return self._node(
                kind="blocked",
                blocked=Blocked(
                    command=clean_text(command),
                    reason=clean_text(decision.reason),
                    why=clean_text(turn.why),
                ),
            )
        approved_by: UUID | None = None
        if command in self.pre_authorized:
            # Used up before the run starts: a second identical call is gated afresh.
            self.pre_authorized = frozenset()
            approved_by = self.step.steered_by  # the owner (only the owner steers)
        if self.sandbox is None:
            pin = self.ctx.session.repo_pin()
            self.sandbox = StepSandbox(
                self.ctx.shell,
                self.step.id,
                snapshot_id_for(pin.repo_id, pin.commit_sha),
                self.ctx.mode,
            )
        result = await run_shell(self.sandbox, decision)
        return self._node(
            kind="tool",
            tool=ToolCall(
                name="shell",
                args=clean_args(turn.args),
                output=result.output,
                exit_code=result.exit_code,
                approved_by=approved_by,
            ),
        )

    async def answer(self, first: _Attempt, base: list[Message]) -> Answer:
        """Validate an answer, retrying once with its problems; returns it with its refs
        checked (and, for waypoints, list limits clamped)."""
        expected = answer_turn_for(self.step.wedge)
        attempt = first
        for retry in (False, True):
            if not isinstance(attempt, _Malformed) and type(attempt) is not expected:
                # Providers validate against the step's schema; this guards the rest.
                attempt = _Malformed(WRONG_ANSWER_KIND, attempt.model_dump_json())
            if isinstance(attempt, _Malformed):
                problems, echo = [attempt.problem], attempt.reply
            else:
                payload = answer_payload(scrub_harness_set(attempt))
                answered_question_ids = (
                    {answer.question_id for answer in self.step.answers or []}
                    if self.step.wedge == "quiz_answer"
                    else None
                )
                problems = validate_answer(payload, answered_question_ids=answered_question_ids)
                if not problems:
                    if not isinstance(payload, Intake):
                        payload = normalize_waypoint(payload)
                    payload = await asyncio.to_thread(
                        verify_refs,
                        self.ctx.snapshot_root,
                        payload,
                        self.ctx.session.source_kind,
                        await self.document() if self.is_document else None,
                    )
                    if self.step.wedge in {"quiz", "explain_back", "quiz_answer"} and isinstance(
                        payload, (QuizWaypoint, GradingWaypoint)
                    ):
                        parent = self.path[-1]
                        alias_map = (
                            {}
                            if self.frame is None
                            else {
                                alias(item.claim.alias_no): item.claim.id
                                for item in self.frame.claims
                            }
                        )
                        try:
                            resolved = resolve_targets(
                                payload,
                                wedge=self.step.wedge,
                                parent_node=parent,
                                frame_claim_ids=self.step.frame_claim_ids,
                                alias_map=alias_map,
                                answered_question_ids=answered_question_ids or (),
                                key_point_claim_ids=(
                                    {}
                                    if self.frame is None
                                    else {
                                        KeyPointRef(
                                            item.claim.origin_node_id,
                                            item.claim.key_point_index,
                                        ): item.claim.id
                                        for item in self.frame.claims
                                        if item.claim.key_point_index is not None
                                    }
                                ),
                            )
                        except CheckTargetError as exc:
                            problems = [str(exc)]
                        else:
                            self.key_point_claims = resolved.key_point_claims
                            self.check_events = resolved.events
                            return resolved.answer
                    elif self.step.wedge not in {"quiz", "explain_back", "quiz_answer"}:
                        return payload
                    else:
                        problems = ["The model returned the wrong check answer type."]
                echo = attempt.model_dump_json()
            if retry:
                break
            notice = RETRY_NOTE.format(problems="\n".join(f"- {p}" for p in problems))
            attempt = await self._ask_answer(
                [
                    *base,
                    Message(role="assistant", text=echo[:RAW_ECHO_CHARS]),
                    Message(role="user", text=notice),
                ]
            )
        raise _InvalidTwiceError

    async def _ask_answer(self, messages: list[Message]) -> _Attempt:
        try:
            turn = await self.ctx.provider.next_turn(messages, answer_turn_for(self.step.wedge))
        except ProviderError as exc:
            if exc.raw is None:
                raise
            return _Malformed(MALFORMED_REPLY, exc.raw)
        if isinstance(turn, ToolTurn):
            return _Malformed(TOOL_NOT_ALLOWED, turn.model_dump_json())
        return turn

    async def loop(self) -> Answer:
        await self.start()
        tool_turns = 0
        repaired = False  # at most one repair turn per step
        repair: list[Message] = []  # the malformed exchange, shown only to the next turn
        while True:
            forced = tool_turns >= self.ctx.max_tool_turns
            wedge = self.step.wedge
            schema: TurnSchema = answer_turn_for(wedge) if forced else any_turn_for(wedge)
            messages = [*(await self.messages()), *repair]
            repair = []
            if forced:
                messages.append(Message(role="user", text=FORCE_ANSWER_NOTE))
            try:
                turn = await self.ctx.provider.next_turn(messages, schema)
            except ProviderError as exc:
                if exc.raw is None:  # not a malformed reply: the provider itself failed
                    raise
                # A malformed tool-turn attempt gets one re-ask with tools still on. It
                # counts as a tool turn, so it never runs past the budget.
                if (
                    not repaired
                    and tool_turns + 1 < self.ctx.max_tool_turns
                    and wants_tools(exc.raw)
                ):
                    repaired = True
                    tool_turns += 1
                    error = str(exc)[:REPAIR_ERROR_CHARS]
                    repair = [
                        Message(role="assistant", text=exc.raw[:RAW_ECHO_CHARS]),
                        Message(role="user", text=repair_note(error, self.step.wedge)),
                    ]
                    continue
                return await self.answer(_Malformed(MALFORMED_REPLY, exc.raw), messages)
            if not isinstance(turn, ToolTurn):
                return await self.answer(turn, messages)
            if forced:
                return await self.answer(
                    _Malformed(TOOL_NOT_ALLOWED, turn.model_dump_json()), messages
                )
            allowed = tools_for(self.ctx.session.source_kind, self.step.wedge)
            if turn.tool not in allowed:
                # Same path as a malformed tool turn: one repair re-ask, else the answer retry.
                problem = (
                    f"tool {turn.tool!r} is not available; the tools are: {', '.join(allowed)}"
                )
                if not repaired and tool_turns + 1 < self.ctx.max_tool_turns:
                    repaired = True
                    tool_turns += 1
                    repair = [
                        Message(role="assistant", text=turn.model_dump_json()[:RAW_ECHO_CHARS]),
                        Message(role="user", text=repair_note(problem, self.step.wedge)),
                    ]
                    continue
                return await self.answer(_Malformed(problem, turn.model_dump_json()), messages)
            await self.tool_turn(turn)
            tool_turns += 1


def _model_view(node: GraphNode) -> GraphNode:
    """A shell node as the model sees it: output capped (the node keeps all of it)."""
    if node.kind != "tool" or node.tool is None or node.tool.name != "shell":
        return node
    capped = model_output(node.tool.output)
    if capped == node.tool.output:
        return node
    return node.model_copy(update={"tool": node.tool.model_copy(update={"output": capped})})


def _failed(task: asyncio.Task[GraphNode]) -> bool:
    return task.done() and (task.cancelled() or task.exception() is not None)


async def run_step(
    sessionmaker: async_sessionmaker[AsyncSession], ctx: StepContext, bus: EventBus
) -> GraphNode:
    """Run an admitted step to its one final node and return that node.

    The step must be `queued` (it is started here). Uses its own DB sessions from
    `sessionmaker`. The caller holds the snapshot lease for the whole call and releases it
    afterwards. On cancellation the step is closed with an error node first (shielded),
    then CancelledError propagates.
    """
    run = _Run(sessionmaker=sessionmaker, ctx=ctx, bus=bus)
    try:
        return await _run_and_close(run)
    finally:
        # Success, error node, cancellation and shutdown alike; never raises.
        if run.sandbox is not None:
            await run.sandbox.end()


async def _run_and_close(run: _Run) -> GraphNode:
    ctx = run.ctx
    try:
        try:
            draft = run.final_node(answer=await run.loop())
            status: StepStatus = "done"
        except Exception as exc:
            if run.refused:
                raise
            if not isinstance(exc, _InvalidTwiceError):
                log.error("step %s failed: %s", ctx.step.id, type(exc).__name__, exc_info=exc)
            draft = run.final_node(error=_user_message(exc))
            status = "error"
        try:
            return await _finish(run, draft, status)
        except StepClosedError:
            raise
        except Exception as exc:
            if draft.kind == "error":
                raise
            log.error("closing step %s failed", ctx.step.id, exc_info=exc)
            return await _finish(run, run.final_node(error=ERR_INTERNAL), "error")
    except asyncio.CancelledError:
        if run.refused:
            raise
        if run.finish is None or _failed(run.finish):
            run.finish = asyncio.ensure_future(
                run.close(run.final_node(error=ERR_CANCELLED), "error")
            )
        try:
            await asyncio.shield(run.finish)
        except StepClosedError:
            pass  # already closed by the finish that was in flight
        except Exception as exc:
            log.error("closing cancelled step %s failed", ctx.step.id, exc_info=exc)
        raise


async def _finish(run: _Run, draft: GraphNode, status: StepStatus) -> GraphNode:
    """Close the step in a task that a cancellation cannot interrupt halfway."""
    run.finish = asyncio.ensure_future(run.close(draft, status))
    return await asyncio.shield(run.finish)
