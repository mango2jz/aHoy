"""Turn and Waypoint models (SPEC -> Agent step), and the domain and API models.

A step's turn union is `ToolTurn` plus the answer turn its wedge picks (`any_turn_for`).
Providers ask the model for it directly (union wire) or for its flat twin (`FLAT_OF`) and
convert; see plan.md (T2 spike) and T39.
"""

from typing import Annotated, Any, Literal, NamedTuple
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    GetJsonSchemaHandler,
    RootModel,
    StringConstraints,
    TypeAdapter,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, PydanticOmit

ToolName = Literal["list_dir", "read_file", "search", "shell", "outline", "read_section"]


class ToolTurn(BaseModel):
    action: Literal["tool"]
    tool: ToolName
    args: dict[str, Any]
    why: str


class _HarnessSet:
    """Field marker: left out of the validation-mode JSON Schema, kept in serialization mode.

    The model is asked for turns with the validation-mode schema (`model_json_schema()`,
    which the Gemini provider uses for both wires), so it never sees a harness-set field;
    API responses (serialization mode) still carry it.
    """

    def __get_pydantic_json_schema__(
        self, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        if handler.mode == "validation":
            raise PydanticOmit
        return handler(core_schema)


# --- v6 wire models (SPEC -> spec/harness.md -> Agent step) ----------------------------
# Every model the model writes forbids extra fields, so an answer of the wrong kind (a
# `deeper` step returning `quiz`, an intake answer in a waypoint schema, ...) fails
# validation and takes the normal retry. Harness-set fields (`valid`, `basis`, `claim_id`)
# are `_HarnessSet`: never in the schema sent to the model.

_WIRE = ConfigDict(extra="forbid")

CLAIM_ALIAS_PATTERN = r"^c[1-9][0-9]*$"


class CodeRef(BaseModel):
    model_config = _WIRE

    kind: Literal["code"] = "code"
    path: str
    start_line: int
    end_line: int
    note: str
    # Set by the harness after checking the ref against the snapshot (T6); never asked of
    # the model. False shows a warning badge.
    valid: Annotated[bool, _HarnessSet()] = True


class DocRef(BaseModel):
    model_config = _WIRE

    kind: Literal["doc"] = "doc"
    section_id: str  # e.g. "p12" or "s3"
    start_par: int
    end_par: int
    quote: str  # <= 300 chars, verbatim from those paragraphs
    note: str
    valid: Annotated[bool, _HarnessSet()] = True


SourceRef = Annotated[CodeRef | DocRef, Field(discriminator="kind")]


class KeyPoint(BaseModel):
    model_config = _WIRE

    text: str
    ref_ids: list[int] = []  # indexes into Waypoint.refs
    basis: Annotated[
        Literal["source_verified", "source_unverified", "inference"], _HarnessSet()
    ] = "inference"


class NextMove(BaseModel):
    """An Explore... direction (D24)."""

    model_config = _WIRE

    label: str  # <= 5 words, shown on the ring
    instruction: str  # the full question, sent as the steer's instruction
    target: Literal["unknown_prerequisite", "goal", "assumption", "tangent"]


class Waypoint(BaseModel):
    model_config = _WIRE

    title: str  # <= 8 words
    summary: str  # <= 150 words, plain language, markdown allowed
    key_points: list[KeyPoint]  # 2-5
    refs: list[SourceRef]
    assumptions: list[str] = []  # 0-3
    open_questions: list[str] = []  # 0-3
    next_moves: list[NextMove]  # 0-5, the Explore... ring
    confidence: Literal["high", "medium", "low"]


class CandidateClaim(BaseModel):
    model_config = _WIRE

    text: str
    kind: Literal["prerequisite", "core"]
    load_bearing: bool
    refs: list[SourceRef]


class Intake(BaseModel):
    model_config = _WIRE

    title: str
    summary: str  # <= 80 words
    claims: list[CandidateClaim]  # 5-12


class CheckTarget(BaseModel):
    """Exactly one of `key_point` / `claim_alias` is set."""

    model_config = _WIRE

    key_point: int | None = None  # index into the PARENT waypoint's key_points
    claim_alias: Annotated[str | None, Field(pattern=CLAIM_ALIAS_PATTERN)] = None  # e.g. "c3"

    @model_validator(mode="after")
    def _exactly_one(self) -> "CheckTarget":
        if (self.key_point is None) == (self.claim_alias is None):
            raise ValueError("exactly one of key_point and claim_alias must be set")
        return self


class QuizQuestion(BaseModel):
    model_config = _WIRE

    id: str  # "q1".."q3"
    target: CheckTarget
    question: str  # a retrieval or diagnostic question, not yes/no
    claim_id: Annotated[UUID | None, _HarnessSet()] = None  # resolved by the harness (T51)


class ClaimVerdict(BaseModel):
    model_config = _WIRE

    question_id: str | None = None  # quiz_answer steps: the graded question
    target: CheckTarget | None = None  # explain_back steps: what the explanation covered
    result: Literal["passed", "partial", "failed"]
    explanation: str  # what was right, what was missing
    claim_id: Annotated[UUID | None, _HarnessSet()] = None  # resolved by the harness (T51)


class QuizWaypoint(Waypoint):
    """The answer of `quiz` steps."""

    quiz: list[QuizQuestion]  # 2-3


class GradingWaypoint(Waypoint):
    """The answer of `explain_back` and `quiz_answer` steps."""

    verdicts: list[ClaimVerdict]  # >= 1


class QuizAnswer(BaseModel):
    """The captain's answer to one quiz question (quiz_answer steps)."""

    model_config = ConfigDict(extra="forbid")

    question_id: str
    text: Annotated[str, StringConstraints(max_length=2000)]


# --- turns ------------------------------------------------------------------------------
# One answer turn per step kind (SPEC: "Answer turns are typed by step kind"); the step's
# wedge picks it (`answer_turn_for`), and the turn union sent to the model is `ToolTurn`
# plus that answer turn.


class AnswerTurn(BaseModel):
    model_config = _WIRE

    action: Literal["answer"]
    answer: Waypoint


class QuizAnswerTurn(BaseModel):
    """The answer turn of `quiz` steps."""

    model_config = _WIRE

    action: Literal["answer"]
    answer: QuizWaypoint


class GradingAnswerTurn(BaseModel):
    """The answer turn of `explain_back` and `quiz_answer` steps."""

    model_config = _WIRE

    action: Literal["answer"]
    answer: GradingWaypoint


class IntakeTurn(BaseModel):
    """The answer turn of Intake steps."""

    model_config = _WIRE

    action: Literal["answer"]
    intake: Intake


AnyAnswerTurn = AnswerTurn | QuizAnswerTurn | GradingAnswerTurn | IntakeTurn
AnswerTurnModel = (
    type[AnswerTurn] | type[QuizAnswerTurn] | type[GradingAnswerTurn] | type[IntakeTurn]
)
# A waypoint of any kind (GraphNode.waypoint); subclasses first, so each serializes as itself.
AnyWaypoint = QuizWaypoint | GradingWaypoint | Waypoint

Turn = Annotated[ToolTurn | AnswerTurn, Field(discriminator="action")]
turn_adapter: TypeAdapter[ToolTurn | AnswerTurn] = TypeAdapter(Turn)


class AnyTurn(RootModel[Turn]):
    """Request marker for "any turn" (a class, so it can be passed as `schema`)."""


class AnyQuizTurn(RootModel[Annotated[ToolTurn | QuizAnswerTurn, Field(discriminator="action")]]):
    """Any turn of a `quiz` step."""


class AnyGradingTurn(
    RootModel[Annotated[ToolTurn | GradingAnswerTurn, Field(discriminator="action")]]
):
    """Any turn of an `explain_back` / `quiz_answer` step."""


class AnyIntakeTurn(RootModel[Annotated[ToolTurn | IntakeTurn, Field(discriminator="action")]]):
    """Any turn of an Intake step."""


AnyTurnModel = type[AnyTurn] | type[AnyQuizTurn] | type[AnyGradingTurn] | type[AnyIntakeTurn]
# What a provider may be asked to return: any turn of the step's kind, or (runaway guard,
# answer retry) that kind's answer turn only.
TurnSchema = AnyTurnModel | AnswerTurnModel

ANY_TURN_OF: dict[type[BaseModel], AnyTurnModel] = {
    AnswerTurn: AnyTurn,
    QuizAnswerTurn: AnyQuizTurn,
    GradingAnswerTurn: AnyGradingTurn,
    IntakeTurn: AnyIntakeTurn,
}
ANSWER_TURNS: frozenset[type[BaseModel]] = frozenset(ANY_TURN_OF)

INTAKE_WEDGE = "intake"
QUIZ_WEDGE = "quiz"
GRADING_WEDGES: frozenset[str] = frozenset({"explain_back", "quiz_answer"})


def answer_turn_for(wedge: str) -> AnswerTurnModel:
    """The answer turn of a step by its wedge (SPEC -> Steps and wedges)."""
    if wedge == INTAKE_WEDGE:
        return IntakeTurn
    if wedge == QUIZ_WEDGE:
        return QuizAnswerTurn
    if wedge in GRADING_WEDGES:
        return GradingAnswerTurn
    return AnswerTurn


def any_turn_for(wedge: str) -> AnyTurnModel:
    """The turn union of a step by its wedge: `ToolTurn` + `answer_turn_for(wedge)`."""
    return ANY_TURN_OF[answer_turn_for(wedge)]


# Every harness-set field name on the wire models (`_HarnessSet`); tests keep it in sync.
HARNESS_SET_KEYS: frozenset[str] = frozenset({"valid", "basis", "claim_id"})


def _is_harness_set(field: Any) -> bool:
    return any(isinstance(m, _HarnessSet) for m in field.metadata)


def _scrub_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return scrub_harness_set(value)
    if isinstance(value, list):
        new = [_scrub_value(v) for v in value]
        return value if all(a is b for a, b in zip(new, value, strict=True)) else new
    return value


def scrub_harness_set[M: BaseModel](obj: M) -> M:
    """A copy of `obj` with every harness-set field (`valid`, `basis`, `claim_id`) back at
    its default, however deep. The model may write them; the harness ignores them (the
    rule on both wires) and sets them itself."""
    update: dict[str, Any] = {}
    for name, field in type(obj).model_fields.items():
        value = getattr(obj, name)
        if _is_harness_set(field):
            if value != field.default:
                update[name] = field.default
            continue
        new = _scrub_value(value)
        if new is not value:
            update[name] = new
    return obj.model_copy(update=update) if update else obj


def strip_harness_set_keys(node: Any) -> Any:
    """JSON data with every harness-set key removed, so the flat wire (whose flat refs have
    no `valid`) ignores them instead of rejecting them, like the union wire."""
    if isinstance(node, list):
        return [strip_harness_set_keys(v) for v in node]
    if isinstance(node, dict):
        return {k: strip_harness_set_keys(v) for k, v in node.items() if k not in HARNESS_SET_KEYS}
    return node


def is_answer_only(schema: TurnSchema) -> bool:
    """Is `schema` an answer turn (tools removed), not a turn union?"""
    return schema in ANSWER_TURNS


class TurnConversionError(ValueError):
    """A flat turn is internally inconsistent (e.g. a tool turn without its required args)."""


# --- flat wire (the fallback if the model API cannot take the unions) -------------------
# `SourceRef` becomes `FlatSourceRef` (`kind` + every field of both refs, optional), and
# each model holding refs gets a flat twin. `from_flat` converts a validated flat reply
# back to its union model (a ref missing a field of its kind raises `ValidationError`).


class FlatSourceRef(BaseModel):
    model_config = _WIRE

    kind: Literal["code", "doc"]
    path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    section_id: str | None = None
    start_par: int | None = None
    end_par: int | None = None
    quote: str | None = None
    note: str


class FlatWaypoint(BaseModel):
    model_config = _WIRE

    title: str
    summary: str
    key_points: list[KeyPoint]
    refs: list[FlatSourceRef]
    assumptions: list[str] = []
    open_questions: list[str] = []
    next_moves: list[NextMove]
    confidence: Literal["high", "medium", "low"]


class FlatCandidateClaim(BaseModel):
    model_config = _WIRE

    text: str
    kind: Literal["prerequisite", "core"]
    load_bearing: bool
    refs: list[FlatSourceRef]


class FlatIntake(BaseModel):
    model_config = _WIRE

    title: str
    summary: str
    claims: list[FlatCandidateClaim]


class FlatQuizWaypoint(FlatWaypoint):
    quiz: list[QuizQuestion]


class FlatGradingWaypoint(FlatWaypoint):
    verdicts: list[ClaimVerdict]


class FlatAnswerTurn(BaseModel):
    model_config = _WIRE

    action: Literal["answer"]
    answer: FlatWaypoint


class FlatQuizAnswerTurn(BaseModel):
    model_config = _WIRE

    action: Literal["answer"]
    answer: FlatQuizWaypoint


class FlatGradingAnswerTurn(BaseModel):
    model_config = _WIRE

    action: Literal["answer"]
    answer: FlatGradingWaypoint


class FlatIntakeTurn(BaseModel):
    model_config = _WIRE

    action: Literal["answer"]
    intake: FlatIntake


_CODE_FIELDS = frozenset({"kind", "path", "start_line", "end_line", "note"})
_DOC_FIELDS = frozenset({"kind", "section_id", "start_par", "end_par", "quote", "note"})


def _strip_foreign(node: Any) -> Any:
    """Drop the other kind's fields from every flat ref, so a code ref never carries a
    stray quote and vice versa (the union refs forbid extra fields)."""
    if isinstance(node, list):
        return [_strip_foreign(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: _strip_foreign(v) for k, v in node.items()}
    if out.get("kind") == "code" and "note" in out:
        return {k: v for k, v in out.items() if k in _CODE_FIELDS}
    if out.get("kind") == "doc" and "note" in out:
        return {k: v for k, v in out.items() if k in _DOC_FIELDS}
    return out


def from_flat[M: BaseModel](flat: BaseModel, target: type[M]) -> M:
    """Validate a flat reply's content as its union model `target`."""
    return target.model_validate(_strip_foreign(flat.model_dump(exclude_none=True)))


# Which flat fields each tool takes, and which of them are required.
_TOOL_ARGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "list_dir": (("path", "depth"), ("path",)),
    "read_file": (("path", "start_line"), ("path",)),
    "search": (("query", "glob"), ("query",)),
    "shell": (("command",), ("command",)),
    "outline": ((), ()),
    "read_section": (("section_id", "start_par"), ("section_id",)),
}


class FlatTurnBase(BaseModel):
    """Flat wire shape of a turn union: the fallback if the model API cannot take it.

    The google-genai SDK's `response_schema` (Gemini Developer API) rejects both the
    discriminated union (`oneOf` + `discriminator`) and the free-form
    `args: dict[str, Any]` (`additionalProperties`). Here tool args are typed optional
    fields and `to_turn()` builds the real turn; each subclass adds its step kind's answer.

    A tool turn needs `tool`, `why` and that tool's required args (list_dir/read_file:
    `path`; search: `query`; shell: `command`), like union mode. `start_line` and `depth`
    stay optional and are left out of `args` when absent; the tool applies its default (1).
    """

    action: Literal["tool", "answer"]
    tool: ToolName | None = None
    why: str | None = None
    path: str | None = None
    start_line: int | None = None
    depth: int | None = None
    query: str | None = None
    glob: str | None = None
    command: str | None = None
    section_id: str | None = None
    start_par: int | None = None

    def _answer_turn(self) -> AnyAnswerTurn:
        raise NotImplementedError

    def to_turn(self) -> ToolTurn | AnyAnswerTurn:
        if self.action == "answer":
            return self._answer_turn()
        if self.tool is None:
            raise TurnConversionError("tool turn without a tool")
        if self.why is None:
            raise TurnConversionError("tool turn without a why")
        allowed, required = _TOOL_ARGS[self.tool]
        args = {name: getattr(self, name) for name in allowed if getattr(self, name) is not None}
        missing = [name for name in required if name not in args]
        if missing:
            raise TurnConversionError(f"{self.tool} turn missing {', '.join(missing)}")
        return ToolTurn(action="tool", tool=self.tool, args=args, why=self.why)


def _no_answer() -> TurnConversionError:
    return TurnConversionError("answer turn without an answer")


class FlatTurn(FlatTurnBase):
    """Flat wire shape of `AnyTurn`."""

    answer: FlatWaypoint | None = None

    def _answer_turn(self) -> AnyAnswerTurn:
        if self.answer is None:
            raise _no_answer()
        return from_flat(FlatAnswerTurn(action="answer", answer=self.answer), AnswerTurn)


class FlatQuizTurn(FlatTurnBase):
    """Flat wire shape of `AnyQuizTurn`."""

    answer: FlatQuizWaypoint | None = None

    def _answer_turn(self) -> AnyAnswerTurn:
        if self.answer is None:
            raise _no_answer()
        return from_flat(FlatQuizAnswerTurn(action="answer", answer=self.answer), QuizAnswerTurn)


class FlatGradingTurn(FlatTurnBase):
    """Flat wire shape of `AnyGradingTurn`."""

    answer: FlatGradingWaypoint | None = None

    def _answer_turn(self) -> AnyAnswerTurn:
        if self.answer is None:
            raise _no_answer()
        flat = FlatGradingAnswerTurn(action="answer", answer=self.answer)
        return from_flat(flat, GradingAnswerTurn)


class FlatIntakeAnyTurn(FlatTurnBase):
    """Flat wire shape of `AnyIntakeTurn`: an answer carries `intake`."""

    intake: FlatIntake | None = None

    def _answer_turn(self) -> AnyAnswerTurn:
        if self.intake is None:
            raise TurnConversionError("answer turn without an intake")
        return from_flat(FlatIntakeTurn(action="answer", intake=self.intake), IntakeTurn)


# Union request model -> its flat wire twin (what flat mode sends and validates).
FLAT_OF: dict[type[BaseModel], type[BaseModel]] = {
    AnyTurn: FlatTurn,
    AnyQuizTurn: FlatQuizTurn,
    AnyGradingTurn: FlatGradingTurn,
    AnyIntakeTurn: FlatIntakeAnyTurn,
    AnswerTurn: FlatAnswerTurn,
    QuizAnswerTurn: FlatQuizAnswerTurn,
    GradingAnswerTurn: FlatGradingAnswerTurn,
    IntakeTurn: FlatIntakeTurn,
    Waypoint: FlatWaypoint,
    QuizWaypoint: FlatQuizWaypoint,
    GradingWaypoint: FlatGradingWaypoint,
    CandidateClaim: FlatCandidateClaim,
    Intake: FlatIntake,
}


# --- Domain and API models (SPEC -> Data model, API, Command modes) -------------------
# Timestamps are aware datetimes. GitHubTokens and AuthSession are DB-only (T4).

CommandMode = Literal["read_only", "safe", "auto"]
SessionStatus = Literal["preparing", "ready", "failed"]
StepStatus = Literal["queued", "running", "done", "error", "interrupted"]
NodeKind = Literal["root", "tool", "blocked", "intake", "waypoint", "error"]
SourceKind = Literal["github_repo", "web_url", "upload_pdf"]
DocumentKind = Literal["web_url", "upload_pdf"]
ClaimOrigin = Literal["intake_candidate", "captain_added", "key_point"]
ClaimKind = Literal["prerequisite", "core", "key_point", "captain"]
ClaimEventKind = Literal[
    "declared_known",
    "declared_unsure",
    "declared_unknown",
    "check_passed",
    "check_partial",
    "check_failed",
]
ClaimEventMethod = Literal["intake", "explain_back", "quiz_answer"]
ClaimEventActor = Literal["captain", "model_grader"]

# The Session fields that exist only for GitHub repo sessions (None for document sessions).
REPO_FIELDS: tuple[str, ...] = (
    "installation_id",
    "repo_id",
    "repo_full_name",
    "ref",
    "commit_sha",
)

# SPEC -> Tools: the default Safe-mode allowlist.
DEFAULT_SAFE_ALLOWLIST: tuple[str, ...] = (
    "ls",
    "cat",
    "head",
    "tail",
    "wc",
    "find",
    "rg",
    "grep",
    "tree",
    "git status",
    "git log",
    "git diff",
    "git show",
    "git blame",
)


class UserSettings(BaseModel):
    """Per-user settings: command mode, Safe-mode allowlist, model id (also the PUT body)."""

    model_config = ConfigDict(extra="forbid")

    mode: CommandMode = "safe"
    allowlist: list[str] = Field(default_factory=lambda: list(DEFAULT_SAFE_ALLOWLIST))
    model: str


class User(BaseModel):
    id: UUID
    github_id: int | None
    github_login: str | None
    avatar_url: str | None
    google_sub: str | None = None
    google_email: str | None = None
    settings: UserSettings
    private_repo_notice_ack_at: AwareDatetime | None
    document_notice_ack_at: AwareDatetime | None
    created_at: AwareDatetime

    @property
    def handle(self) -> str | None:
        return self.github_login or self.google_email


class Session(BaseModel):
    """A knowledge tree over one source. Repo fields are set iff source_kind is github_repo."""

    id: UUID
    owner_id: UUID
    source_kind: SourceKind
    installation_id: int | None
    repo_id: int | None  # GitHub numeric id; survives renames
    repo_full_name: str | None  # display only
    ref: str | None  # what the user asked for, e.g. "main"
    commit_sha: str | None  # what the session is pinned to
    private: bool  # repo visibility at creation; True for every document session
    status: SessionStatus
    status_reason: str | None = None
    shared: bool = False  # always False for document sessions
    goal: str | None = None  # set once by POST /intake
    intake_submitted_at: AwareDatetime | None = None  # set once by POST /intake
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _check_source_fields(self) -> "Session":
        is_repo = self.source_kind == "github_repo"
        for name in REPO_FIELDS:
            if (getattr(self, name) is not None) != is_repo:
                which = "requires" if is_repo else "must not have"
                raise ValueError(f"{self.source_kind} session {which} '{name}'")
        if not is_repo and (not self.private or self.shared):
            raise ValueError("a document session is private and never shared")
        return self

    def repo_pin(self) -> "RepoPin":
        """The repo fields of a github_repo session, typed as set. ValueError otherwise."""
        if (
            self.installation_id is None
            or self.repo_id is None
            or self.commit_sha is None
            or self.source_kind != "github_repo"
        ):
            raise ValueError(f"session {self.id} is not a GitHub repo session")
        return RepoPin(self.installation_id, self.repo_id, self.commit_sha)


class RepoPin(NamedTuple):
    """What a repo session is pinned to (Session.repo_pin)."""

    installation_id: int
    repo_id: int
    commit_sha: str


class Document(BaseModel):
    """The source of a document session (one per session)."""

    id: UUID
    session_id: UUID
    owner_id: UUID
    kind: DocumentKind
    source_url: str | None  # web only; never logged, never in model context
    final_url: str | None  # after redirects (web only); same rules
    file_name: str | None  # upload only; sanitised, display only
    content_type: str
    sha256: str  # what the session is pinned to
    byte_size: int
    page_count: int | None
    title: str
    extractor: str
    char_count: int
    fetched_at: AwareDatetime

    @model_validator(mode="after")
    def _check_kind_fields(self) -> "Document":
        web = (self.source_url, self.final_url)
        if self.kind == "web_url":
            ok = None not in web and self.file_name is None
        else:
            ok = web == (None, None) and self.file_name is not None
        if not ok:
            raise ValueError("web documents carry both URLs, uploads only a file name")
        return self


class Claim(BaseModel):
    """A claim of a session; append-only. Its status is derived per path from ClaimEvents."""

    id: UUID
    session_id: UUID
    origin: ClaimOrigin
    origin_node_id: UUID  # intake node, or the waypoint whose key point it is
    # unique with origin_node_id for key_point claims
    key_point_index: Annotated[int, Field(ge=0)] | None
    alias_no: Annotated[
        int, Field(ge=1)
    ]  # per-session number behind the alias "c<n>"; never reused
    text: str
    kind: ClaimKind
    load_bearing: bool
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _check_key_point_index(self) -> "Claim":
        if (self.origin == "key_point") != (self.key_point_index is not None):
            raise ValueError("key_point_index is set exactly for key_point claims")
        if self.kind not in CLAIM_KINDS_BY_ORIGIN[self.origin]:
            raise ValueError(f"a {self.origin} claim cannot be of kind {self.kind!r}")
        return self


# Which claim kinds each origin may have (mirrors ck_claims_origin_kind).
CLAIM_KINDS_BY_ORIGIN: dict[str, frozenset[str]] = {
    "intake_candidate": frozenset({"prerequisite", "core"}),
    "captain_added": frozenset({"captain"}),
    "key_point": frozenset({"key_point"}),
}


class ClaimEvent(BaseModel):
    """A declaration or check of a claim at a node; append-only."""

    id: UUID
    session_id: UUID
    claim_id: UUID
    node_id: UUID  # where it happened; drives per-path status
    step_id: UUID | None  # None for intake declarations (a captain action)
    kind: ClaimEventKind
    method: ClaimEventMethod
    actor: ClaimEventActor
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _check_intake_declaration(self) -> "ClaimEvent":
        # Declarations happen only at intake, by the captain, outside any step.
        intake = self.method == "intake"
        if (
            self.kind.startswith("declared_") != intake
            or (self.actor == "captain") != intake
            or (self.step_id is None) != intake
        ):
            raise ValueError("declarations are exactly the intake events: captain, no step")
        return self


class Step(BaseModel):
    """One steer is one step."""

    id: UUID
    session_id: UUID
    parent_node_id: UUID | None
    steered_by: UUID
    wedge: str
    instruction: str
    allow_command: str | None = None
    answers: list[QuizAnswer] | None = None  # quiz_answer steps only
    frame_claim_ids: list[UUID] = []  # written when the step starts running, never changed
    mode: CommandMode
    provider: str
    model: str
    status: StepStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None = None
    closed_at: AwareDatetime | None = None


class SteerRequest(BaseModel):
    """Body of POST /api/sessions/{id}/steer."""

    model_config = ConfigDict(extra="forbid")

    parent_id: UUID  # a waypoint of the session
    wedge: Annotated[str, StringConstraints(min_length=1, max_length=32, pattern=r"^[a-z_]+$")]
    instruction: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]
    # stored on the step; used from T13 on
    allow_command: Annotated[str, StringConstraints(max_length=2000)] | None = None
    answers: list[QuizAnswer] | None = None

    @model_validator(mode="after")
    def _answers_are_for_quiz_answer(self) -> "SteerRequest":
        if (self.wedge == "quiz_answer") != (self.answers is not None):
            raise ValueError("answers are required exactly for quiz_answer")
        if self.answers == []:
            raise ValueError("quiz_answer requires at least one answer")
        return self


class Steer(BaseModel):
    """The steer recorded on a node: wedge, instruction, allow_command, answers, steered_by."""

    model_config = ConfigDict(extra="forbid")

    wedge: str
    instruction: str
    allow_command: str | None = None
    answers: list[QuizAnswer] | None = None
    steered_by: UUID


class ToolCall(BaseModel):
    name: ToolName
    args: dict[str, Any]
    output: str
    exit_code: int | None = None
    approved_by: UUID | None = None


class Blocked(BaseModel):
    command: str
    reason: str
    why: str


class GraphNode(BaseModel):
    id: UUID
    session_id: UUID
    step_id: UUID | None  # None only for the root node
    parent_id: UUID | None
    kind: NodeKind
    steer: Steer | None = None
    mode: CommandMode | None = None  # on waypoint/error nodes
    tool: ToolCall | None = None
    blocked: Blocked | None = None
    intake: Intake | None = None  # intake nodes only
    waypoint: AnyWaypoint | None = None
    error: str | None = None  # error nodes only: short user-safe text, never a trace or secret
    model: str
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _check_kind_payload(self) -> "GraphNode":
        # step_id is None exactly for the root node.
        if (self.kind == "root") != (self.step_id is None):
            raise ValueError("step_id must be None exactly when kind is 'root'")
        payloads = {
            "tool": self.tool,
            "blocked": self.blocked,
            "intake": self.intake,
            "waypoint": self.waypoint,
        }
        # root and error nodes carry none of them.
        wanted = self.kind if self.kind in payloads else None
        for name, value in payloads.items():
            if name == wanted and value is None:
                raise ValueError(f"{self.kind} node requires '{name}'")
            if name != wanted and value is not None:
                raise ValueError(f"{self.kind} node must not have '{name}'")
        if self.kind == "error":
            if not self.error or not self.error.strip():
                raise ValueError("error node requires a non-empty 'error'")
        elif self.error is not None:
            raise ValueError(f"{self.kind} node must not have 'error'")
        return self


# SSE events (GET /api/steps/{step_id}/events). `seq` is per step and is the SSE `id`.
# `queued`, `tool_started` and `status` are transient: never replayed.


class _StepEvent(BaseModel):
    seq: int


class StatusEvent(_StepEvent):
    type: Literal["status"] = "status"
    status: StepStatus


class QueuedEvent(_StepEvent):
    type: Literal["queued"] = "queued"


class ToolStartedEvent(_StepEvent):
    type: Literal["tool_started"] = "tool_started"
    name: ToolName
    args: dict[str, Any]
    why: str


class ToolDoneEvent(_StepEvent):
    type: Literal["tool_done"] = "tool_done"
    node: GraphNode


class BlockedEvent(_StepEvent):
    type: Literal["blocked"] = "blocked"
    node: GraphNode


class WaypointEvent(_StepEvent):
    type: Literal["waypoint"] = "waypoint"
    node: GraphNode


class IntakeEvent(_StepEvent):
    """An Intake step's final intake node (it ends the stream like `waypoint`)."""

    type: Literal["intake"] = "intake"
    node: GraphNode


class ErrorEvent(_StepEvent):
    type: Literal["error"] = "error"
    node: GraphNode


StepEvent = Annotated[
    StatusEvent
    | QueuedEvent
    | ToolStartedEvent
    | ToolDoneEvent
    | BlockedEvent
    | WaypointEvent
    | IntakeEvent
    | ErrorEvent,
    Field(discriminator="type"),
]
step_event_adapter: TypeAdapter[
    StatusEvent
    | QueuedEvent
    | ToolStartedEvent
    | ToolDoneEvent
    | BlockedEvent
    | WaypointEvent
    | IntakeEvent
    | ErrorEvent
] = TypeAdapter(StepEvent)

# The node-bearing events: persisted, so they are replayed after `Last-Event-ID`.
REPLAYABLE_EVENT_TYPES: frozenset[str] = frozenset(
    {"tool_done", "blocked", "waypoint", "intake", "error"}
)
