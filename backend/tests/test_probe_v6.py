"""T39 offline half: the v6 wire schemas and the probe CLI, without calling Gemini."""

import json
from pathlib import Path
from typing import Any, cast

import pytest
from google import genai
from google.genai import _transformers, types
from pydantic import BaseModel, ValidationError

from ahoy.config import Settings
from ahoy.harness.schemas import (
    AnswerTurn,
    CheckTarget,
    CodeRef,
    DocRef,
    FlatSourceRef,
    GradingAnswerTurn,
    IntakeTurn,
    QuizAnswerTurn,
)
from ahoy.providers import probe_v6
from ahoy.providers.gemini import WireMode
from ahoy.providers.probe_v6 import (
    PROBES,
    build_parser,
    build_probe_config,
    main,
    parse_reply,
    to_union,
    wire_schema,
)

FIXTURES = Path(__file__).parent / "fixtures" / "gemini"
MODELS: list[type[BaseModel]] = [AnswerTurn, IntakeTurn, QuizAnswerTurn, GradingAnswerTurn]
WIRES: list[WireMode] = ["union", "flat"]

CODE = {"kind": "code", "path": "cache.py", "start_line": 3, "end_line": 5, "note": "memo"}
DOC = {
    "kind": "doc",
    "section_id": "s1",
    "start_par": 1,
    "end_par": 1,
    "quote": "The cache keeps the 128 most recently used entries",
    "note": "size",
}


def _flat(ref: dict[str, Any]) -> dict[str, Any]:
    """The same ref as Gemini writes it on the flat wire (other kind's fields null)."""
    keys = ("path", "start_line", "end_line", "section_id", "start_par", "end_par", "quote")
    return dict.fromkeys(keys) | ref


def _waypoint(refs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "title": "fetch is LRU-memoised",
        "summary": "fetch() caches up to 128 results.",
        "key_points": [{"text": "LRU of 128", "ref_ids": [0, 1]}, {"text": "No expiry"}],
        "refs": refs,
        "assumptions": ["Keys are hashable"],
        "open_questions": [],
        "next_moves": [
            {
                "label": "What is LRU?",
                "instruction": "Explain LRU.",
                "target": "unknown_prerequisite",
            }
        ],
        "confidence": "high",
    }


def _sample(name: str, wire: WireMode) -> str:
    conv = _flat if wire == "flat" else (lambda r: r)
    refs = [conv(CODE), conv(DOC)]
    if name == "waypoint":
        body: dict[str, Any] = {"action": "answer", "answer": _waypoint(refs)}
    elif name == "intake":
        claims = [
            {"text": f"Claim {i}.", "kind": "core", "load_bearing": i == 0, "refs": refs[:1]}
            for i in range(6)
        ]
        body = {"action": "answer", "intake": {"title": "cache", "summary": "s", "claims": claims}}
    else:
        quiz = [
            {"id": "q1", "target": {"key_point": 0}, "question": "How big is the cache?"},
            {"id": "q2", "target": {"claim_alias": "c1"}, "question": "What does LRU evict?"},
        ]
        body = {"action": "answer", "answer": _waypoint(refs) | {"quiz": quiz}}
    return json.dumps(body)


def _walk(node: Any) -> list[dict[str, Any]]:
    if isinstance(node, list):
        return [d for v in node for d in _walk(v)]
    if isinstance(node, dict):
        return [node, *(d for v in node.values() for d in _walk(v))]
    return []


@pytest.mark.parametrize("wire", WIRES)
@pytest.mark.parametrize("model", MODELS)
def test_wire_schema_omits_harness_set_fields(model: type[BaseModel], wire: WireMode) -> None:
    for node in _walk(wire_schema(model, wire)):
        props = node.get("properties", {})
        assert not {"valid", "basis", "claim_id"} & set(props), node.get("title")


@pytest.mark.parametrize("model", MODELS)
def test_union_wire_every_const_has_enum(model: type[BaseModel]) -> None:
    consts = [n for n in _walk(wire_schema(model, "union")) if "const" in n]
    assert consts
    for node in consts:
        assert node["enum"] == [node["const"]]


def test_union_wire_requires_ref_kind() -> None:
    defs = wire_schema(AnswerTurn, "union")["$defs"]
    assert "kind" in defs["CodeRef"]["required"]
    assert "kind" in defs["DocRef"]["required"]


@pytest.mark.parametrize("model", MODELS)
def test_flat_wire_is_accepted_by_sdk_response_schema(model: type[BaseModel]) -> None:
    """The SDK's client-side `response_schema` conversion (no network) takes the flat twin."""
    config = build_probe_config(model, "flat", None)
    assert config.response_schema == types.Schema.model_validate(wire_schema(model, "flat"))
    schema = _transformers.t_schema(genai.Client(api_key="offline"), config.response_schema)
    assert isinstance(schema, types.Schema)
    assert "oneOf" not in json.dumps(wire_schema(model, "flat"))


@pytest.mark.parametrize(("ref", "cls"), [(CODE, CodeRef), (DOC, DocRef)])
def test_flat_ref_round_trip(ref: dict[str, Any], cls: type[BaseModel]) -> None:
    flat = FlatSourceRef.model_validate(_flat(ref))
    union = to_union(flat)
    assert isinstance(union, cls)
    assert union.model_dump(exclude={"valid"}) == ref
    assert FlatSourceRef.model_validate(union.model_dump(exclude={"valid"})) == flat


@pytest.mark.parametrize(
    "ref",
    [
        {"kind": "code", "path": "a.py", "start_line": 1, "note": "x"},  # no end_line
        {"kind": "doc", "section_id": "s1", "start_par": 1, "end_par": 1, "note": "x"},  # no quote
    ],
)
def test_flat_ref_missing_field_for_kind_fails(ref: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        to_union(FlatSourceRef.model_validate(ref))


def test_flat_turn_with_bad_ref_fails() -> None:
    body = json.loads(_sample("waypoint", "flat"))
    body["answer"]["refs"][1]["quote"] = None
    with pytest.raises(ValidationError):
        parse_reply(json.dumps(body), AnswerTurn, "flat")


@pytest.mark.parametrize("wire", WIRES)
@pytest.mark.parametrize("probe", PROBES, ids=lambda p: p.name)
def test_sample_replies_parse_and_pass(probe: Any, wire: WireMode) -> None:
    obj = parse_reply(_sample(probe.name, wire), probe.model, wire)
    assert isinstance(obj, probe.model)
    assert probe.check(obj) is None


def test_union_and_flat_samples_agree() -> None:
    for probe in PROBES:
        union = parse_reply(_sample(probe.name, "union"), probe.model, "union")
        flat = parse_reply(_sample(probe.name, "flat"), probe.model, "flat")
        assert union == flat


@pytest.mark.parametrize(
    "target",
    [{}, {"key_point": 0, "claim_alias": "c1"}, {"claim_alias": "c0"}, {"claim_alias": "x1"}],
)
def test_check_target_rejects(target: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CheckTarget.model_validate(target)


@pytest.mark.parametrize("target", [{"key_point": 2}, {"claim_alias": "c12"}])
def test_check_target_accepts_exactly_one(target: dict[str, Any]) -> None:
    CheckTarget.model_validate(target)


def test_cli_parser_without_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("AHOY_NO_ENV_FILE", "1")
    args = build_parser().parse_args(
        ["--probe", "--wire", "flat", "--model", "gemini-x", "--record", str(tmp_path)]
    )
    assert (args.probe, args.wire, args.model, args.record) == (True, "flat", "gemini-x", tmp_path)
    assert main([]) == 2  # no --probe: help only, no network


def test_cli_probe_without_key_exits_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """No key: exit 2 before any client exists. Independent of the environment and of
    other tests: settings are pinned keyless and building a provider fails the test."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("AHOY_NO_ENV_FILE", "1")  # keep a developer's .env key out of it
    monkeypatch.setattr(probe_v6, "Settings", lambda: Settings(_env_file=None, gemini_api_key=None))

    def no_client(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the probe must not build a Gemini client without a key")

    monkeypatch.setattr(probe_v6, "GeminiProvider", no_client)
    assert main(["--probe"]) == 2


_RECORDED = sorted(FIXTURES.glob("recorded_v6_*.json"))


@pytest.mark.skipif(not _RECORDED, reason="no recorded_v6_*.json yet (run --probe --record)")
@pytest.mark.parametrize("path", _RECORDED, ids=lambda p: p.stem)
def test_recorded_v6_fixtures_parse(path: Path) -> None:
    _, _, wire, name = path.stem.split("_", 3)
    probe = next(p for p in PROBES if p.name == name)
    response = types.GenerateContentResponse.model_validate_json(path.read_text())
    obj = parse_reply(response.text or "", probe.model, cast(WireMode, wire))
    assert probe.check(obj) is None
