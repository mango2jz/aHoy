import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, RootModel, ValidationError

from ahoy.config import Settings
from ahoy.harness.schemas import (
    FLAT_OF,
    AnyAnswerTurn,
    AnyTurn,
    FlatTurnBase,
    ToolTurn,
    TurnConversionError,
    TurnSchema,
    from_flat,
    scrub_harness_set,
    strip_harness_set_keys,
)
from ahoy.providers.base import Message, ProviderError

WireMode = Literal["union", "flat"]
DEFAULT_WIRE: WireMode = "union"
GEMINI_TIMEOUT_S = 60


def _with_enums(node: Any) -> Any:
    if isinstance(node, list):
        return [_with_enums(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: _with_enums(v) for k, v in node.items()}
    if "const" in out and "enum" not in out:
        out["enum"] = [out["const"]]
    return out


def _require_tags(node: Any) -> Any:
    if isinstance(node, list):
        return [_require_tags(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: _require_tags(v) for k, v in node.items()}
    props = out.get("properties")
    if isinstance(props, dict):
        tags = [n for n, p in props.items() if isinstance(p, dict) and "const" in p]
        required = list(out.get("required", []))
        missing = [n for n in tags if n not in required]
        if missing:
            out["required"] = missing + required
    return out


def flat_model(schema: type[BaseModel]) -> type[BaseModel]:
    return FLAT_OF.get(schema, schema)


def wire_json_schema(schema: type[BaseModel]) -> dict[str, Any]:
    result: dict[str, Any] = _with_enums(_require_tags(schema.model_json_schema()))
    return result


def _flat_response_schema(schema: type[BaseModel]) -> types.Schema:
    raw = _with_enums(flat_model(schema).model_json_schema())

    def drop_consts(node: Any) -> Any:
        if isinstance(node, list):
            return [drop_consts(value) for value in node]
        if not isinstance(node, dict):
            return node
        return {key: drop_consts(value) for key, value in node.items() if key != "const"}

    json_schema = types.JSONSchema.model_validate(drop_consts(raw))
    return types.Schema.from_json_schema(json_schema=json_schema)


def wire_schema(schema: type[BaseModel], wire: WireMode) -> dict[str, Any]:
    if wire == "union":
        return wire_json_schema(schema)
    return _flat_response_schema(schema).model_dump(mode="json", by_alias=True, exclude_unset=True)


def build_config(
    schema: type[BaseModel], wire: WireMode, system: str | None
) -> types.GenerateContentConfig:
    if wire == "union":
        return types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=wire_json_schema(schema),
        )
    return types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_schema=_flat_response_schema(schema),
    )


def parse_wire[M: BaseModel](text: str, schema: type[M], wire: WireMode) -> M:
    if wire == "union":
        return scrub_harness_set(schema.model_validate_json(text))
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    model = flat_model(schema)
    flat = (
        model.model_validate_json(text)
        if data is None
        else model.model_validate(strip_harness_set_keys(data))
    )
    if isinstance(flat, FlatTurnBase):
        return scrub_harness_set(schema.model_validate(flat.to_turn()))
    return scrub_harness_set(from_flat(flat, schema))


def to_contents(messages: list[Message]) -> tuple[str | None, list[types.Content]]:
    system = [m.text for m in messages if m.role == "system"]
    contents = [
        types.Content(
            role="model" if m.role == "assistant" else "user", parts=[types.Part(text=m.text)]
        )
        for m in messages
        if m.role != "system"
    ]
    return ("\n\n".join(system) or None), contents


def parse_turn_text(
    text: str | None, schema: TurnSchema, wire: WireMode
) -> ToolTurn | AnyAnswerTurn:
    if not text or not text.strip():
        raise ProviderError("gemini returned no text", raw=text)
    try:
        turn = parse_wire(text, schema, wire)
    except (ValidationError, TurnConversionError) as exc:
        raise ProviderError(f"gemini output is not a valid turn: {exc}", raw=text) from exc
    result: ToolTurn | AnyAnswerTurn = turn.root if isinstance(turn, RootModel) else turn
    return result


def parse_response(
    response: types.GenerateContentResponse, schema: TurnSchema, wire: WireMode
) -> ToolTurn | AnyAnswerTurn:
    return parse_turn_text(response.text, schema, wire)


class GeminiProvider:
    name = "gemini"

    def __init__(self, settings: Settings, *, wire: WireMode = DEFAULT_WIRE) -> None:
        if settings.gemini_api_key is None or not settings.gemini_api_key.get_secret_value():
            raise ProviderError("GEMINI_API_KEY is not set")
        self._client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_S * 1000),
        )
        self.model = settings.gemini_model
        self.wire = wire
        self.last_response: types.GenerateContentResponse | None = None

    async def next_turn(
        self, messages: list[Message], schema: TurnSchema
    ) -> ToolTurn | AnyAnswerTurn:
        system, contents = to_contents(messages)
        try:
            response = await self._client.aio.models.generate_content(
                model=self.model,
                contents=contents,
                config=build_config(schema, self.wire, system),
            )
        except errors.APIError as exc:
            raise ProviderError(
                f"gemini API error {exc.code} {exc.status}: {exc.message}"
            ) from None
        except ValueError as exc:
            raise ProviderError(f"gemini request rejected: {exc}") from None
        except httpx.HTTPError as exc:
            raise ProviderError(f"gemini transport error: {type(exc).__name__}: {exc}") from None
        self.last_response = response
        return parse_response(response, schema, self.wire)


_PROBE_SYSTEM = """You are a patient senior engineer exploring a codebase. Investigate with tools
until you can answer, then answer once. Reply with one JSON turn.
Tools and their args: list_dir {path, depth}, read_file {path, start_line},
search {query, glob}, shell {command}.
A tool turn is {"action": "tool", "tool": ..., "args"/fields..., "why": ...}.
An answer turn is {"action": "answer", "answer": {waypoint}}.
Cite code only for files you actually read."""

_PROBE_MAP = "Repo map:\nmain.py (12 lines)\nutil.py (30 lines)\nREADME.md (5 lines)"
_PROBE_FILE = (
    "read_file main.py:\n1: from util import greet\n2:\n3: def main() -> None:\n"
    '4:     print(greet("captain"))\n5:\n6: if __name__ == "__main__":\n7:     main()'
)


async def _probe(wire: WireMode, record: Path | None) -> int:
    settings = Settings()
    if settings.gemini_api_key is None or not settings.gemini_api_key.get_secret_value():
        print(
            "probe: GEMINI_API_KEY is not set (.env or environment); cannot probe", file=sys.stderr
        )
        return 2
    provider = GeminiProvider(settings, wire=wire)
    print(f"probe: model={provider.model} wire={wire}")
    messages = [
        Message(role="system", text=_PROBE_SYSTEM),
        Message(
            role="user",
            text=f"{_PROBE_MAP}\n\nInstruction: What does main.py do? "
            "You have not read any file yet.",
        ),
    ]
    kinds: list[str] = []
    for label in ("first", "second"):
        try:
            turn = await provider.next_turn(messages, AnyTurn)
        except ProviderError as exc:
            print(f"probe: {label} turn failed: {exc}", file=sys.stderr)
            return 1
        if record is not None and provider.last_response is not None:
            record.mkdir(parents=True, exist_ok=True)
            out = record / f"recorded_{wire}_{turn.action}.json"
            out.write_text(provider.last_response.model_dump_json(exclude_none=True, indent=2))
        print(f"probe: {label} turn ({turn.action}): {turn.model_dump_json()}")
        kinds.append(turn.action)
        messages.append(Message(role="assistant", text=turn.model_dump_json()))
        messages.append(Message(role="user", text=f"{_PROBE_FILE}\n\nYou have enough now; answer."))
    ok = kinds == ["tool", "answer"]
    print("probe: OK" if ok else f"probe: expected tool then answer, got {kinds}")
    return 0 if ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ahoy.providers.gemini")
    parser.add_argument("--probe", action="store_true", help="call real Gemini twice")
    parser.add_argument("--wire", choices=["union", "flat"], default=DEFAULT_WIRE)
    parser.add_argument("--record", type=Path, help="save raw responses as JSON here")
    args = parser.parse_args(argv)
    if not args.probe:
        parser.print_help()
        return 2
    return asyncio.run(_probe(args.wire, args.record))


if __name__ == "__main__":
    sys.exit(main())
