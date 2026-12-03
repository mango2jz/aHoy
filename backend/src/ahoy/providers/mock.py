"""A provider that replays a scripted list of turns (tests, e2e, `--provider mock`)."""

import re
from collections.abc import Iterable

from ahoy.harness.schemas import AnswerTurn, ToolTurn, TurnSchema
from ahoy.providers.base import Message, ProviderError


class MockExhaustedError(ProviderError):
    """The script has no turns left."""


class MockProvider:
    name = "mock"
    model = "mock"

    def __init__(self, turns: Iterable[ToolTurn | AnswerTurn]) -> None:
        self._turns = list(turns)
        self.calls: list[tuple[list[Message], TurnSchema]] = []

    async def next_turn(self, messages: list[Message], schema: TurnSchema) -> ToolTurn | AnswerTurn:
        self.calls.append((list(messages), schema))
        if not self._turns:
            raise MockExhaustedError("mock provider script exhausted")
        turn = self._turns.pop(0)
        if schema is AnswerTurn and not isinstance(turn, AnswerTurn):
            raise ProviderError("mock script has a tool turn where an answer was forced")
        return turn


# `[[shell: <command>]]` in a steer's instruction: the mock issues that one shell call.
_SHELL_TRIGGER = re.compile(r"\[\[shell:\s*(.+?)\s*\]\]", re.DOTALL)


def demo_script(
    instruction: str = "", allow_command: str | None = None
) -> list[ToolTurn | AnswerTurn]:
    """The script each step gets under `--provider mock` (dev, e2e): look, then answer.

    An "Allow blocked…" step (`allow_command` set) issues exactly that shell command;
    otherwise, if `instruction` holds `[[shell: <command>]]`, that shell call. Either comes
    before the answer, so tests and the E2E can drive the command gate without a model.
    """
    turns: list[ToolTurn | AnswerTurn] = [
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
    return [
        *turns,
        AnswerTurn.model_validate(
            {
                "action": "answer",
                "answer": {
                    "title": "Mock answer",
                    "summary": "This answer comes from the mock provider. No model was called.",
                    "key_points": ["The mock provider is scripted.", "It listed the repo root."],
                    "code_refs": [],
                    "next_moves": [{"label": "Deeper", "instruction": "Go one level deeper."}],
                    "confidence": "low",
                },
            }
        ),
    ]
