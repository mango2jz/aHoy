from typing import Literal, Protocol

from pydantic import BaseModel

from ahoy.harness.schemas import AnyAnswerTurn, ToolTurn, TurnSchema


class Message(BaseModel):
    """One context message. Provider-neutral roles; each provider maps them."""

    role: Literal["system", "user", "assistant"]
    text: str


class ProviderError(Exception):
    def __init__(self, message: str, *, raw: str | None = None) -> None:
        super().__init__(message)
        self.raw = raw


class Provider(Protocol):
    name: str
    model: str

    async def next_turn(
        self, messages: list[Message], schema: TurnSchema
    ) -> ToolTurn | AnyAnswerTurn: ...
