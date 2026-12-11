from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Final, Protocol
from uuid import UUID

from ahoy.harness.gate import Decision
from ahoy.harness.schemas import CommandMode
from ahoy.runner import OUTPUT_CAP_BYTES, RunResult, SandboxMode
from ahoy.runner.docker import START_WORST_CASE_S
from ahoy.sandbox.runner_client import RunnerError, RunnerTimeout, RunnerUnavailable

log = logging.getLogger("ahoy.shell")

_ending: set[asyncio.Task[None]] = set()

SHELL_TIMEOUT_S: Final = 30
RUN_DEADLINE_S: Final = SHELL_TIMEOUT_S + 35
START_DEADLINE_S: Final = START_WORST_CASE_S + 35
END_DEADLINE_S: Final = 95

MODEL_MAX_LINES: Final = 300
MODEL_MAX_BYTES: Final = 24 * 1024
STORED_MAX_BYTES: Final = OUTPUT_CAP_BYTES

FAIL_UNAVAILABLE: Final = "shell failed: sandbox unavailable"
FAIL_ENDED: Final = "shell failed: sandbox ended for this step"
FAIL_NO_ANSWER: Final = "shell failed: the sandbox did not answer in time"
FAIL_DENYLISTED: Final = "shell failed: the command names a denylisted path"
FAIL_READ_ONLY: Final = "shell failed: Read-only mode runs no commands"
NOTE_TIMED_OUT: Final = (
    f"[command timed out after {SHELL_TIMEOUT_S} s; sandbox ended for this step]"
)
NOTE_KILLED: Final = "[command killed by sandbox limits; sandbox ended for this step]"
NOTE_STORED_CAP: Final = "[output truncated at 1 MB]"


class ShellClient(Protocol):
    async def start_step(self, step_id: UUID, snapshot_id: str, mode: SandboxMode) -> None: ...

    async def run(
        self,
        step_id: UUID,
        *,
        argv: list[str] | None = None,
        shell_cmd: str | None = None,
        timeout_s: int = SHELL_TIMEOUT_S,
    ) -> RunResult: ...

    async def end_step(self, step_id: UUID) -> None: ...


@dataclass(frozen=True)
class ShellResult:
    output: str
    exit_code: int | None
    ran: bool


def clean_text(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8").replace("\x00", "�")


def clean_args(value: Any) -> Any:
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {clean_text(str(k)): clean_args(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_args(v) for v in value]
    return value


def _cut_bytes(text: str, limit: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", "ignore")


def stored_output(result: RunResult) -> str:
    notes: list[str] = []
    if result.truncated:
        notes.append(NOTE_STORED_CAP)
    if result.timed_out:
        notes.append(NOTE_TIMED_OUT)
    elif result.killed:
        notes.append(NOTE_KILLED)
    tail = "".join(f"\n{n}" for n in notes)
    body = _cut_bytes(clean_text(result.output), STORED_MAX_BYTES - len(tail.encode()))
    return body + tail


_STATUS_NOTES: Final = (NOTE_STORED_CAP, NOTE_TIMED_OUT, NOTE_KILLED)


def _split_notes(text: str) -> tuple[str, str]:
    tail = ""
    found = True
    while found:
        found = False
        for note in _STATUS_NOTES:
            if text.endswith("\n" + note):
                text, tail = text[: -len(note) - 1], "\n" + note + tail
                found = True
    return text, tail


def model_output(text: str) -> str:
    lines = text.splitlines(keepends=True)
    total_bytes = len(text.encode("utf-8"))
    if len(lines) <= MODEL_MAX_LINES and total_bytes <= MODEL_MAX_BYTES:
        return text
    body, notes = _split_notes(text)
    body_lines = body.splitlines(keepends=True)
    marker = (
        f"\n[output truncated: {len(body_lines)} lines / {len(body.encode())} bytes in all; "
        f"the model sees at most {MODEL_MAX_LINES} lines / {MODEL_MAX_BYTES // 1024} KB]"
    )
    keep_lines = MODEL_MAX_LINES - 1 - notes.count("\n")
    head = "".join(body_lines[:keep_lines])
    head = _cut_bytes(head, MODEL_MAX_BYTES - len(marker.encode()) - len(notes.encode()))
    return head.rstrip("\n") + marker + notes


def _failure_text(exc: RunnerError) -> str:
    if isinstance(exc, RunnerTimeout):
        return FAIL_NO_ANSWER
    if isinstance(exc, RunnerUnavailable):
        return FAIL_UNAVAILABLE
    if exc.code == "step_sandbox_ended":
        return FAIL_ENDED
    if exc.code == "denylisted":
        return FAIL_DENYLISTED
    if exc.code == "mode_forbids_shell":
        return FAIL_READ_ONLY
    return f"shell failed: sandbox error ({exc.code})"


class StepSandbox:
    def __init__(
        self,
        client: ShellClient | None,
        step_id: UUID,
        snapshot_id: str,
        mode: CommandMode,
    ) -> None:
        self.client = client
        self.step_id = step_id
        self.snapshot_id = snapshot_id
        self.mode = mode
        self.started = False
        self.start_attempted = False
        self.start_failed = False
        self.dead = False
        self.ended = False

    @property
    def needs_end(self) -> bool:
        return not self.ended and (self.started or (self.start_attempted and not self.start_failed))

    async def _ensure_started(self, client: ShellClient) -> None:
        if self.started:
            return
        if self.start_failed:
            raise RunnerUnavailable("the step's sandbox did not start")
        self.start_attempted = True
        try:
            async with asyncio.timeout(START_DEADLINE_S):
                await client.start_step(self.step_id, self.snapshot_id, self.mode)
        except RunnerTimeout:
            raise
        except RunnerError:
            self.start_failed = True
            raise
        except TimeoutError:
            raise RunnerTimeout("start_step did not answer in time") from None
        self.started = True

    async def end(self) -> None:
        if not self.needs_end or self.client is None:
            return
        self.ended = True
        task = asyncio.ensure_future(self._end(self.client))
        _ending.add(task)
        task.add_done_callback(_ending.discard)
        await asyncio.shield(task)

    async def _end(self, client: ShellClient) -> None:
        try:
            async with asyncio.timeout(END_DEADLINE_S):
                await client.end_step(self.step_id)
        except RunnerError as exc:
            log.warning("step %s: end_step failed (%s)", self.step_id, exc.code)
        except Exception as exc:
            log.warning("step %s: end_step failed (%s)", self.step_id, type(exc).__name__)


async def run_shell(sandbox: StepSandbox, decision: Decision) -> ShellResult:
    if decision.kind != "run":
        raise ValueError("run_shell takes only a run decision")
    if (decision.argv is None) == (decision.shell_cmd is None):
        raise ValueError("a run decision carries exactly one of argv and shell_cmd")
    if sandbox.mode == "read_only":
        return ShellResult(output=FAIL_READ_ONLY, exit_code=None, ran=False)
    if sandbox.mode == "auto" and decision.shell_cmd is None:
        raise ValueError("Auto mode runs commands through the shell")
    client = sandbox.client
    if client is None:
        return ShellResult(output=FAIL_UNAVAILABLE, exit_code=None, ran=False)
    if sandbox.dead:
        return ShellResult(output=FAIL_ENDED, exit_code=None, ran=False)
    try:
        await sandbox._ensure_started(client)
        async with asyncio.timeout(RUN_DEADLINE_S):
            result = await client.run(
                sandbox.step_id,
                argv=decision.argv,
                shell_cmd=decision.shell_cmd,
                timeout_s=SHELL_TIMEOUT_S,
            )
    except TimeoutError:
        exc: RunnerError = RunnerTimeout("run did not answer in time")
    except RunnerError as caught:
        exc = caught
    else:
        if result.timed_out or result.killed:
            sandbox.dead = True
        return ShellResult(output=stored_output(result), exit_code=result.exit_code, ran=True)
    log.warning("step %s: shell failed (%s)", sandbox.step_id, exc.code)
    if isinstance(exc, RunnerTimeout) or exc.code == "step_sandbox_ended":
        sandbox.dead = True
    return ShellResult(output=_failure_text(exc), exit_code=None, ran=False)
