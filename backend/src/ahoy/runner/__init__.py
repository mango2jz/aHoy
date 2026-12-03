"""`ahoy-runner`: the per-step sandbox runner (spec/sandbox.md -> Sandbox, D16).

A separate process and the only component with access to the container runtime. It
listens on a Unix socket (directory 0700, socket 0600) and drives the `docker` CLI with
argv lists only. One request per connection, one JSON object per line each way.

This module holds the wire protocol, shared by the server (`ahoy.runner.server`) and the
backend's client (`ahoy.sandbox.runner_client`).
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Largest request line the server reads (an argv or shell string, never output).
MAX_REQUEST_BYTES = 256 * 1024
# Output kept per command; the rest is drained and dropped (`truncated`).
OUTPUT_CAP_BYTES = 1024 * 1024
# Largest response line the client reads: 1 MB of output may grow ~6x as JSON escapes.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TIMEOUT_S = 120

SandboxMode = Literal["read_only", "safe", "auto"]

# Stable error codes in `{"ok": false, "error": {"code": ...}}`.
ErrorCode = Literal[
    "bad_request",  # malformed or invalid request
    "bad_snapshot",  # snapshot_id refused or not a snapshot directory
    "mode_forbids_shell",  # read_only: no container, no commands
    "unknown_step",  # run on a step that was never started (or already ended)
    "step_exists",  # start_step twice with different arguments
    "step_sandbox_ended",  # the step's container was killed (limits, timeout, 10 min)
    "denylisted",  # an argument names a denylisted path
    "sandbox_failed",  # docker or the container failed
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


Request = Annotated[StartStep | Run | EndStep, Field(discriminator="op")]


class RunResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    exit_code: int
    output: str
    truncated: bool
    timed_out: bool
    killed: bool
    duration_ms: int


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    code: ErrorCode
    message: str


class Response(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    ok: bool
    result: RunResult | None = None
    error: ErrorBody | None = None
