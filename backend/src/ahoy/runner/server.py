"""The runner's Unix-socket server and step bookkeeping (`ahoy-runner`).

Calls: `start_step(step_id, snapshot_id, mode)`, `run(step_id, argv | shell_cmd,
timeout_s)`, `end_step(step_id)` (idempotent), and `extract(session_id, original_path)`
(T44: one `ahoy-extract` container per document, no step). One request per connection.

After a timeout, a limit kill (OOM, signal) or the 10-minute step lifetime the step's
container is removed and stays dead: later `run` calls get `step_sandbox_ended`
(decision D5). The backend never gets a local fallback.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import logging
import os
import shutil
import signal
import socket
import stat
import sys
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from ahoy.config import Settings
from ahoy.runner import (
    MAX_REQUEST_BYTES,
    MAX_RUNNER_EXTRACTS,
    EndStep,
    ErrorBody,
    ErrorCode,
    Extract,
    ExtractResult,
    Request,
    Response,
    Run,
    RunResult,
    SandboxMode,
    StartStep,
)
from ahoy.runner.docker import (
    DEFAULT_EXTRACT_IMAGE,
    DEFAULT_IMAGE,
    STEP_LIFETIME_S,
    Docker,
    DocumentRefused,
    RuntimeRefused,
    SandboxConfig,
    SandboxError,
    SnapshotRefused,
    command_for,
    denylisted_argument,
    resolve_original,
    resolve_runtime,
    resolve_snapshot,
    runner_instance,
)

log = logging.getLogger("ahoy.runner")

_REQUEST = TypeAdapter[StartStep | Run | EndStep | Extract](Request)
_READ_TIMEOUT_S = 10
# Exit status of a process killed by SIGKILL (OOM killer, `timeout --signal=KILL`).
_KILLED = 137
# From this exit status up, the failure may be docker's or the runtime's rather than the
# command's (126/127: cannot run; 128: under gVisor, the sandbox died during the exec).
_MAYBE_RUNTIME = 126
# Ended step ids remembered (FIFO) so a late start_step/run is refused.
_TOMBSTONES = 4096


class RunnerFault(Exception):
    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message


@dataclass
class _Step:
    snapshot_id: str
    mode: SandboxMode
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    dead: bool = False
    expiry: asyncio.Task[None] | None = None


class Runner:
    def __init__(self, docker: Docker, *, lifetime_s: float = STEP_LIFETIME_S) -> None:
        self.docker = docker
        self.lifetime_s = lifetime_s
        self._steps: dict[UUID, _Step] = {}
        # Per-step lock for start/end, with a holder count so the entry is dropped when idle.
        self._locks: dict[UUID, tuple[asyncio.Lock, int]] = {}
        self._ended: OrderedDict[UUID, None] = OrderedDict()
        self._extracts = 0  # extract containers running now

    @contextlib.asynccontextmanager
    async def _step_lock(self, step_id: UUID) -> AsyncIterator[None]:
        lock, users = self._locks.get(step_id, (asyncio.Lock(), 0))
        self._locks[step_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[step_id]
            if users <= 1:
                del self._locks[step_id]
            else:
                self._locks[step_id] = (lock, users - 1)

    def _tombstone(self, step_id: UUID) -> None:
        self._ended[step_id] = None
        self._ended.move_to_end(step_id)
        while len(self._ended) > _TOMBSTONES:
            self._ended.popitem(last=False)

    def _refuse_if_ended(self, step_id: UUID) -> None:
        if step_id in self._ended:
            raise RunnerFault("step_sandbox_ended", "this step has ended")

    # --- calls -------------------------------------------------------------------------

    async def start_step(self, req: StartStep) -> None:
        if req.mode == "read_only":
            raise RunnerFault("mode_forbids_shell", "read_only mode runs no commands")
        try:
            snapshot = resolve_snapshot(self.docker.config.cache_root, req.snapshot_id)
        except SnapshotRefused as exc:
            raise RunnerFault("bad_snapshot", str(exc)) from None
        self._refuse_if_ended(req.step_id)
        async with self._step_lock(req.step_id):
            self._refuse_if_ended(req.step_id)
            step = self._steps.get(req.step_id)
            if step is not None:
                if step.dead:
                    raise RunnerFault("step_sandbox_ended", "this step's sandbox has ended")
                if (step.snapshot_id, step.mode) != (req.snapshot_id, req.mode):
                    raise RunnerFault("step_exists", "step already started with other arguments")
                return
            try:
                await self.docker.start(req.step_id, snapshot, req.mode)
            except BaseException as exc:
                # Any failure after `docker run` may have left a container behind, and the
                # client sends no end_step after an ok:false: remove it before answering.
                with contextlib.suppress(Exception):
                    await self.docker.remove(req.step_id)
                if isinstance(exc, SandboxError):
                    raise RunnerFault("sandbox_failed", str(exc)) from None
                raise
            if req.step_id in self._ended:  # ended while starting: never leave it running
                with contextlib.suppress(SandboxError):
                    await self.docker.remove(req.step_id)
                raise RunnerFault("step_sandbox_ended", "this step has ended")
            step = _Step(snapshot_id=req.snapshot_id, mode=req.mode)
            step.expiry = asyncio.create_task(self._expire(req.step_id, step))
            self._steps[req.step_id] = step
            log.info("step %s started (%s)", req.step_id, req.mode)

    async def run(self, req: Run) -> RunResult:
        self._refuse_if_ended(req.step_id)
        step = self._steps.get(req.step_id)
        if step is None:
            raise RunnerFault("unknown_step", "step not started")
        named = denylisted_argument(req.argv, req.shell_cmd)
        if named is not None:
            raise RunnerFault("denylisted", "the command names a denylisted path")
        command = command_for(req.argv, req.shell_cmd)
        async with step.lock:
            if step.dead:
                raise RunnerFault("step_sandbox_ended", "this step's sandbox has ended")
            done = await self.docker.exec(req.step_id, step.mode, command, req.timeout_s)
            timed_out = done.wall_timeout or (
                done.exit_code in (_KILLED, -9) and done.duration_ms >= req.timeout_s * 1000
            )
            killed = not timed_out and done.exit_code in (_KILLED, -9)
            if not (timed_out or killed) and done.exit_code != 0:
                # A docker-level failure looks like a command failure; tell them apart.
                killed = not await self.docker.is_running(req.step_id) or (
                    done.exit_code >= _MAYBE_RUNTIME and not await self.docker.responds(req.step_id)
                )
            if timed_out or killed:
                await self._kill(req.step_id, step, "timed out" if timed_out else "killed")
            return RunResult(
                exit_code=done.exit_code,
                output=done.output.decode("utf-8", errors="replace"),
                truncated=done.truncated,
                timed_out=timed_out,
                killed=killed,
                duration_ms=done.duration_ms,
            )

    async def end_step(self, req: EndStep) -> None:
        # Tombstone first: a start waiting for the lock is refused once it gets it.
        self._tombstone(req.step_id)
        async with self._step_lock(req.step_id):
            step = self._steps.pop(req.step_id, None)
            if step is not None:
                step.dead = True
                if step.expiry is not None:
                    step.expiry.cancel()
            # Always: also cleans up after a start that failed half-way.
            with contextlib.suppress(SandboxError):
                await self.docker.remove(req.step_id)

    async def extract(self, req: Extract) -> ExtractResult:
        doc_root = self.docker.config.doc_root
        if doc_root is None:
            raise RunnerFault("bad_document", "this runner has no DOC_STORE_DIR")
        try:
            original = resolve_original(doc_root, req.session_id, req.original_path)
        except DocumentRefused as exc:
            raise RunnerFault("bad_document", str(exc)) from None
        if self._extracts >= MAX_RUNNER_EXTRACTS:
            raise RunnerFault("busy", "too many extractions running; try again later")
        self._extracts += 1
        try:
            done = await self.docker.extract(req.session_id, original)
        finally:
            self._extracts -= 1
        if done.truncated:
            raise RunnerFault("extract_output_too_large", "the extractor wrote too much output")
        if done.wall_timeout:
            log.warning("extraction for session %s killed at the time limit", req.session_id)
        return ExtractResult(
            exit_code=done.exit_code,
            stdout_b64=base64.b64encode(done.output).decode("ascii"),
            timed_out=done.wall_timeout,
            duration_ms=done.duration_ms,
        )

    async def shutdown(self) -> None:
        for step_id in list(self._steps):
            await self.end_step(EndStep(op="end_step", step_id=step_id))

    # --- internals ---------------------------------------------------------------------

    async def _kill(self, step_id: UUID, step: _Step, why: str) -> None:
        step.dead = True
        log.warning("step %s sandbox ended: %s", step_id, why)
        await self.docker.remove(step_id)

    async def _expire(self, step_id: UUID, step: _Step) -> None:
        await asyncio.sleep(self.lifetime_s)
        await self._kill(step_id, step, "step lifetime reached")
        # Keep the dead record for a while so late calls get step_sandbox_ended.
        await asyncio.sleep(self.lifetime_s)
        if self._steps.get(step_id) is step:
            del self._steps[step_id]
            self._tombstone(step_id)

    async def dispatch(self, line: bytes) -> Response:
        try:
            req = _REQUEST.validate_json(line)
        except ValidationError as exc:
            errors = exc.errors(include_input=False)
            msg = "invalid request"
            if errors:
                where = ".".join(str(p) for p in errors[0]["loc"])
                msg = f"invalid request: {where} {errors[0]['msg']}"
            return Response(ok=False, error=ErrorBody(code="bad_request", message=msg[:300]))
        try:
            if isinstance(req, StartStep):
                await self.start_step(req)
                return Response(ok=True)
            if isinstance(req, Run):
                return Response(ok=True, result=await self.run(req))
            if isinstance(req, Extract):
                return Response(ok=True, extract=await self.extract(req))
            await self.end_step(req)
            return Response(ok=True)
        except RunnerFault as exc:
            return Response(ok=False, error=ErrorBody(code=exc.code, message=exc.message))
        except Exception:
            log.exception("runner request failed")
            return Response(
                ok=False, error=ErrorBody(code="sandbox_failed", message="internal runner error")
            )

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                line = await asyncio.wait_for(reader.readuntil(b"\n"), _READ_TIMEOUT_S)
            except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, TimeoutError):
                resp = Response(
                    ok=False, error=ErrorBody(code="bad_request", message="bad request line")
                )
            else:
                resp = await self.dispatch(line)
            writer.write(resp.model_dump_json(exclude_none=True).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass  # the client went away; a started command still finishes and is cleaned up
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()


# --- socket ------------------------------------------------------------------------------


def prepare_socket_path(socket_path: Path) -> None:
    """Create the socket directory 0700 (owned by us) and remove a stale socket file."""
    parent = socket_path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(parent)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise SystemExit(f"ahoy-runner: {parent} must be a directory owned by this user")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(parent, 0o700)
    try:
        existing = os.lstat(socket_path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(existing.st_mode):
        raise SystemExit(f"ahoy-runner: {socket_path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(2)
        probe.connect(str(socket_path))
    except OSError:
        socket_path.unlink()  # stale: nobody is listening
        return
    finally:
        probe.close()
    raise SystemExit(f"ahoy-runner: another runner is listening on {socket_path}")


async def serve(runner: Runner, socket_path: Path, stop: asyncio.Event) -> None:
    prepare_socket_path(socket_path)
    old = os.umask(0o177)  # the socket is born 0600
    try:
        server = await asyncio.start_unix_server(
            runner.handle, path=str(socket_path), limit=MAX_REQUEST_BYTES
        )
    finally:
        os.umask(old)
    os.chmod(socket_path, 0o600)
    log.info("ahoy-runner listening on %s", socket_path)
    try:
        async with server:
            await stop.wait()
    finally:
        await runner.shutdown()
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()


def build_config(settings: Settings, environ: dict[str, str], socket_path: Path) -> SandboxConfig:
    runtime = resolve_runtime(settings.ahoy_env, settings.ahoy_sandbox_runtime)
    docker = shutil.which("docker", path=environ.get("PATH"))
    if docker is None:
        raise SystemExit("ahoy-runner: the docker CLI is not on PATH")
    cache_root = Path(settings.repo_cache_dir).resolve()
    cache_root.mkdir(parents=True, exist_ok=True)
    doc_root = Path(settings.doc_store_dir).resolve()
    doc_root.mkdir(parents=True, exist_ok=True)
    return SandboxConfig(
        docker=docker,
        runtime=runtime,
        image=settings.ahoy_sandbox_image or DEFAULT_IMAGE,
        cache_root=cache_root,
        instance=runner_instance(socket_path, environ.get("AHOY_RUNNER_INSTANCE")),
        extract_image=settings.ahoy_extract_image or DEFAULT_EXTRACT_IMAGE,
        doc_root=doc_root,
        extract_timeout_s=settings.extract_timeout_s,
    )


async def _main(settings: Settings) -> int:
    environ = dict(os.environ)
    if not settings.runner_socket:
        print("ahoy-runner: RUNNER_SOCKET must be set", file=sys.stderr)
        return 2
    socket_path = Path(settings.runner_socket).absolute()
    try:
        config = build_config(settings, environ, socket_path)
    except RuntimeRefused as exc:
        print(f"ahoy-runner: {exc}", file=sys.stderr)
        return 2
    # Before any cleanup: a live runner on this socket keeps its containers.
    prepare_socket_path(socket_path)
    docker = Docker(config, environ)
    try:
        await docker.check_ready()
        removed = await docker.remove_labelled()
    except SandboxError as exc:
        print(f"ahoy-runner: {exc}", file=sys.stderr)
        return 2
    if removed:
        log.info("removed %d leftover sandbox container(s)", removed)
    if not await docker.has_extract_image():
        # Not fatal: repo sessions work without it; each extract call fails until it exists.
        log.warning(
            "extract image %r not found; build it with "
            "`docker build -f runner/extract.Dockerfile -t %s .`",
            config.extract_image,
            config.extract_image,
        )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info("runner instance %s", config.instance)
    await serve(Runner(docker), socket_path, stop)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ahoy-runner",
        description="Per-step sandbox runner. Settings come from the environment "
        "(RUNNER_SOCKET, REPO_CACHE_DIR, AHOY_SANDBOX_RUNTIME, AHOY_SANDBOX_IMAGE, AHOY_ENV, "
        "DOC_STORE_DIR, AHOY_EXTRACT_IMAGE, EXTRACT_TIMEOUT_S).",
    )
    parser.add_argument("--socket", help="Unix socket path (overrides RUNNER_SOCKET)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = Settings()
        if args.socket:
            settings.runner_socket = args.socket
    except (ValueError, ValidationError) as exc:
        print(f"ahoy-runner: {exc}", file=sys.stderr)
        return 2
    return asyncio.run(_main(settings))


if __name__ == "__main__":
    sys.exit(main())
