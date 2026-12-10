"""Doc-ref checks (T47): check_doc_ref, and document steps through the loop."""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.harness.events import EventBus
from ahoy.harness.loop import StepContext, run_doc_tool, run_step, run_tool, verify_refs
from ahoy.harness.schemas import (
    AnswerTurn,
    CodeRef,
    DocRef,
    KeyPoint,
    NextMove,
    Session,
    Step,
    ToolTurn,
    Waypoint,
)
from ahoy.providers.mock import MockProvider
from ahoy.sources.doc_tools import check_doc_ref, normalize_quote
from ahoy.store import repo
from conftest import SameSession
from test_doc_tools import make_doc
from test_shell import FakeClient

MakeUser = Callable[[], Awaitable[UUID]]

DOC = make_doc(
    [
        (
            "s1",
            "Intro",
            [
                "The  Quick\nBrown fox jumps.",
                "Over the lazy dog.",
                "An official ﬁnding was made.",
            ],
        ),
        ("s2", "Other", ["Second section text."]),
    ]
)


def ref(**over: Any) -> DocRef:
    base: dict[str, Any] = {
        "section_id": "s1",
        "start_par": 1,
        "end_par": 1,
        "quote": "quick brown fox",
        "note": "n",
    }
    return DocRef(**(base | over))


def test_normalize_quote() -> None:
    assert normalize_quote("  A\N{NO-BREAK SPACE} \N{LATIN SMALL LIGATURE FI} \n B ") == "a fi b"


@pytest.mark.parametrize(
    "over",
    [
        {},  # whitespace and case differ
        {"quote": "FOX JUMPS."},
        # ligature in the document, plain in the quote
        {"start_par": 3, "end_par": 3, "quote": "official finding"},
        {"start_par": 3, "end_par": 3, "quote": "official \ufb01nding"},  # ligature in both
        {"start_par": 1, "end_par": 2, "quote": "jumps. over the lazy"},  # spans two paragraphs
        {"section_id": "s2", "quote": "second section"},
    ],
)
def test_good_refs_pass(over: dict[str, Any]) -> None:
    assert check_doc_ref(DOC, ref(**over))


@pytest.mark.parametrize(
    "over",
    [
        {"quote": "a fabricated sentence"},
        {"section_id": "s9"},
        {"start_par": 0},
        {"end_par": 4},
        {"start_par": 2, "end_par": 1},
        {"start_par": 4, "end_par": 4},
        {"quote": ""},
        {"quote": "  \n "},
        {"quote": "x" * 301},  # over the 300-character limit
        {"quote": "lazy dog"},  # real text, but in paragraph 2 while the ref says 1
        {"section_id": "s2", "quote": "quick brown fox"},  # real quote, wrong section
    ],
)
def test_bad_refs_are_flagged(over: dict[str, Any]) -> None:
    assert not check_doc_ref(DOC, ref(**over))


# --- through the loop ------------------------------------------------------------------


def write_doc(store_dir: Path, session_id: UUID) -> None:
    (store_dir / str(session_id)).mkdir(parents=True)
    (store_dir / str(session_id) / "extracted.json").write_text(DOC.model_dump_json())


async def doc_step(
    db: AsyncSession, make_user: MakeUser, store_dir: Path, mode: str = "auto"
) -> tuple[Session, Step]:
    owner = await make_user()
    session, _root = await repo.create_session(
        db,
        owner_id=owner,
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        model="mock",
        source_kind="web_url",
        status="ready",
    )
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=None,
        steered_by=owner,
        wedge="explain",
        instruction="Give me an overview",
        mode=mode,  # type: ignore[arg-type]
        provider="mock",
        model="mock",
    )
    write_doc(store_dir, session.id)
    return session, step


def ctx_for(session: Session, step: Step, provider: Any, store_dir: Path, **kw: Any) -> StepContext:
    return StepContext(
        step=step,
        session=session,
        mode="auto",
        allowlist=(),
        model="mock",
        provider=provider,
        snapshot_root=store_dir / "no-snapshot",  # a document session has none
        doc_store_dir=store_dir,
        **kw,
    )


def tool(name: str, **args: Any) -> ToolTurn:
    return ToolTurn(action="tool", tool=name, args=args, why="look")  # type: ignore[arg-type]


def doc_answer(refs: list[Any]) -> AnswerTurn:
    wp = Waypoint(
        title="The fox",
        summary="A fox jumps.",
        key_points=[
            KeyPoint(text="Good.", ref_ids=[0]),
            KeyPoint(text="Made up.", ref_ids=[1]),
            KeyPoint(text="Mixed.", ref_ids=[1, 0]),
            KeyPoint(text="Opinion."),
        ],
        refs=refs,
        next_moves=[NextMove(label="More", instruction="More", target="goal")],
        confidence="high",
    )
    return AnswerTurn(action="answer", answer=wp)


async def test_document_loop_outline_read_answer(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    client = FakeClient()
    refs = [
        ref(),
        ref(quote="never written"),
        CodeRef(path="a.py", start_line=1, end_line=1, note="c"),
    ]
    provider = MockProvider(
        [tool("outline"), tool("read_section", section_id="s1"), doc_answer(refs)]
    )
    final = await run_step(
        SameSession(db).maker(),
        ctx_for(session, step, provider, tmp_path, shell=client),
        EventBus(),
    )
    assert final.kind == "waypoint" and final.waypoint is not None
    assert [r.valid for r in final.waypoint.refs] == [True, False, False]
    assert [k.basis for k in final.waypoint.key_points] == [
        "source_verified",
        "source_unverified",
        "source_verified",
        "inference",
    ]
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "tool", "waypoint"]
    assert "s1  Intro  (3 paragraphs)" in (nodes[0].tool.output if nodes[0].tool else "")
    assert "¶2 Over the lazy dog." in (nodes[1].tool.output if nodes[1].tool else "")
    assert final.mode == "read_only"  # whatever the owner's setting
    assert client.calls == []


async def test_shell_in_a_document_session_is_a_validation_error(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    client = FakeClient()
    provider = MockProvider([tool("shell", command="ls"), tool("outline"), doc_answer([ref()])])
    final = await run_step(
        SameSession(db).maker(),
        ctx_for(session, step, provider, tmp_path, shell=client),
        EventBus(),
    )
    assert final.kind == "waypoint"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "waypoint"]  # the shell call made no node
    assert nodes[0].tool is not None and nodes[0].tool.name == "outline"
    assert client.calls == []


async def test_shell_twice_ends_in_an_error_node_without_a_runner_call(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    client = FakeClient()
    provider = MockProvider([tool("shell", command="ls")] * 3)
    final = await run_step(
        SameSession(db).maker(),
        ctx_for(session, step, provider, tmp_path, shell=client),
        EventBus(),
    )
    assert final.kind == "error"
    assert client.calls == []


async def test_document_search_and_bad_args_are_tool_output(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    provider = MockProvider(
        [
            tool("search", query="LAZY"),
            tool("search", query="x", glob="*.py"),
            tool("read_section", section_id="s9"),
            doc_answer([ref()]),
        ]
    )
    await run_step(SameSession(db).maker(), ctx_for(session, step, provider, tmp_path), EventBus())
    outs = [n.tool.output for n in await repo.step_nodes(db, step.id) if n.tool]
    assert outs[0] == "s1 ¶2: Over the lazy dog."
    assert outs[1].startswith("error: invalid arguments for search")
    assert outs[2].startswith("error: no section 's9'")


def test_verify_refs_in_a_repo_session_still_flags_doc_refs(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x\n")
    wp = doc_answer([ref(), CodeRef(path="a.py", start_line=1, end_line=1, note="c")]).answer
    out = verify_refs(tmp_path, wp, "github_repo")
    assert [r.valid for r in out.refs] == [False, True]  # type: ignore[union-attr]


def test_quote_of_exactly_300_characters_passes() -> None:
    long = "w" * 300
    doc = make_doc([("s1", "A", [long])])
    assert check_doc_ref(doc, ref(quote=long))
    assert not check_doc_ref(doc, ref(quote=long + "w"))


def test_outline_with_unexpected_args_is_tool_output() -> None:
    assert run_doc_tool(DOC, "outline", {"x": 1}).startswith("error: invalid arguments")


def test_repo_session_refuses_document_tools(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run_tool(tmp_path, "outline", {})
    with pytest.raises(ValueError):
        run_tool(tmp_path, "read_section", {"section_id": "s1"})


async def test_list_dir_in_a_document_session_takes_the_repair_path(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    seen: list[str] = []

    class Spy(MockProvider):
        async def next_turn(self, messages: Any, schema: Any) -> Any:
            seen.append(messages[-1].text)
            return await super().next_turn(messages, schema)

    provider = Spy([tool("list_dir", path="."), tool("outline"), doc_answer([ref()])])
    final = await run_step(
        SameSession(db).maker(), ctx_for(session, step, provider, tmp_path), EventBus()
    )
    assert final.kind == "waypoint"
    assert "outline, read_section, search" in seen[1]  # the repair note names the tools
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["tool", "waypoint"]


async def test_missing_extracted_json_is_one_error_node(
    db: AsyncSession, make_user: MakeUser, tmp_path: Path
) -> None:
    session, step = await doc_step(db, make_user, tmp_path)
    (tmp_path / str(session.id) / "extracted.json").unlink()
    provider = MockProvider([tool("outline")])
    final = await run_step(
        SameSession(db).maker(), ctx_for(session, step, provider, tmp_path), EventBus()
    )
    assert final.kind == "error"
    nodes = await repo.step_nodes(db, step.id)
    assert [n.kind for n in nodes] == ["error"]
