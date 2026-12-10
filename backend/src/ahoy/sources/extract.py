"""Extraction (T44): run the `ahoy-extract` container through the runner, check its output.

Parsers never run in the backend: the runner starts one hardened container per
document (spec/sources.md -> Sources (D18)). This module validates the container's JSON
with Pydantic, applies the extraction limits and writes `extracted.json`. Every crash,
timeout, runner failure or invalid output is `extract_failed`.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from pydantic import ValidationError

from ahoy.config import Settings
from ahoy.runner import ExtractResult
from ahoy.sandbox.runner_client import RunnerError
from ahoy.sources.models import ExtractedDocument

log = logging.getLogger(__name__)

MIN_CHARS = 500  # fewer: too_little_text (JavaScript page, login wall, scanned PDF)
MAX_CHARS = 1_500_000  # more: too_large
MAX_PAGES = 300  # more PDF pages: too_large
EXTRACTED_NAME = "extracted.json"

ExtractReason = Literal[
    "extract_failed", "too_little_text", "too_large", "encrypted_pdf", "unsupported_type"
]
# Refusals the extractor itself may report as `{"error": ...}`.
_EXTRACTOR_REFUSALS: frozenset[str] = frozenset({"encrypted_pdf", "unsupported_type", "too_large"})


_semaphore: asyncio.Semaphore | None = None


def configure_concurrency(limit: int) -> None:
    """Set how many extractions this process runs at once (EXTRACT_CONCURRENCY).

    Call it at startup with the app's settings; otherwise the first extraction reads
    `Settings().extract_concurrency`.
    """
    global _semaphore
    if limit < 1:
        raise ValueError("extract concurrency must be at least 1")
    _semaphore = asyncio.Semaphore(limit)


def _limit() -> asyncio.Semaphore:
    if _semaphore is None:
        configure_concurrency(Settings().extract_concurrency)
    assert _semaphore is not None  # noqa: S101 - set just above
    return _semaphore


class ExtractError(Exception):
    """Extraction refused or failed; `reason` is the session's failure reason."""

    def __init__(self, reason: ExtractReason) -> None:
        super().__init__(reason)
        self.reason: ExtractReason = reason


class Extractor(Protocol):
    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult: ...


def parse_output(stdout: bytes) -> ExtractedDocument:
    """The extractor's stdout as a checked document, or ExtractError."""
    try:
        data = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ExtractError("extract_failed") from None
    if isinstance(data, dict) and set(data) == {"error"}:
        reason = data["error"]
        if isinstance(reason, str) and reason in _EXTRACTOR_REFUSALS:
            raise ExtractError(reason)  # type: ignore[arg-type]  # checked just above
        raise ExtractError("extract_failed")
    try:
        doc = ExtractedDocument.model_validate(data)
    except ValidationError:
        raise ExtractError("extract_failed") from None
    check_limits(doc)
    return doc


def check_limits(doc: ExtractedDocument) -> None:
    if doc.extractor.startswith("pypdf/") and len(doc.sections) > MAX_PAGES:
        raise ExtractError("too_large")
    if doc.char_count > MAX_CHARS:
        raise ExtractError("too_large")
    if doc.char_count < MIN_CHARS:
        raise ExtractError("too_little_text")


def serialize(doc: ExtractedDocument) -> bytes:
    """Stable bytes of `extracted.json`: fixed field order, no whitespace, UTF-8."""
    return doc.model_dump_json().encode("utf-8") + b"\n"


def write_extracted(doc: ExtractedDocument, out_dir: Path) -> Path:
    """Write `extracted.json` into `out_dir` atomically (temp file, then rename)."""
    target = out_dir / EXTRACTED_NAME
    tmp = out_dir / f".{EXTRACTED_NAME}.tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(serialize(doc))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return target


async def extract_document(
    client: Extractor, session_id: UUID, original_path: Path | str, out_dir: Path
) -> ExtractedDocument:
    """Extract `original_path` (in `${DOC_STORE_DIR}/<session_id>/`) into `out_dir`.

    Raises ExtractError with the session's failure reason.
    """
    # The wait for a slot is outside the client's own timeout (it starts in extract()).
    try:
        async with _limit():
            result = await client.extract(session_id, str(original_path))
    except RunnerError as exc:
        log.warning("extraction for session %s failed in the runner: %s", session_id, exc.code)
        raise ExtractError("extract_failed") from None
    if result.timed_out or result.exit_code != 0:
        log.warning(
            "extraction for session %s failed (exit %s, timed out %s)",
            session_id,
            result.exit_code,
            result.timed_out,
        )
        raise ExtractError("extract_failed")
    try:
        stdout = base64.b64decode(result.stdout_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ExtractError("extract_failed") from None
    doc = parse_output(stdout)
    write_extracted(doc, out_dir)
    return doc
