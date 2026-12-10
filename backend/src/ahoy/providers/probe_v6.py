"""T39: probe the v6 wire schemas (SPEC -> spec/harness.md -> Agent step) on real Gemini.

The models are the real ones from `harness/schemas.py` (T41); the wire functions are the
Gemini provider's. Two wire modes, as for the T2 `Turn`:
- "union": the JSON Schema of the union models via `response_json_schema`, with a one-value
  `enum` next to every `const` and each ref's `kind` required.
- "flat": `SourceRef` becomes `FlatSourceRef` (`kind` + every optional field of both refs),
  sent via `response_schema`; a validated flat reply is converted back.

Run `uv run python -m ahoy.providers.probe_v6 --probe [--wire flat] [--model ID]
[--record DIR]`. It needs `GEMINI_API_KEY` (.env or environment) and never prints it.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import httpx
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from ahoy.config import Settings
from ahoy.harness.schemas import (
    FLAT_OF,
    AnswerTurn,
    CodeRef,
    DocRef,
    FlatSourceRef,
    IntakeTurn,
    QuizAnswerTurn,
    from_flat,
)
from ahoy.providers.base import Message, ProviderError
from ahoy.providers.gemini import (
    DEFAULT_WIRE,
    GeminiProvider,
    WireMode,
    build_config,
    flat_model,
    parse_wire,
    to_contents,
    wire_schema,
)

__all__ = ["flat_model", "parse_reply", "to_union", "wire_schema"]

UNION_OF: dict[type[BaseModel], type[BaseModel]] = {v: k for k, v in FLAT_OF.items()}


def to_union(flat_obj: BaseModel) -> BaseModel:
    """Convert a validated flat reply to its union model.

    A ref missing a required field for its kind (e.g. a doc ref without `quote`) raises
    `ValidationError`.
    """
    if isinstance(flat_obj, FlatSourceRef):
        target: type[BaseModel] = CodeRef if flat_obj.kind == "code" else DocRef
        return from_flat(flat_obj, target)
    union = UNION_OF.get(type(flat_obj))
    return flat_obj if union is None else from_flat(flat_obj, union)


def parse_reply(text: str, model: type[BaseModel], wire: WireMode) -> BaseModel:
    """Validate the model's JSON text as `model` (via its flat twin in flat mode)."""
    return parse_wire(text, model, wire)


# --- probes ---------------------------------------------------------------------------


def _check_waypoint(obj: BaseModel) -> str | None:
    turn = cast(AnswerTurn, obj)
    kinds = {r.kind for r in turn.answer.refs}
    if kinds != {"code", "doc"}:
        return f"expected one code ref and one doc ref, got kinds {sorted(kinds)}"
    return None


def _check_intake(obj: BaseModel) -> str | None:
    n = len(cast(IntakeTurn, obj).intake.claims)
    return None if 5 <= n <= 12 else f"expected 5-12 claims, got {n}"


def _check_quiz(obj: BaseModel) -> str | None:
    quiz = cast(QuizAnswerTurn, obj).answer.quiz
    has_kp = any(q.target.key_point is not None for q in quiz)
    has_alias = any(q.target.claim_alias is not None for q in quiz)
    if has_kp and has_alias:
        return None
    return (
        f"expected a key-point target and an alias target (key_point={has_kp}, alias={has_alias})"
    )


@dataclass(frozen=True)
class Probe:
    name: str
    model: type[BaseModel]
    prompt: str
    check: Callable[[BaseModel], str | None]


_SYSTEM = """You are a patient senior engineer explaining a source to a captain who steers you.
Reply with exactly one JSON object matching the response schema. Never invent a ref:
cite only code lines and document paragraphs shown to you, and copy quotes verbatim."""

_SOURCE = """Source map:
code: cache.py (6 lines)
doc: s1 "Design notes" (2 paragraphs)

read_file cache.py:
1: from functools import lru_cache
2:
3: @lru_cache(maxsize=128)
4: def fetch(key: str) -> bytes:
5:     return _load(key)
6:

read_section s1:
p1: The cache keeps the 128 most recently used entries and evicts the oldest first.
p2: Entries never expire by time; only memory pressure evicts them."""

_PARENT = """Parent waypoint key points:
0: fetch() is memoised with an LRU cache of 128 entries.
1: Entries never expire by time.

Captain's frame (claims on this path):
c1 [unknown]: An LRU cache evicts the least recently used entry first.
c2 [known]: A decorator wraps a function at definition time.
c3 [unsure]: lru_cache keys on the call arguments."""

PROBES: tuple[Probe, ...] = (
    Probe(
        "waypoint",
        AnswerTurn,
        f"{_SOURCE}\n\nInstruction: How does fetch() cache results? Answer as a waypoint "
        'with action "answer". Cite exactly one code ref (kind "code", cache.py) and exactly '
        'one doc ref (kind "doc", section s1, with a verbatim quote).',
        _check_waypoint,
    ),
    Probe(
        "intake",
        IntakeTurn,
        f"{_SOURCE}\n\nInstruction: Intake. List 5 to 12 candidate claims this source relies "
        "(prerequisite) or makes (core), each one declarative sentence with refs. Reply with "
        'action "answer" and an `intake` object.',
        _check_intake,
    ),
    Probe(
        "quiz",
        QuizAnswerTurn,
        f"{_SOURCE}\n\n{_PARENT}\n\nInstruction: Quiz me. Write a waypoint with 2-3 quiz "
        "questions. Each question's target sets exactly one of key_point (an index into the "
        'parent key points) or claim_alias (a frame alias like "c1"). Use at least one of '
        'each. Reply with action "answer".',
        _check_quiz,
    ),
)


def build_probe_config(
    model: type[BaseModel], wire: WireMode, system: str | None
) -> types.GenerateContentConfig:
    return build_config(model, wire, system)


async def _run_one(
    provider: GeminiProvider, probe: Probe, wire: WireMode, record: Path | None
) -> bool:
    system, contents = to_contents(
        [Message(role="system", text=_SYSTEM), Message(role="user", text=probe.prompt)]
    )
    try:
        response = await provider._client.aio.models.generate_content(
            model=provider.model,
            contents=contents,
            config=build_probe_config(probe.model, wire, system),
        )
    except errors.APIError as exc:
        print(f"probe {probe.name}: FAIL gemini API error {exc.code} {exc.status}: {exc.message}")
        return False
    except ValueError as exc:  # SDK-side schema rejection
        print(f"probe {probe.name}: FAIL request rejected: {exc}")
        return False
    except httpx.HTTPError as exc:
        print(f"probe {probe.name}: FAIL transport error: {type(exc).__name__}: {exc}")
        return False
    if record is not None:
        record.mkdir(parents=True, exist_ok=True)
        out = record / f"recorded_v6_{wire}_{probe.name}.json"
        out.write_text(response.model_dump_json(exclude_none=True, indent=2))
    text = response.text or ""
    try:
        obj = parse_reply(text, probe.model, wire)
    except ValidationError as exc:
        print(f"probe {probe.name}: FAIL invalid reply: {exc}\n  raw: {text[:2000]}")
        return False
    problem = probe.check(obj)
    if problem:
        print(f"probe {probe.name}: FAIL {problem}\n  raw: {text[:2000]}")
        return False
    print(f"probe {probe.name}: PASS {obj.model_dump_json(exclude_none=True)[:2000]}")
    return True


async def _probe(wire: WireMode, model: str | None, record: Path | None) -> int:
    settings = Settings()
    if settings.gemini_api_key is None or not settings.gemini_api_key.get_secret_value():
        print(
            "probe: GEMINI_API_KEY is not set (.env or environment); cannot probe", file=sys.stderr
        )
        return 2
    try:
        provider = GeminiProvider(settings, wire=wire)
    except ProviderError as exc:
        print(f"probe: {exc}", file=sys.stderr)
        return 2
    if model:
        provider.model = model
    print(f"probe: model={provider.model} wire={wire}")
    results = [await _run_one(provider, p, wire, record) for p in PROBES]
    ok = all(results)
    print(f"probe: {'OK' if ok else 'FAILED'} ({sum(results)}/{len(results)} passed)")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ahoy.providers.probe_v6")
    parser.add_argument("--probe", action="store_true", help="send the 3 v6 probes to Gemini")
    parser.add_argument("--wire", choices=["union", "flat"], default=DEFAULT_WIRE)
    parser.add_argument("--model", help="Gemini model id (default: GEMINI_MODEL setting)")
    parser.add_argument("--record", type=Path, help="save raw replies as recorded_v6_*.json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.probe:
        parser.print_help()
        return 2
    return asyncio.run(_probe(args.wire, args.model, args.record))


if __name__ == "__main__":
    sys.exit(main())
