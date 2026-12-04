"""The `docker` CLI driver: flag construction, input checks and subprocess calls.

Every docker call is an argv list run with `asyncio.create_subprocess_exec` (never a
shell string) and a scrubbed environment, so nothing of the runner's own environment
(which may hold backend secrets) reaches the CLI. Containers never inherit host env
anyway: `docker run` passes only the `--env` values listed here.

The flag builders are pure functions, so the unit tests check them without Docker.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import shlex
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ahoy.harness.gate import GIT_EXCLUDE_PATHSPECS
from ahoy.runner import OUTPUT_CAP_BYTES, SandboxMode
from ahoy.sandbox.paths import is_denylisted

SANDBOX_UID = 65534
SANDBOX_USER = f"{SANDBOX_UID}:{SANDBOX_UID}"
LABEL_SANDBOX = "ahoy-sandbox"
LABEL_STEP = "ahoy-step"
# Which runner owns a container, so two runners on one host never clean up each other's.
LABEL_RUNNER = "ahoy-runner"
STEP_LIFETIME_S = 600  # the whole step: the container is killed after 10 minutes
# Slack on top of a command's timeout before the runner's own backstop kills `docker exec`.
EXEC_SLACK_S = 7
# Deadlines of the docker calls in `Docker.start`; the client's start timeout derives from them.
RUN_DEADLINE_S = 120  # docker run
AUTO_COPY_DEADLINE_S = 90  # Auto mode: copy /repo into /work
REMOVE_DEADLINE_S = 60  # docker rm --force (also on a failed start)
PROBE_DEADLINE_S = 15  # docker exec `true`: is the sandbox still answering?
START_WORST_CASE_S = RUN_DEADLINE_S + AUTO_COPY_DEADLINE_S + REMOVE_DEADLINE_S
# The only environment a command sees (spec: PATH, HOME=/tmp, LANG=C.UTF-8).
SANDBOX_ENV: tuple[tuple[str, str], ...] = (
    ("PATH", "/usr/local/bin:/usr/bin:/bin"),
    ("HOME", "/tmp"),  # noqa: S108 - the container's own tmpfs
    ("LANG", "C.UTF-8"),
)
RUNTIMES = ("runsc", "runc")
DEFAULT_IMAGE = "ahoy-sandbox:local"

# RepoCache layout: `${REPO_CACHE_DIR}/<repo_id>/<sha>/` (github/repo_cache.py).
_SNAPSHOT_ID = re.compile(r"^([1-9][0-9]{0,19})/([0-9a-f]{40})$")
# Environment the docker CLI itself may see (it needs HOME for ~/.docker contexts).
_DOCKER_CLI_ENV = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
)
# Splits a token into the name-like pieces the denylist is matched against.
_ARG_SPLIT = re.compile(r"[\\=:,!()^@{}'\"\s;|&<>$`*?\[\]]+")


class SandboxError(Exception):
    """A docker call failed. The message is safe to return to the backend."""


class SnapshotRefused(ValueError):
    """`snapshot_id` is malformed or is not a snapshot directory under the cache root."""


class RuntimeRefused(ValueError):
    """The configured container runtime is not allowed in this environment."""


# --- configuration -----------------------------------------------------------------------


def resolve_runtime(ahoy_env: str, runtime: str | None) -> str:
    """The container runtime: `runsc` or `runc`; prod requires `runsc` explicitly."""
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
    docker: str  # absolute path of the docker CLI
    runtime: str
    image: str
    cache_root: Path  # absolute and resolved; the same path on the Docker host
    instance: str = "default"  # value of the ahoy-runner label on this runner's containers


_INSTANCE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def runner_instance(socket_path: Path, override: str | None) -> str:
    """This runner's `ahoy-runner` label: a short hash of its socket's realpath.

    AHOY_RUNNER_INSTANCE overrides it (must be 1..64 of `[A-Za-z0-9_.-]`).
    """
    if override is not None and override.strip():
        if not _INSTANCE.fullmatch(override.strip()):
            raise RuntimeRefused("AHOY_RUNNER_INSTANCE must be 1..64 of [A-Za-z0-9_.-]")
        return override.strip()
    real = os.path.realpath(socket_path)
    return hashlib.sha256(real.encode()).hexdigest()[:12]


def docker_cli_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The docker CLI's environment: only what it needs to find the daemon."""
    return {k: environ[k] for k in _DOCKER_CLI_ENV if k in environ}


# --- input checks ------------------------------------------------------------------------


def check_step_id(step_id: UUID) -> str:
    """Canonical text of a step id (safe in a container name and a label)."""
    return str(UUID(str(step_id)))


def container_name(step_id: UUID) -> str:
    return f"ahoy-step-{check_step_id(step_id)}"


def resolve_snapshot(cache_root: Path, snapshot_id: str) -> Path:
    """The snapshot directory for `snapshot_id` (`<repo_id>/<sha>`), or SnapshotRefused.

    Both levels must be real directories (never a symlink) directly under the cache
    root, so the bind mount can only ever be one snapshot: never the cache root, a
    temp or eviction directory, or anything outside the cache.
    """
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


def _arg_denylisted(arg: str) -> bool:
    if arg in GIT_EXCLUDE_PATHSPECS:
        return False  # the gate's own exclude pathspecs hide those names
    pieces = [arg, *_ARG_SPLIT.split(arg)]
    for piece in pieces:
        if piece and is_denylisted(piece):
            return True
        # A value glued to a short flag: `-f.env`.
        if piece.startswith("-") and any(is_denylisted(piece[i:]) for i in range(1, len(piece))):
            return True
    return False


def denylisted_argument(argv: Sequence[str] | None, shell_cmd: str | None) -> str | None:
    """The first argument that names a denylisted path, or None.

    A second line behind the gate: argv elements are checked whole and split into
    name-like pieces; a shell string is checked raw and per shlex token (best effort).
    """
    tokens: list[str] = list(argv or [])
    if shell_cmd is not None:
        tokens.append(shell_cmd)
        with contextlib.suppress(ValueError):  # unbalanced quotes: the raw string is checked
            tokens.extend(shlex.split(shell_cmd))
    for token in tokens:
        if _arg_denylisted(token):
            return token
    return None


# --- flag construction -------------------------------------------------------------------


def workdir(mode: SandboxMode) -> str:
    return "/work" if mode == "auto" else "/repo"


def run_args(config: SandboxConfig, step_id: UUID, snapshot: Path, mode: SandboxMode) -> list[str]:
    """`docker run` argv for a step container (spec/sandbox.md -> Sandbox)."""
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
        # Equal to --memory: no swap on top, so the 1 GB limit is real.
        "--memory-swap",
        "1g",
        "--cpus",
        "1",
        "--log-driver",
        "none",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m",  # noqa: S108 - the container's /tmp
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
    # The main process ends the container (and --rm removes it) after the step lifetime,
    # even if the runner is gone; the runner also kills it on its own timer.
    args += ["--workdir", workdir(mode), config.image, "sleep", str(STEP_LIFETIME_S)]
    return args


def exec_args(
    config: SandboxConfig,
    step_id: UUID,
    mode: SandboxMode,
    command: Sequence[str],
    timeout_s: int,
) -> list[str]:
    """`docker exec` argv: scrubbed env (`env -i`), then `timeout` inside the container.

    Killing the `docker exec` client alone would not stop the process, so the time
    limit is enforced inside the container.
    """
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
    """Copy `/repo` into the `/work` tmpfs and make the copy writable (Auto mode)."""
    return ["/bin/sh", "-c", "cp -a /repo/. /work/ && chmod -R u+w /work"]


def command_for(argv: Sequence[str] | None, shell_cmd: str | None) -> list[str]:
    if argv is not None:
        return list(argv)
    if shell_cmd is None:
        raise ValueError("no command")
    return ["/bin/sh", "-c", shell_cmd]


# --- subprocess calls --------------------------------------------------------------------


@dataclass(frozen=True)
class Completed:
    exit_code: int
    output: bytes
    truncated: bool
    wall_timeout: bool
    duration_ms: int


async def run_capture(
    args: Sequence[str], env: Mapping[str, str], *, deadline_s: float, cap: int = OUTPUT_CAP_BYTES
) -> Completed:
    """Run `args`; stdout+stderr merged, kept up to `cap` bytes (the rest is drained).

    Past `deadline_s` the process is killed and `wall_timeout` is set.
    """
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=dict(env),
    )
    assert proc.stdout is not None  # noqa: S101 - PIPE above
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
            await proc.wait()
    code = proc.returncode if proc.returncode is not None else -9
    return Completed(
        exit_code=code,
        output=b"".join(chunks),
        truncated=truncated,
        wall_timeout=wall_timeout,
        duration_ms=int((time.monotonic() - start) * 1000),
    )


class Docker:
    """Thin async wrapper over the docker CLI for the runner."""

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

    async def remove_labelled(self) -> int:
        """Force-remove this runner instance's leftover containers (runner startup)."""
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
        # On any failure the caller (Runner.start_step) removes the container.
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
        # In-container `timeout` acts first; this is the backstop if it does not.
        return await run_capture(args, self._env, deadline_s=timeout_s + EXEC_SLACK_S)

    async def is_running(self, step_id: UUID) -> bool:
        done = await self._call(
            "inspect", "--format", "{{.State.Running}}", container_name(step_id), deadline_s=30
        )
        return done.exit_code == 0 and done.output.strip() == b"true"

    async def responds(self, step_id: UUID) -> bool:
        """Run `true` in the step's container: does its sandbox still answer?

        Under gVisor an OOM or pids-limit kill takes down the whole sandbox, and
        `docker inspect` can report it running for a moment after; an exec cannot
        succeed in a dead sandbox, so this tells the two apart without the race.
        """
        done = await self._call(
            "exec",
            "--user",
            SANDBOX_USER,
            container_name(step_id),
            "true",
            deadline_s=PROBE_DEADLINE_S,
        )
        return done.exit_code == 0

    async def remove(self, step_id: UUID) -> None:
        """Kill and remove the step's container; a missing container is fine."""
        await self._call("rm", "--force", container_name(step_id), deadline_s=REMOVE_DEADLINE_S)
