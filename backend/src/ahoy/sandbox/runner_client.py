"""The backend's client for `ahoy-runner` (mirrors `ahoy.runner.server`).

One request per Unix-socket connection, one JSON line each way. Every failure is a
`RunnerError` with a stable `code`; an unreachable or broken runner is
`RunnerUnavailable` (code `runner_unavailable`). There is no local fallback.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from uuid import UUID

from pydantic import ValidationError

from ahoy.runner import (
    MAX_EXTRACT_RESPONSE_BYTES,
    MAX_EXTRACT_TIMEOUT_S,
    MAX_RESPONSE_BYTES,
    EndStep,
    Extract,
    ExtractResult,
    Response,
    Run,
    RunResult,
    SandboxMode,
    StartStep,
)
from ahoy.runner.docker import REMOVE_DEADLINE_S, START_WORST_CASE_S

__all__ = [
    "ExtractResult",
    "RunResult",
    "RunnerClient",
    "RunnerError",
    "RunnerTimeout",
    "RunnerUnavailable",
    "snapshot_id_for",
]

# Slack on top of the command's own timeout (docker exec start-up, kill-after, cleanup).
_RUN_SLACK_S = 30
# Above the runner's worst case for start_step (docker run + Auto copy + cleanup rm).
_START_TIMEOUT_S = START_WORST_CASE_S + 30
_END_TIMEOUT_S = 90
# Above the runner's worst case for extract: EXTRACT_TIMEOUT_S + the rm.
_EXTRACT_TIMEOUT_S = MAX_EXTRACT_TIMEOUT_S + REMOVE_DEADLINE_S + 30


class RunnerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class RunnerUnavailable(RunnerError):
    """The request definitely failed: no runner to talk to, or a broken answer."""

    def __init__(self, message: str, code: str = "runner_unavailable") -> None:
        super().__init__(code, message)


class RunnerTimeout(RunnerUnavailable):
    """The request was sent but no usable answer came (no answer in time, the connection
    dropped, or a malformed reply): the outcome is UNKNOWN.

    The runner may have started the container (or run the command), so a caller must
    treat this like a cancelled start and still send `end_step`.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, code="runner_timeout")


def snapshot_id_for(repo_id: int, sha: str) -> str:
    """The runner's `snapshot_id` for a RepoCache entry (`<repo_id>/<sha>`)."""
    return f"{int(repo_id)}/{sha}"


class RunnerClient:
    def __init__(self, socket_path: str) -> None:
        self.socket_path = socket_path

    async def start_step(self, step_id: UUID, snapshot_id: str, mode: SandboxMode) -> None:
        req = StartStep(op="start_step", step_id=step_id, snapshot_id=snapshot_id, mode=mode)
        await self._call(req.model_dump_json(), _START_TIMEOUT_S)

    async def run(
        self,
        step_id: UUID,
        *,
        argv: Sequence[str] | None = None,
        shell_cmd: str | None = None,
        timeout_s: int = 30,
    ) -> RunResult:
        try:
            req = Run(
                op="run",
                step_id=step_id,
                argv=list(argv) if argv is not None else None,
                shell_cmd=shell_cmd,
                timeout_s=timeout_s,
            )
        except ValidationError as exc:
            raise RunnerError("bad_request", str(exc.errors()[0].get("msg", ""))) from None
        resp = await self._call(req.model_dump_json(exclude_none=True), timeout_s + _RUN_SLACK_S)
        if resp.result is None:
            raise RunnerTimeout("run answered without a result (outcome unknown)")
        return resp.result

    async def end_step(self, step_id: UUID) -> None:
        req = EndStep(op="end_step", step_id=step_id)
        await self._call(req.model_dump_json(), _END_TIMEOUT_S)

    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult:
        """Run the extract container on `original_path` (a file in the session's store
        directory). A parser crash or timeout is a result, not an error."""
        try:
            req = Extract(op="extract", session_id=session_id, original_path=original_path)
        except ValidationError as exc:
            raise RunnerError("bad_request", str(exc.errors()[0].get("msg", ""))) from None
        resp = await self._call(
            req.model_dump_json(), _EXTRACT_TIMEOUT_S, limit=MAX_EXTRACT_RESPONSE_BYTES
        )
        if resp.extract is None:
            raise RunnerTimeout("extract answered without a result (outcome unknown)")
        return resp.extract

    async def _call(
        self, line: str, timeout_s: float, *, limit: int = MAX_RESPONSE_BYTES
    ) -> Response:
        sent = False
        try:
            async with asyncio.timeout(timeout_s):
                reader, writer = await asyncio.open_unix_connection(self.socket_path, limit=limit)
                try:
                    writer.write(line.encode() + b"\n")
                    sent = True  # from here on the runner may act on it
                    await writer.drain()
                    raw = await reader.readuntil(b"\n")
                finally:
                    writer.close()
                    with contextlib.suppress(ConnectionError, OSError):
                        await writer.wait_closed()
        except TimeoutError:
            if sent:
                raise RunnerTimeout("runner did not answer in time (outcome unknown)") from None
            raise RunnerUnavailable("runner did not accept the connection in time") from None
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            if sent:  # the runner may have acted on it: the outcome is unknown
                raise RunnerTimeout(f"runner gave no answer ({type(exc).__name__})") from None
            raise RunnerUnavailable(f"runner unreachable ({type(exc).__name__})") from None
        try:
            resp = Response.model_validate_json(raw)
        except ValidationError:
            raise RunnerTimeout("runner sent a malformed response (outcome unknown)") from None
        if not resp.ok:
            if resp.error is None:
                raise RunnerUnavailable("runner failed without an error body")
            raise RunnerError(resp.error.code, resp.error.message)
        return resp
