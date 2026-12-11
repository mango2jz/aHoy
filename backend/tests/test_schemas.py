from datetime import UTC, datetime
from typing import Any, Literal, get_args
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ahoy.harness import schemas as s

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
UID = uuid4()


def wp() -> s.Waypoint:
    return s.Waypoint(
        title="t",
        summary="x",
        key_points=[s.KeyPoint(text="a", ref_ids=[0]), s.KeyPoint(text="b")],
        refs=[s.CodeRef(path="a.py", start_line=1, end_line=2, note="n")],
        next_moves=[s.NextMove(label="l", instruction="i", target="goal")],
        confidence="high",
    )


def intake() -> s.Intake:
    refs: list[s.SourceRef] = [
        s.CodeRef(path="a.py", start_line=1, end_line=2, note="n"),
        s.DocRef(section_id="p1", start_par=1, end_par=2, quote="q", note="n"),
    ]
    return s.Intake(
        title="t",
        summary="x",
        claims=[s.CandidateClaim(text="c", kind="core", load_bearing=True, refs=refs)],
    )


def node(kind: s.NodeKind = "waypoint") -> s.GraphNode:
    full = {
        "steer": s.Steer(wedge="deeper", instruction="go", allow_command="ls", steered_by=UID),
        "tool": s.ToolCall(
            name="shell", args={"command": "ls"}, output="o", exit_code=0, approved_by=UID
        ),
        "blocked": s.Blocked(command="rm x", reason="not allowlisted", why="clean up"),
        "waypoint": wp(),
        "intake": intake(),
    }
    payloads = ("tool", "blocked", "intake", "waypoint")
    payload: dict[str, Any] = {kind: full[kind]} if kind in payloads else {}
    if kind == "error":
        payload["error"] = "step failed"
    return s.GraphNode(
        id=uuid4(),
        session_id=uuid4(),
        step_id=uuid4(),
        parent_id=uuid4(),
        kind=kind,
        steer=full["steer"],  # type: ignore[arg-type]
        mode="safe",
        **payload,  # type: ignore[arg-type]
        model="gemini/m",
        created_at=NOW,
    )


def doc_session(**over: Any) -> s.Session:
    data: dict[str, Any] = {
        "id": uuid4(),
        "owner_id": UID,
        "source_kind": "upload_pdf",
        "installation_id": None,
        "repo_id": None,
        "repo_full_name": None,
        "ref": None,
        "commit_sha": None,
        "private": True,
        "status": "ready",
        "goal": "learn",
        "intake_submitted_at": NOW,
        "created_at": NOW,
    }
    return s.Session.model_validate(data | over)


def models() -> list[BaseModel]:
    settings = s.UserSettings(model="gemini/m")
    step = s.Step(
        id=uuid4(),
        session_id=uuid4(),
        parent_node_id=None,
        steered_by=UID,
        wedge="w",
        instruction="i",
        allow_command=None,
        mode="auto",
        provider="gemini",
        model="gemini/m",
        status="running",
        created_at=NOW,
        started_at=NOW,
        closed_at=None,
    )
    return [
        settings,
        s.User(
            id=UID,
            github_id=1,
            github_login="a",
            avatar_url="u",
            settings=settings,
            private_repo_notice_ack_at=None,
            document_notice_ack_at=None,
            created_at=NOW,
        ),
        s.Session(
            id=uuid4(),
            owner_id=UID,
            source_kind="github_repo",
            installation_id=2,
            repo_id=3,
            repo_full_name="o/r",
            ref="main",
            commit_sha="abc",
            private=True,
            status="ready",
            created_at=NOW,
        ),
        doc_session(),
        step,
        step.model_copy(
            update={
                "answers": [s.QuizAnswer(question_id="q1", text="a")],
                "frame_claim_ids": [UID],
            }
        ),
        s.Document(
            id=uuid4(),
            session_id=uuid4(),
            owner_id=UID,
            kind="web_url",
            source_url="https://e.x/a",
            final_url="https://e.x/b",
            file_name=None,
            content_type="text/html",
            sha256="0" * 64,
            byte_size=10,
            page_count=None,
            title="t",
            extractor="trafilatura",
            char_count=9,
            fetched_at=NOW,
        ),
        s.Claim(
            id=uuid4(),
            session_id=uuid4(),
            origin="key_point",
            origin_node_id=uuid4(),
            key_point_index=0,
            alias_no=1,
            text="c",
            kind="key_point",
            load_bearing=False,
            created_at=NOW,
        ),
        s.ClaimEvent(
            id=uuid4(),
            session_id=uuid4(),
            claim_id=uuid4(),
            node_id=uuid4(),
            step_id=None,
            kind="declared_known",
            method="intake",
            actor="captain",
            created_at=NOW,
        ),
        s.CheckTarget(claim_alias="c3"),
        s.KeyPoint(text="k", ref_ids=[0]),
        node("intake"),
        s.SteerRequest(parent_id=uuid4(), wedge="w", instruction="i"),
        s.Steer(wedge="w", instruction="i", steered_by=UID),
        s.ToolCall(name="read_file", args={"path": "a"}, output="o"),
        s.Blocked(command="c", reason="r", why="w"),
        node(),
        s.StatusEvent(seq=0, status="queued"),
        s.QueuedEvent(seq=1),
        s.ToolStartedEvent(seq=2, name="shell", args={"command": "ls"}, why="w"),
        s.ToolDoneEvent(seq=3, node=node("tool")),
        s.BlockedEvent(seq=4, node=node("blocked")),
        s.WaypointEvent(seq=5, node=node()),
        s.ErrorEvent(seq=6, node=node("error")),
    ]


@pytest.mark.parametrize("m", models(), ids=lambda m: type(m).__name__)
def test_round_trip(m: BaseModel) -> None:
    again = type(m).model_validate_json(m.model_dump_json())
    assert again == m
    assert type(m).model_validate(m.model_dump(mode="json")) == m


def test_event_discriminator_resolves_each_variant() -> None:
    events = [m for m in models() if type(m).__name__.endswith("Event") and hasattr(m, "seq")]
    assert {e.type for e in events} == {  # type: ignore[attr-defined]
        "status",
        "queued",
        "tool_started",
        "tool_done",
        "blocked",
        "waypoint",
        "error",
    }
    for e in events:
        parsed = s.step_event_adapter.validate_json(e.model_dump_json())
        assert type(parsed) is type(e)
        assert parsed.seq == e.seq  # type: ignore[attr-defined]


def test_event_requires_seq_and_known_type() -> None:
    with pytest.raises(ValidationError):
        s.step_event_adapter.validate_python({"type": "queued"})
    with pytest.raises(ValidationError):
        s.step_event_adapter.validate_python({"type": "nope", "seq": 1})


def lits(annotation: Any) -> set[str]:
    return set(get_args(annotation))


def test_literals_match_spec() -> None:
    assert lits(s.CommandMode) == {"read_only", "safe", "auto"}
    assert lits(s.SessionStatus) == {"preparing", "ready", "failed"}
    assert lits(s.StepStatus) == {"queued", "running", "done", "error", "interrupted"}
    assert lits(s.NodeKind) == {"root", "tool", "blocked", "intake", "waypoint", "error"}
    assert lits(s.SourceKind) == {"github_repo", "web_url", "upload_pdf"}
    assert lits(s.ToolName) == {
        "list_dir",
        "read_file",
        "search",
        "shell",
        "outline",
        "read_section",
    }
    assert lits(s.Session.model_fields["status"].annotation) == lits(s.SessionStatus)
    assert lits(s.Step.model_fields["mode"].annotation) == lits(s.CommandMode)
    assert lits(s.Step.model_fields["status"].annotation) == lits(s.StepStatus)
    assert lits(s.GraphNode.model_fields["kind"].annotation) == lits(s.NodeKind)
    event_types = {
        t.model_fields["type"].default
        for t in (
            s.StatusEvent,
            s.QueuedEvent,
            s.ToolStartedEvent,
            s.ToolDoneEvent,
            s.BlockedEvent,
            s.WaypointEvent,
            s.ErrorEvent,
        )
    }
    assert event_types == {
        "status",
        "queued",
        "tool_started",
        "tool_done",
        "blocked",
        "waypoint",
        "error",
    }
    for cls in (s.StatusEvent, s.QueuedEvent):
        assert get_args(cls.model_fields["type"].annotation) == (cls.model_fields["type"].default,)
    assert Literal


def test_default_allowlist_matches_spec() -> None:
    assert s.UserSettings(model="m").allowlist == [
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
    ]
    assert s.UserSettings(model="m").mode == "safe"


def test_graph_node_keeps_waypoint_and_root_has_no_step() -> None:
    n = node()
    assert isinstance(n.waypoint, s.Waypoint)
    root = n.model_copy(
        update={
            "kind": "root",
            "step_id": None,
            "parent_id": None,
            "waypoint": None,
            "tool": None,
            "blocked": None,
        }
    )
    assert s.GraphNode.model_validate_json(root.model_dump_json()).step_id is None


@pytest.mark.parametrize(
    "cls, data",
    [
        (s.SteerRequest, {"parent_id": str(uuid4()), "wedge": "w", "instruction": "i"}),
        (s.Steer, {"wedge": "w", "instruction": "i", "steered_by": str(UID)}),
        (s.UserSettings, {"model": "m"}),
    ],
)
def test_request_bodies_reject_extra(cls: type[BaseModel], data: dict[str, Any]) -> None:
    cls.model_validate(data)
    with pytest.raises(ValidationError):
        cls.model_validate({**data, "extra": 1})


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        s.Session.model_validate({**models()[2].model_dump(), "created_at": "2026-11-25T12:00:00"})


def test_invalid_literal_rejected() -> None:
    with pytest.raises(ValidationError):
        s.UserSettings(mode="yolo", model="m")  # type: ignore[arg-type]


def _nd(**over: Any) -> dict[str, Any]:
    base = node().model_dump()
    base.update(over)
    return base


@pytest.mark.parametrize(
    "over",
    [
        {"step_id": None},
        {"kind": "root"},
        {"kind": "root", "step_id": None},
        {"waypoint": None},
        {"tool": node("tool").tool},
        {"kind": "tool"},
        {"kind": "blocked", "waypoint": None},
        {"kind": "error"},
        {"kind": "error", "waypoint": None, "error": None},
        {"kind": "error", "waypoint": None, "error": "  "},
        {"error": "boom"},
        {"intake": intake()},
        {"kind": "intake"},
        {"kind": "intake", "waypoint": None},
    ],
)
def test_graph_node_rejects_invalid_combos(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        s.GraphNode.model_validate(_nd(**over))


def test_graph_node_accepts_valid_kinds() -> None:
    for kind in ("tool", "blocked", "intake", "waypoint", "error"):
        node(kind)  # type: ignore[arg-type]
    base = node("error").model_dump()
    root = {**base, "kind": "root", "step_id": None, "parent_id": None, "error": None}
    assert s.GraphNode.model_validate(root).kind == "root"


def test_replayable_event_types_are_the_node_bearing_events() -> None:
    node_bearing = {
        t.model_fields["type"].default
        for t in (
            s.StatusEvent,
            s.QueuedEvent,
            s.ToolStartedEvent,
            s.ToolDoneEvent,
            s.BlockedEvent,
            s.WaypointEvent,
            s.IntakeEvent,
            s.ErrorEvent,
        )
        if "node" in t.model_fields
    }
    assert node_bearing == s.REPLAYABLE_EVENT_TYPES


def _steer(**over: Any) -> dict[str, Any]:
    return {"parent_id": str(uuid4()), "wedge": "deeper", "instruction": "i", **over}


@pytest.mark.parametrize("wedge", ["", "a" * 33, "Deeper", "a-b"])
def test_steer_request_rejects_bad_wedge(wedge: str) -> None:
    with pytest.raises(ValidationError):
        s.SteerRequest.model_validate(_steer(wedge=wedge))


def test_steer_request_rejects_long_allow_command() -> None:
    with pytest.raises(ValidationError):
        s.SteerRequest.model_validate(_steer(allow_command="x" * 2001))


@pytest.mark.parametrize("wedge", ["overview", "zoom_out", "a" * 32])
def test_steer_request_accepts_valid(wedge: str) -> None:
    r = s.SteerRequest.model_validate(_steer(wedge=wedge, allow_command="x" * 2000))
    assert r.wedge == wedge


def test_intake_node_needs_a_step() -> None:
    with pytest.raises(ValidationError):
        s.GraphNode.model_validate({**node("intake").model_dump(), "step_id": None})


@pytest.mark.parametrize(
    "over",
    [
        {"repo_id": 3},
        {"source_kind": "github_repo"},
        {"private": False},
        {"shared": True},
    ],
)
def test_session_source_fields(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        doc_session(**over)


def test_repo_pin() -> None:
    repo = models()[2]
    assert isinstance(repo, s.Session)
    assert repo.repo_pin() == s.RepoPin(installation_id=2, repo_id=3, commit_sha="abc")
    with pytest.raises(ValueError, match="not a GitHub repo session"):
        doc_session().repo_pin()


def test_claim_key_point_index_iff_key_point() -> None:
    claim = next(m for m in models() if isinstance(m, s.Claim)).model_dump()
    with pytest.raises(ValidationError):
        s.Claim.model_validate({**claim, "key_point_index": None})
    with pytest.raises(ValidationError):
        s.Claim.model_validate({**claim, "origin": "captain_added", "kind": "captain"})


def test_check_target_and_quiz_answer_limits() -> None:
    for bad in ({}, {"key_point": 0, "claim_alias": "c1"}, {"claim_alias": "c0"}):
        with pytest.raises(ValidationError):
            s.CheckTarget.model_validate(bad)
    with pytest.raises(ValidationError):
        s.QuizAnswer(question_id="q1", text="x" * 2001)


def test_source_ref_union_picks_each_arm() -> None:
    claim = intake().claims[0]
    again = s.CandidateClaim.model_validate_json(claim.model_dump_json())
    assert [type(r) for r in again.refs] == [s.CodeRef, s.DocRef]


def test_claim_numbers_and_origin_kind() -> None:
    claim = next(m for m in models() if isinstance(m, s.Claim)).model_dump()
    for over in (
        {"alias_no": 0},
        {"key_point_index": -1},
        {"kind": "core"},
        {"origin": "intake_candidate", "key_point_index": None, "kind": "captain"},
        {"origin": "captain_added", "key_point_index": None, "kind": "core"},
    ):
        with pytest.raises(ValidationError):
            s.Claim.model_validate({**claim, **over})
    s.Claim.model_validate(
        {**claim, "origin": "captain_added", "key_point_index": None, "kind": "captain"}
    )


def test_claim_event_declarations_are_intake_only() -> None:
    event = next(m for m in models() if isinstance(m, s.ClaimEvent)).model_dump()
    checked = {
        "step_id": UID,
        "kind": "check_partial",
        "method": "explain_back",
        "actor": "model_grader",
    }
    s.ClaimEvent.model_validate({**event, **checked})
    for over in (
        {"step_id": UID},
        {"actor": "model_grader"},
        {"kind": "check_passed"},
        {**checked, "step_id": None},
        {**checked, "actor": "captain"},
        {**checked, "kind": "declared_known"},
    ):
        with pytest.raises(ValidationError):
            s.ClaimEvent.model_validate({**event, **over})


def test_document_kind_fields() -> None:
    doc = next(m for m in models() if isinstance(m, s.Document)).model_dump()
    upload = {"kind": "upload_pdf", "source_url": None, "final_url": None, "file_name": "a.pdf"}
    s.Document.model_validate({**doc, **upload})
    for over in (
        {"final_url": None},
        {"file_name": "a.pdf"},
        {"kind": "upload_pdf"},
        {**upload, "file_name": None},
        {**upload, "source_url": "https://e.x"},
    ):
        with pytest.raises(ValidationError):
            s.Document.model_validate({**doc, **over})
