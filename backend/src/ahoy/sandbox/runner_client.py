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

_RUN_SLACK_S = 30
_START_TIMEOUT_S = START_WORST_CASE_S + 30
_END_TIMEOUT_S = 90
_EXTRACT_TIMEOUT_S = MAX_EXTRACT_TIMEOUT_S + REMOVE_DEADLINE_S + 30


class RunnerError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class RunnerUnavailable(RunnerError):
    def __init__(self, message: str, code: str = "runner_unavailable") -> None:
        super().__init__(code, message)


class RunnerTimeout(RunnerUnavailable):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="runner_timeout")


def snapshot_id_for(repo_id: int, sha: str) -> str:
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
                    sent = True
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
            if sent:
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
