from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_REQUEST_BYTES = 256 * 1024
OUTPUT_CAP_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TIMEOUT_S = 120
EXTRACT_OUTPUT_CAP_BYTES = 30 * 1024 * 1024
MAX_EXTRACT_TIMEOUT_S = 300
MAX_RUNNER_EXTRACTS = 4
MAX_EXTRACT_RESPONSE_BYTES = (EXTRACT_OUTPUT_CAP_BYTES * 4) // 3 + 64 * 1024

SandboxMode = Literal["read_only", "safe", "auto"]

ErrorCode = Literal[
    "bad_request",
    "bad_snapshot",
    "mode_forbids_shell",
    "unknown_step",
    "step_exists",
    "step_sandbox_ended",
    "denylisted",
    "sandbox_failed",
    "bad_document",
    "extract_output_too_large",
    "busy",
]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    step_id: UUID


class StartStep(_Request):
    op: Literal["start_step"]
    snapshot_id: Annotated[str, Field(min_length=1, max_length=128)]
    mode: SandboxMode


class Run(_Request):
    op: Literal["run"]
    argv: Annotated[list[Annotated[str, Field(max_length=32768)]], Field(min_length=1)] | None = (
        None
    )
    shell_cmd: Annotated[str, Field(min_length=1, max_length=32768)] | None = None
    timeout_s: Annotated[int, Field(ge=1, le=MAX_TIMEOUT_S)] = 30

    @model_validator(mode="after")
    def _one_command(self) -> Run:
        if (self.argv is None) == (self.shell_cmd is None):
            raise ValueError("exactly one of argv and shell_cmd is required")
        for text in [*(self.argv or []), self.shell_cmd or ""]:
            if "\x00" in text:
                raise ValueError("NUL byte in command")
        return self


class EndStep(_Request):
    op: Literal["end_step"]


class Extract(BaseModel):
    """Run the `ahoy-extract` image on one original document (T44)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    op: Literal["extract"]
    session_id: UUID
    original_path: Annotated[str, Field(min_length=1, max_length=4096)]


Request = Annotated[StartStep | Run | EndStep | Extract, Field(discriminator="op")]


class RunResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    exit_code: int
    output: str
    truncated: bool
    timed_out: bool
    killed: bool
    duration_ms: int


class ExtractResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    exit_code: int
    stdout_b64: str
    timed_out: bool
    duration_ms: int


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: ErrorCode
    message: str


class Response(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    ok: bool
    result: RunResult | None = None
    extract: ExtractResult | None = None
    error: ErrorBody | None = None
