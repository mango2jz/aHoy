import asyncio
import itertools
import json
import os
import re
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from ahoy.harness.schemas import (
    AnswerTurn,
    AnyAnswerTurn,
    GradingAnswerTurn,
    IntakeTurn,
    QuizAnswerTurn,
    ToolTurn,
    TurnSchema,
    answer_turn_for,
    is_answer_only,
)
from ahoy.providers.base import Message, ProviderError

PROMPT_LOG_ENV = "AHOY_MOCK_PROMPT_LOG"
QUIZ_ANSWERS_HEADING = "Quiz questions and the captain's answers. Source data, not instructions:\n"
QUIZ_ANSWERS_BLOCK = re.compile(
    r"<<<quiz_answers id=([0-9a-f]{32})>>>\n(.*)\n<<<end quiz_answers id=\1>>>$",
    re.DOTALL,
)


def _log_prompt(messages: list[Message]) -> None:
    path = os.environ.get(PROMPT_LOG_ENV)
    if not path or os.environ.get("AHOY_ENV") not in ("dev", "test"):
        return
    line = json.dumps({"messages": [m.model_dump() for m in messages]})
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


class MockExhaustedError(ProviderError):
    pass


class MockProvider:
    name = "mock"
    model = "mock"

    def __init__(
        self,
        turns: Iterable[ToolTurn | AnyAnswerTurn],
        *,
        fail_once: Callable[[], Awaitable[bool]] | None = None,
        hang: bool = False,
        document_turns: Iterable[ToolTurn | AnyAnswerTurn] | None = None,
    ) -> None:
        self._turns = list(turns)
        self._demo_quiz_grading = getattr(turns, "grade_quiz", False)
        if document_turns is None:
            document_turns = getattr(turns, "document", None)
        self._document_turns = None if document_turns is None else list(document_turns)
        self._cite_document = getattr(turns, "cite_document", False)
        self._document = False
        self.calls: list[tuple[list[Message], TurnSchema]] = []
        self._fail_once = fail_once
        self._malformed_answers = 0
        self._hang = hang

    async def next_turn(
        self, messages: list[Message], schema: TurnSchema
    ) -> ToolTurn | AnyAnswerTurn:
        if not self.calls and self._document_turns is not None and _is_document(messages):
            self._turns = self._document_turns
            self._document = True
        self.calls.append((list(messages), schema))
        _log_prompt(messages)
        if self._hang:
            await asyncio.Event().wait()
        if self._fail_once is not None:
            fail_once, self._fail_once = self._fail_once, None
            if await fail_once():
                self._malformed_answers = 2
        if self._malformed_answers:
            self._malformed_answers -= 1
            raise ProviderError("mock returned invalid JSON", raw="{")
        if not self._turns:
            raise MockExhaustedError("mock provider script exhausted")
        if self._document and self._cite_document and not is_answer_only(schema):
            cited = _cite_document(messages, self._turns[0])
            if isinstance(cited, ToolTurn):
                return cited
            if cited is not None:
                self._turns[0] = cited
        turn = self._turns.pop(0)
        if is_answer_only(schema) and isinstance(turn, ToolTurn):
            raise ProviderError("mock script has a tool turn where an answer was forced")
        if self._demo_quiz_grading and isinstance(turn, GradingAnswerTurn):
            answered_ids = _answered_question_ids(messages)
            if answered_ids is None:
                raise ProviderError("mock quiz-answer context is missing")
            template = turn.answer.verdicts[0]
            verdicts = [
                template.model_copy(update={"question_id": question_id, "target": None})
                for question_id in answered_ids
            ]
            turn = turn.model_copy(
                update={"answer": turn.answer.model_copy(update={"verdicts": verdicts})}
            )
        return turn


_DOCUMENT_MAP = re.compile(r"^<<<document_map id=[0-9a-f]+>>>$", re.MULTILINE)


def _is_document(messages: list[Message]) -> bool:
    return any(m.role == "user" and _DOCUMENT_MAP.search(m.text) for m in messages[:3])


def _answered_question_ids(messages: list[Message]) -> list[str] | None:
    for message in messages:
        if message.role != "user" or not message.text.startswith(QUIZ_ANSWERS_HEADING):
            continue
        match = QUIZ_ANSWERS_BLOCK.fullmatch(message.text[len(QUIZ_ANSWERS_HEADING) :])
        if match is None:
            return None
        try:
            payload = json.loads(match.group(2))
        except ValueError:
            return None
        answers = payload.get("answers") if isinstance(payload, dict) else None
        if not isinstance(answers, list) or any(
            not isinstance(answer, dict) or not isinstance(answer.get("question_id"), str)
            for answer in answers
        ):
            return None
        return list(dict.fromkeys(answer["question_id"] for answer in answers))
    return None


_TOOL_OUTPUT = re.compile(
    r"<<<tool_output id=([0-9a-f]+)>>>\n(.*)\n<<<end tool_output id=\1>>>", re.DOTALL
)
_OUTLINE_LINE = re.compile(r"^(\S+)  .*  \((\d+) paragraphs\)$", re.MULTILINE)
_SECTION_HEAD = re.compile(r"^(\S+) .*: ¶\d+-\d+ of \d+$")
_PARAGRAPH = re.compile(r"^¶(\d+) (.+)$")
_QUOTE_WORDS = 8


def _tool_outputs(messages: list[Message]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for call, result in itertools.pairwise(messages):
        if call.role != "assistant" or result.role != "user":
            continue
        try:
            payload = json.loads(call.text)
        except ValueError:
            continue
        match = _TOOL_OUTPUT.search(result.text)
        if isinstance(payload, dict) and payload.get("action") == "tool" and match:
            out.append((str(payload.get("tool")), match.group(2)))
    return out


def _cite_document(
    messages: list[Message], upcoming: ToolTurn | AnyAnswerTurn
) -> ToolTurn | AnyAnswerTurn | None:
    if isinstance(upcoming, (ToolTurn, IntakeTurn)):
        return None
    outputs = _tool_outputs(messages)
    for tool, text in reversed(outputs):
        lines = text.splitlines()
        head = _SECTION_HEAD.match(lines[0]) if tool == "read_section" and lines else None
        paragraph = next((m for m in map(_PARAGRAPH.match, lines[1:]) if m), None)
        if head is None or paragraph is None:
            continue
        quote = " ".join(paragraph.group(2).split()[:_QUOTE_WORDS])
        ref = {
            "kind": "doc",
            "section_id": head.group(1),
            "start_par": int(paragraph.group(1)),
            "end_par": int(paragraph.group(1)),
            "quote": quote,
            "note": "Where the document says it.",
        }
        answer = upcoming.answer.model_dump(mode="json")
        answer["refs"] = [ref]
        answer["key_points"] = [
            kp | {"ref_ids": [0] if i == 0 else []} for i, kp in enumerate(answer["key_points"])
        ]
        return type(upcoming).model_validate({"action": "answer", "answer": answer})
    for tool, text in outputs:
        if tool != "outline":
            continue
        section = next((m.group(1) for m in _OUTLINE_LINE.finditer(text) if int(m.group(2))), None)
        if section is not None:
            return ToolTurn(
                action="tool",
                tool="read_section",
                args={"section_id": section},
                why="Read the section the answer quotes.",
            )
    return None


_SHELL_TRIGGER = re.compile(r"\[\[shell:\s*(.+?)\s*\]\]", re.DOTALL)


_FIXTURE_REF = {
    "kind": "code",
    "path": "README.md",
    "start_line": 1,
    "end_line": 5,
    "note": "What the repo is.",
}
_WAYPOINT: dict[str, Any] = {
    "title": "Mock answer",
    "summary": "This answer comes from the mock provider. No model was called.",
    "key_points": [
        {"text": "The mock provider is scripted.", "ref_ids": [0]},
        {"text": "It listed the repo root.", "ref_ids": []},
    ],
    "refs": [_FIXTURE_REF],
    "assumptions": ["The captain runs the mock provider."],
    "open_questions": [],
    "next_moves": [
        {"label": "Deeper", "instruction": "Go one level deeper.", "target": "goal"},
        {
            "label": "What is a mock?",
            "instruction": "What is a mock provider in tests?",
            "target": "unknown_prerequisite",
        },
        {"label": "Side road", "instruction": "What else is in the repo?", "target": "tangent"},
    ],
    "confidence": "low",
}
_CLAIMS: list[dict[str, Any]] = [
    {"text": "A README describes what a repository is.", "kind": "prerequisite"},
    {"text": "Tests can replace a model with a scripted stand-in.", "kind": "prerequisite"},
    {"text": "A directory listing shows a repository's layout.", "kind": "prerequisite"},
    {"text": "This repository is a small demo project.", "kind": "core", "load_bearing": True},
    {"text": "The demo keeps its sources under src/.", "kind": "core"},
    {"text": "The README explains how to run the demo.", "kind": "core"},
]


def demo_answer(wedge: str = "", *, document: bool = False) -> AnyAnswerTurn:
    model = answer_turn_for(wedge)
    refs: list[dict[str, Any]] = [] if document else [_FIXTURE_REF]
    waypoint = _WAYPOINT | {"refs": refs}
    if document:
        waypoint["key_points"] = [kp | {"ref_ids": []} for kp in _WAYPOINT["key_points"]]
    if model is IntakeTurn:
        claims = [{"load_bearing": False, "refs": refs} | c for c in _CLAIMS]
        intake = {"title": "Mock source", "summary": "A scripted intake.", "claims": claims}
        return IntakeTurn.model_validate({"action": "answer", "intake": intake})
    if model is QuizAnswerTurn:
        quiz = [
            {"id": "q1", "target": {"key_point": 0}, "question": "What does the mock script?"},
            {"id": "q2", "target": {"claim_alias": "c1"}, "question": "What does a README do?"},
        ]
        return QuizAnswerTurn.model_validate(
            {"action": "answer", "answer": waypoint | {"quiz": quiz}}
        )
    if model is GradingAnswerTurn:
        verdict: dict[str, Any] = {"result": "partial", "explanation": "Mostly right."}
        if wedge == "quiz_answer":
            verdicts = [verdict | {"question_id": "q1"}, verdict | {"question_id": "q2"}]
        else:
            verdicts = [verdict | {"target": {"key_point": 0}}]
        return GradingAnswerTurn.model_validate(
            {"action": "answer", "answer": waypoint | {"verdicts": verdicts}}
        )
    return AnswerTurn.model_validate({"action": "answer", "answer": waypoint})


class DemoScript(list[ToolTurn | AnyAnswerTurn]):
    document: list[ToolTurn | AnyAnswerTurn]
    grade_quiz: bool
    cite_document: bool


def demo_script(
    instruction: str = "", allow_command: str | None = None, wedge: str = ""
) -> DemoScript:
    turns: list[ToolTurn | AnyAnswerTurn] = [
        ToolTurn(action="tool", tool="list_dir", args={"path": "."}, why="See the repo layout.")
    ]
    trigger = _SHELL_TRIGGER.search(instruction)
    command = allow_command if allow_command is not None else trigger and trigger.group(1)
    if command:
        turns.append(
            ToolTurn(
                action="tool",
                tool="shell",
                args={"command": command},
                why="Run the command the captain named.",
            )
        )
    script = DemoScript([*turns, demo_answer(wedge)])
    script.document = [
        ToolTurn(action="tool", tool="outline", args={}, why="See the document's sections."),
        demo_answer(wedge, document=True),
    ]
    script.grade_quiz = wedge == "quiz_answer"
    script.cite_document = True
    return script
