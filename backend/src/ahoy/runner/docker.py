from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shlex
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from ahoy.harness.gate import GIT_EXCLUDE_PATHSPECS
from ahoy.runner import EXTRACT_OUTPUT_CAP_BYTES, OUTPUT_CAP_BYTES, SandboxMode
from ahoy.sandbox.paths import is_denylisted

log = logging.getLogger("ahoy.runner.docker")

SANDBOX_UID = 65534
SANDBOX_USER = f"{SANDBOX_UID}:{SANDBOX_UID}"
LABEL_SANDBOX = "ahoy-sandbox"
LABEL_STEP = "ahoy-step"
LABEL_RUNNER = "ahoy-runner"
LABEL_EXTRACT = "ahoy-extract"
STEP_LIFETIME_S = 600
EXEC_SLACK_S = 7
RUN_DEADLINE_S = 120
AUTO_COPY_DEADLINE_S = 90
REMOVE_DEADLINE_S = 60
PROBE_DEADLINE_S = 15
KILL_DRAIN_S = 5.0
START_WORST_CASE_S = RUN_DEADLINE_S + AUTO_COPY_DEADLINE_S + REMOVE_DEADLINE_S
SANDBOX_ENV: tuple[tuple[str, str], ...] = (
    ("PATH", "/usr/local/bin:/usr/bin:/bin"),
    ("HOME", "/tmp"),  # noqa: S108
    ("LANG", "C.UTF-8"),
)
RUNTIMES = ("runsc", "runc")
DEFAULT_IMAGE = "ahoy-sandbox:local"
DEFAULT_EXTRACT_IMAGE = "ahoy-extract:local"
DEFAULT_EXTRACT_TIMEOUT_S = 60.0
EXTRACT_ENV: tuple[tuple[str, str], ...] = (
    ("PATH", "/usr/local/bin:/usr/bin:/bin"),
    ("LANG", "C.UTF-8"),
)
EXTRACT_COMMAND = ("python3", "-I", "/opt/extract/main.py")
_DOC_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_SNAPSHOT_ID = re.compile(r"^([1-9][0-9]{0,19})/([0-9a-f]{40})$")
_DOCKER_CLI_ENV = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
)
_ARG_SPLIT = re.compile(r"[\\=:,!()^@{}'\"\s;|&<>$`*?\[\]]+")


class SandboxError(Exception):
    pass


class SnapshotRefused(ValueError):
    pass


class DocumentRefused(ValueError):
    pass


class RuntimeRefused(ValueError):
    pass


def resolve_runtime(ahoy_env: str, runtime: str | None) -> str:
    if runtime is None or not runtime.strip():
        if ahoy_env == "prod":
            raise RuntimeRefused("AHOY_SANDBOX_RUNTIME must be set (runsc) when AHOY_ENV=prod")
        return "runc"
    runtime = runtime.strip()
    if runtime not in RUNTIMES:
        raise RuntimeRefused(f"AHOY_SANDBOX_RUNTIME must be one of {RUNTIMES}, not {runtime!r}")
    if runtime != "runsc" and ahoy_env == "prod":
        raise RuntimeRefused("AHOY_SANDBOX_RUNTIME=runc is refused when AHOY_ENV=prod")
    return runtime


@dataclass(frozen=True)
class SandboxConfig:
    docker: str
    runtime: str
    image: str
    cache_root: Path
    instance: str = "default"
    extract_image: str = DEFAULT_EXTRACT_IMAGE
    doc_root: Path | None = None
    extract_timeout_s: float = DEFAULT_EXTRACT_TIMEOUT_S


_INSTANCE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def runner_instance(socket_path: Path, override: str | None) -> str:
    if override is not None and override.strip():
        if not _INSTANCE.fullmatch(override.strip()):
            raise RuntimeRefused("AHOY_RUNNER_INSTANCE must be 1..64 of [A-Za-z0-9_.-]")
        return override.strip()
    real = os.path.realpath(socket_path)
    return hashlib.sha256(real.encode()).hexdigest()[:12]


def docker_cli_env(environ: Mapping[str, str]) -> dict[str, str]:
    return {k: environ[k] for k in _DOCKER_CLI_ENV if k in environ}


def check_step_id(step_id: UUID) -> str:
    return str(UUID(str(step_id)))


def container_name(step_id: UUID) -> str:
    return f"ahoy-step-{check_step_id(step_id)}"


def resolve_snapshot(cache_root: Path, snapshot_id: str) -> Path:
    match = _SNAPSHOT_ID.fullmatch(snapshot_id)
    if match is None:
        raise SnapshotRefused("snapshot_id must be <repo_id>/<40 hex sha>")
    repo_part, sha_part = match.groups()
    root = cache_root
    repo_dir = root / repo_part
    snap = repo_dir / sha_part
    for path in (root, repo_dir, snap):
        try:
            st = os.lstat(path)
        except OSError:
            raise SnapshotRefused("snapshot not found") from None
        if not stat.S_ISDIR(st.st_mode):
            raise SnapshotRefused("snapshot is not a directory")
    if os.path.realpath(snap) != str(snap):
        raise SnapshotRefused("snapshot path is not canonical")
    return snap


def resolve_original(doc_root: Path, session_id: UUID, original_path: str) -> Path:
    sid = str(UUID(str(session_id)))
    path = Path(original_path)
    session_dir = doc_root / sid
    if not path.is_absolute() or path.parent != session_dir:
        raise DocumentRefused("original_path must be a file in DOC_STORE_DIR/<session_id>/")
    if not _DOC_NAME.fullmatch(path.name):
        raise DocumentRefused("original_path has a refused file name")
    for where, want_dir in ((doc_root, True), (session_dir, True), (path, False)):
        try:
            st = os.lstat(where)
        except OSError:
            raise DocumentRefused("document not found") from None
        ok = stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISREG(st.st_mode)
        if not ok:
            raise DocumentRefused("document path is not a regular file in a real directory")
    if os.path.realpath(path) != str(path):
        raise DocumentRefused("document path is not canonical")
    if "," in str(path) or "=" in str(path):
        raise DocumentRefused("document path holds a mount-option separator")
    return path


def _arg_denylisted(arg: str) -> bool:
    if arg in GIT_EXCLUDE_PATHSPECS:
        return False
    pieces = [arg, *_ARG_SPLIT.split(arg)]
    for piece in pieces:
        if piece and is_denylisted(piece):
            return True
        if piece.startswith("-") and any(is_denylisted(piece[i:]) for i in range(1, len(piece))):
            return True
    return False


def denylisted_argument(argv: Sequence[str] | None, shell_cmd: str | None) -> str | None:
    tokens: list[str] = list(argv or [])
    if shell_cmd is not None:
        tokens.append(shell_cmd)
        with contextlib.suppress(ValueError):
            tokens.extend(shlex.split(shell_cmd))
    for token in tokens:
        if _arg_denylisted(token):
            return token
    return None


def workdir(mode: SandboxMode) -> str:
    return "/work" if mode == "auto" else "/repo"


def run_args(config: SandboxConfig, step_id: UUID, snapshot: Path, mode: SandboxMode) -> list[str]:
    sid = check_step_id(step_id)
    if mode == "read_only":
        raise ValueError("read_only mode has no sandbox container")
    if "," in str(snapshot) or "=" in str(snapshot):
        raise SnapshotRefused("snapshot path holds a mount-option separator")
    args = [
        config.docker,
        "run",
        "--detach",
        "--rm",
        "--name",
        container_name(step_id),
        "--label",
        f"{LABEL_SANDBOX}=1",
        "--label",
        f"{LABEL_STEP}={sid}",
        "--label",
        f"{LABEL_RUNNER}={config.instance}",
        "--pull",
        "never",
        "--runtime",
        config.runtime,
        "--network",
        "none",
        "--user",
        SANDBOX_USER,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--pids-limit",
        "128",
        "--memory",
        "1g",
        "--memory-swap",
        "1g",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m",  # noqa: S108
        "--mount",
        f"type=bind,source={snapshot},target=/repo,readonly",
    ]
    if mode == "auto":
        args += [
            "--tmpfs",
            f"/work:rw,exec,nosuid,nodev,size=512m,uid={SANDBOX_UID},gid={SANDBOX_UID}",
        ]
    for name, value in SANDBOX_ENV:
        args += ["--env", f"{name}={value}"]
    args += ["--workdir", workdir(mode), config.image, "sleep", str(STEP_LIFETIME_S)]
    return args


def extract_args(config: SandboxConfig, name: str, session_id: UUID, original: Path) -> list[str]:
    sid = str(UUID(str(session_id)))
    if "," in str(original) or "=" in str(original):
        raise DocumentRefused("document path holds a mount-option separator")
    args = [
        config.docker,
        "run",
        "--rm",
        "--name",
        name,
        "--label",
        f"{LABEL_SANDBOX}=1",
        "--label",
        f"{LABEL_EXTRACT}={sid}",
        "--label",
        f"{LABEL_RUNNER}={config.instance}",
        "--pull",
        "never",
        "--runtime",
        config.runtime,
        "--network",
        "none",
        "--user",
        SANDBOX_USER,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--pids-limit",
        "128",
        "--memory",
        "1g",
        "--memory-swap",
        "1g",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--tmpfs",
        "/tmp:ro,nosuid,nodev,noexec,size=1m",  # noqa: S108
        "--mount",
        f"type=bind,source={original},target=/in,readonly",
    ]
    for env_name, value in EXTRACT_ENV:
        args += ["--env", f"{env_name}={value}"]
    env = [f"{env_name}={value}" for env_name, value in EXTRACT_ENV]
    args += ["--workdir", "/", "--entrypoint", "env", config.extract_image, "-i", *env]
    return [*args, *EXTRACT_COMMAND]


def exec_args(
    config: SandboxConfig,
    step_id: UUID,
    mode: SandboxMode,
    command: Sequence[str],
    timeout_s: int,
) -> list[str]:
    if not command:
        raise ValueError("empty command")
    env = [f"{name}={value}" for name, value in SANDBOX_ENV]
    return [
        config.docker,
        "exec",
        "--user",
        SANDBOX_USER,
        "--workdir",
        workdir(mode),
        container_name(step_id),
        "env",
        "-i",
        *env,
        "timeout",
        "--signal=KILL",
        str(int(timeout_s)),
        *command,
    ]


def auto_setup_command() -> list[str]:
    return ["/bin/sh", "-c", "cp -a /repo/. /work/ && chmod -R u+w /work"]


def command_for(argv: Sequence[str] | None, shell_cmd: str | None) -> list[str]:
    if argv is not None:
        return list(argv)
    if shell_cmd is None:
        raise ValueError("no command")
    return ["/bin/sh", "-c", shell_cmd]


@dataclass(frozen=True)
class Completed:
    exit_code: int
    output: bytes
    truncated: bool
    wall_timeout: bool
    duration_ms: int


async def run_capture(
    args: Sequence[str],
    env: Mapping[str, str],
    *,
    deadline_s: float,
    cap: int = OUTPUT_CAP_BYTES,
    stdout_only: bool = False,
) -> Completed:
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL if stdout_only else asyncio.subprocess.STDOUT,
        env=dict(env),
    )
    assert proc.stdout is not None  # noqa: S101
    stdout = proc.stdout
    chunks: list[bytes] = []
    kept = 0
    truncated = False

    async def pump() -> None:
        nonlocal kept, truncated
        while True:
            chunk = await stdout.read(65536)
            if not chunk:
                break
            room = cap - kept
            if room > 0:
                chunks.append(chunk[:room])
                kept += min(room, len(chunk))
            if len(chunk) > max(room, 0):
                truncated = True
                if stdout_only:
                    return
            await asyncio.sleep(0)
        await proc.wait()

    async def drain_and_reap() -> None:
        while await stdout.read(65536):
            await asyncio.sleep(0)
        await proc.wait()

    wall_timeout = False
    try:
        await asyncio.wait_for(pump(), deadline_s)
    except TimeoutError:
        wall_timeout = True
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        try:
            await asyncio.wait_for(drain_and_reap(), KILL_DRAIN_S)
        except TimeoutError:
            try:
                async with asyncio.timeout(KILL_DRAIN_S):
                    while proc.returncode is None:
                        await asyncio.sleep(0.01)
            except TimeoutError:
                log.warning("run_capture: pid %s not reaped after kill", proc.pid)
    code = proc.returncode if proc.returncode is not None else -9
    return Completed(
        exit_code=code,
        output=b"".join(chunks),
        truncated=truncated,
        wall_timeout=wall_timeout,
        duration_ms=int((time.monotonic() - start) * 1000),
    )


class Docker:
    def __init__(self, config: SandboxConfig, environ: Mapping[str, str]) -> None:
        self.config = config
        self._env = docker_cli_env(environ)

    async def _call(self, *args: str, deadline_s: float = 60) -> Completed:
        return await run_capture(
            [self.config.docker, *args], self._env, deadline_s=deadline_s, cap=64 * 1024
        )

    async def check_ready(self) -> None:
        done = await self._call("image", "inspect", "--format", "{{.Id}}", self.config.image)
        if done.exit_code != 0:
            raise SandboxError(
                f"sandbox image {self.config.image!r} not found; build it with "
                f"`docker build -t {self.config.image} runner/`"
            )

    async def has_extract_image(self) -> bool:
        image = self.config.extract_image
        done = await self._call("image", "inspect", "--format", "{{.Id}}", image)
        return done.exit_code == 0

    async def remove_labelled(self) -> int:
        done = await self._call(
            "ps",
            "--all",
            "--quiet",
            "--filter",
            f"label={LABEL_SANDBOX}=1",
            "--filter",
            f"label={LABEL_RUNNER}={self.config.instance}",
        )
        if done.exit_code != 0:
            raise SandboxError("docker ps failed")
        ids = [line for line in done.output.decode().split() if re.fullmatch(r"[0-9a-f]+", line)]
        if ids:
            await self._call("rm", "--force", *ids)
        return len(ids)

    async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
        args = run_args(self.config, step_id, snapshot, mode)
        done = await run_capture(args, self._env, deadline_s=RUN_DEADLINE_S, cap=64 * 1024)
        if done.exit_code != 0:
            raise SandboxError(f"docker run failed ({done.exit_code})")
        if mode == "auto":
            setup = exec_args(self.config, step_id, mode, auto_setup_command(), 60)
            done = await run_capture(
                setup, self._env, deadline_s=AUTO_COPY_DEADLINE_S, cap=64 * 1024
            )
            if done.exit_code != 0:
                raise SandboxError(f"copying the snapshot into /work failed ({done.exit_code})")

    async def exec(
        self, step_id: UUID, mode: SandboxMode, command: Sequence[str], timeout_s: int
    ) -> Completed:
        args = exec_args(self.config, step_id, mode, command, timeout_s)
        return await run_capture(args, self._env, deadline_s=timeout_s + EXEC_SLACK_S)

    async def is_running(self, step_id: UUID) -> bool:
        done = await self._call(
            "inspect", "--format", "{{.State.Running}}", container_name(step_id), deadline_s=30
        )
        return done.exit_code == 0 and done.output.strip() == b"true"

    async def responds(self, step_id: UUID) -> bool:
        done = await self._call(
            "exec",
            "--user",
            SANDBOX_USER,
            container_name(step_id),
            "true",
            deadline_s=PROBE_DEADLINE_S,
        )
        return done.exit_code == 0

    async def extract(self, session_id: UUID, original: Path) -> Completed:
        name = f"ahoy-extract-{uuid4()}"
        args = extract_args(self.config, name, session_id, original)
        try:
            return await run_capture(
                args,
                self._env,
                deadline_s=self.config.extract_timeout_s,
                cap=EXTRACT_OUTPUT_CAP_BYTES,
                stdout_only=True,
            )
        finally:
            with contextlib.suppress(Exception):
                await asyncio.shield(
                    self._call("rm", "--force", name, deadline_s=REMOVE_DEADLINE_S)
                )

    async def remove(self, step_id: UUID) -> None:
        await self._call("rm", "--force", container_name(step_id), deadline_s=REMOVE_DEADLINE_S)
