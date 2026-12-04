"""Unit tests for `ahoy-runner` that need no Docker: flags, input checks, protocol, D5.

The real-container checks are in test_sandbox.py (`-m sandbox`).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import socket
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ahoy.harness.gate import GIT_EXCLUDE_PATHSPECS, Policy, check
from ahoy.runner import MAX_REQUEST_BYTES, EndStep, Run, SandboxMode, StartStep
from ahoy.runner import server as server_mod
from ahoy.runner.docker import (
    Completed,
    Docker,
    RuntimeRefused,
    SandboxConfig,
    SandboxError,
    SnapshotRefused,
    command_for,
    denylisted_argument,
    docker_cli_env,
    exec_args,
    resolve_runtime,
    resolve_snapshot,
    run_args,
    runner_instance,
)
from ahoy.runner.server import Runner, prepare_socket_path, serve
from ahoy.sandbox.runner_client import (
    RunnerClient,
    RunnerError,
    RunnerTimeout,
    RunnerUnavailable,
)

SHA = "a" * 40
STEP = UUID("12345678-1234-5678-1234-567812345678")


def _config(root: Path) -> SandboxConfig:
    return SandboxConfig(
        docker="/usr/bin/docker", runtime="runsc", image="img:1", cache_root=root, instance="inst1"
    )


def _pairs(args: list[str]) -> list[tuple[str, str]]:
    return list(itertools.pairwise(args))


# --- runtime -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "runtime", "expected"),
    [
        ("prod", "runsc", "runsc"),
        ("dev", "runsc", "runsc"),
        ("dev", "runc", "runc"),
        ("test", None, "runc"),
        ("dev", " runc ", "runc"),
    ],
)
def test_runtime_allowed(env: str, runtime: str | None, expected: str) -> None:
    assert resolve_runtime(env, runtime) == expected


@pytest.mark.parametrize(
    ("env", "runtime"),
    [
        ("prod", "runc"),
        ("prod", None),
        ("prod", ""),
        ("prod", "  "),
        ("dev", "kata"),
        ("prod", "RUNSC"),
    ],
)
def test_runtime_refused(env: str, runtime: str | None) -> None:
    with pytest.raises(RuntimeRefused):
        resolve_runtime(env, runtime)


# --- flags -------------------------------------------------------------------------------


def test_run_args_safe_mode_flags(tmp_path: Path) -> None:
    snap = tmp_path / "7" / SHA
    args = run_args(_config(tmp_path), STEP, snap, "safe")
    pairs = _pairs(args)
    assert args[:4] == ["/usr/bin/docker", "run", "--detach", "--rm"]
    for flag in [
        ("--name", f"ahoy-step-{STEP}"),
        ("--label", "ahoy-sandbox=1"),
        ("--label", f"ahoy-step={STEP}"),
        ("--label", "ahoy-runner=inst1"),
        ("--pull", "never"),
        ("--runtime", "runsc"),
        ("--network", "none"),
        ("--user", "65534:65534"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
        ("--pids-limit", "128"),
        ("--memory", "1g"),
        ("--memory-swap", "1g"),
        ("--cpus", "1"),
        ("--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m"),  # noqa: S108
        ("--mount", f"type=bind,source={snap},target=/repo,readonly"),
        ("--env", "PATH=/usr/local/bin:/usr/bin:/bin"),
        ("--env", "HOME=/tmp"),
        ("--env", "LANG=C.UTF-8"),
        ("--workdir", "/repo"),
    ]:
        assert flag in pairs, flag
    assert "--read-only" in args
    assert args[-3:] == ["img:1", "sleep", "600"]
    assert [a for a in args if a.startswith("/work")] == []
    # Exactly three env values and no inherited ones.
    assert args.count("--env") == 3
    for forbidden in ("-e", "--env-file", "--privileged", "--cap-add", "-v", "--volume", "--pid"):
        assert forbidden not in args


def test_run_args_auto_mode_adds_work_tmpfs(tmp_path: Path) -> None:
    args = run_args(_config(tmp_path), STEP, tmp_path / "7" / SHA, "auto")
    pairs = _pairs(args)
    assert ("--tmpfs", "/work:rw,exec,nosuid,nodev,size=512m,uid=65534,gid=65534") in pairs
    assert ("--workdir", "/work") in pairs
    assert ("--mount", f"type=bind,source={tmp_path / '7' / SHA},target=/repo,readonly") in pairs


def test_run_args_refuse_read_only_and_option_separators(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="read_only"):
        run_args(_config(tmp_path), STEP, tmp_path, "read_only")
    for bad in ("a,b", "a=b"):
        with pytest.raises(SnapshotRefused):
            run_args(_config(tmp_path), STEP, tmp_path / bad, "safe")


def test_exec_args_scrub_env_and_wrap_in_timeout(tmp_path: Path) -> None:
    args = exec_args(_config(tmp_path), STEP, "safe", ["ls", "-la"], 30)
    assert args == [
        "/usr/bin/docker",
        "exec",
        "--user",
        "65534:65534",
        "--workdir",
        "/repo",
        f"ahoy-step-{STEP}",
        "env",
        "-i",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "HOME=/tmp",
        "LANG=C.UTF-8",
        "timeout",
        "--signal=KILL",
        "30",
        "ls",
        "-la",
    ]
    auto = exec_args(_config(tmp_path), STEP, "auto", ["/bin/sh", "-c", "x"], 5)
    assert auto[5] == "/work" and auto[-4:] == ["5", "/bin/sh", "-c", "x"]
    with pytest.raises(ValueError):
        exec_args(_config(tmp_path), STEP, "safe", [], 5)


def test_command_for() -> None:
    assert command_for(["git", "log"], None) == ["git", "log"]
    assert command_for(None, "ls | wc") == ["/bin/sh", "-c", "ls | wc"]
    with pytest.raises(ValueError):
        command_for(None, None)


def test_docker_cli_env_drops_everything_else() -> None:
    env = docker_cli_env(
        {"PATH": "/bin", "HOME": "/h", "DOCKER_HOST": "unix:///x", "GEMINI_API_KEY": "k", "X": "1"}
    )
    assert env == {"PATH": "/bin", "HOME": "/h", "DOCKER_HOST": "unix:///x"}


# --- snapshot ids ------------------------------------------------------------------------


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "cache"
    (root / "7" / SHA).mkdir(parents=True)
    (root / "7" / f".tmp-{SHA}-x").mkdir()
    (root / "8").mkdir()
    (root / "8" / SHA).symlink_to(root / "7" / SHA)
    (root / "9").symlink_to(root / "7")
    (root / "10").mkdir()
    (root / "10" / SHA).write_text("file")
    return root


def test_snapshot_resolves_only_real_directories(cache: Path) -> None:
    assert resolve_snapshot(cache, f"7/{SHA}") == cache / "7" / SHA


@pytest.mark.parametrize(
    "snapshot_id",
    [
        "",
        "7",
        SHA,
        f"8/{SHA}",  # symlinked snapshot
        f"9/{SHA}",  # symlinked repo directory
        f"10/{SHA}",  # a file
        f"11/{SHA}",  # missing
        f"7/.tmp-{SHA}-x",
        f"7/{SHA}/",
        f"7/{SHA}/.git",
        f"7/{'A' * 40}",
        f"07/{SHA}",
        f"0/{SHA}",
        f"/7/{SHA}",
        f"../cache/7/{SHA}",
        f"7/../7/{SHA}",
        f"7/{SHA}\n",
        f"7/{SHA[:39]}",
    ],
)
def test_snapshot_refused(cache: Path, snapshot_id: str) -> None:
    with pytest.raises(SnapshotRefused):
        resolve_snapshot(cache, snapshot_id)


# --- denylist re-check -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "shell_cmd"),
    [
        (["cat", ".env"], None),
        (["cat", "a/b/.ENV.local"], None),
        (["head", "--", "deploy/id_ed25519"], None),
        (["git", "show", "HEAD:config/dev.pem"], None),
        (["rg", "--file=secrets.key", "x"], None),
        (["grep", "-f.env", "x"], None),
        (None, "cat .env"),
        (None, "ls; cat 'deploy/id_rsa'"),
        (None, "cat $(echo x) < server.KEY"),
        (None, 'cat "unbalanced .env'),
    ],
)
def test_denylisted_arguments_refused(argv: list[str] | None, shell_cmd: str | None) -> None:
    assert denylisted_argument(argv, shell_cmd) is not None


@pytest.mark.parametrize(
    "cmd",
    [
        "git log --oneline -n 3",
        "git show HEAD",
        "git diff HEAD~1",
        "git status",
        "ls -la src",
        "rg -n TODO",
        "find . -name '*.ts'",
    ],
)
def test_gate_output_passes_the_runner_recheck(cmd: str) -> None:
    decision = check(cmd, "safe", Policy(), frozenset())
    assert decision.argv is not None, decision
    assert denylisted_argument(decision.argv, None) is None


def test_only_the_gates_exact_exclude_pathspecs_are_exempt() -> None:
    assert denylisted_argument(["git", "log", "--", *GIT_EXCLUDE_PATHSPECS], None) is None
    assert denylisted_argument(["git", "log", "--", ":(glob)**/.env*"], None) is not None
    assert denylisted_argument(["git", "log", "--", ":(exclude,icase,glob)**/.env* x"], None)


# --- protocol ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"op": "run", "step_id": str(STEP)},
        {"op": "run", "step_id": str(STEP), "argv": ["ls"], "shell_cmd": "ls"},
        {"op": "run", "step_id": str(STEP), "argv": []},
        {"op": "run", "step_id": str(STEP), "argv": ["ls"], "timeout_s": 0},
        {"op": "run", "step_id": str(STEP), "argv": ["ls"], "timeout_s": 121},
        {"op": "run", "step_id": str(STEP), "argv": ["l\x00s"]},
        {"op": "run", "step_id": "not-a-uuid", "argv": ["ls"]},
        {"op": "run", "step_id": str(STEP), "argv": ["ls"], "env": {"A": "1"}},
        {"op": "start_step", "step_id": str(STEP), "snapshot_id": "x", "mode": "yolo"},
        {"op": "extract", "step_id": str(STEP)},
    ],
)
def test_invalid_requests_are_refused(body: dict[str, object]) -> None:
    runner = Runner(FakeDocker(Path("/nonexistent")))
    resp = asyncio.run(runner.dispatch(json.dumps(body).encode()))
    assert not resp.ok and resp.error is not None and resp.error.code == "bad_request"


# --- runner logic with a fake docker -----------------------------------------------------


class FakeDocker(Docker):
    def __init__(self, root: Path) -> None:
        self.config = _config(root)
        self.started: list[tuple[UUID, Path, SandboxMode]] = []
        self.removed: list[UUID] = []
        self.execs: list[list[str]] = []
        self.next: Completed = Completed(0, b"ok\n", False, False, 5)
        self.running = True
        self.responding = True
        self.probes = 0

    async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
        self.started.append((step_id, snapshot, mode))

    async def exec(
        self, step_id: UUID, mode: SandboxMode, command: Sequence[str], timeout_s: int
    ) -> Completed:
        self.execs.append(list(command))
        return self.next

    async def is_running(self, step_id: UUID) -> bool:
        return self.running

    async def responds(self, step_id: UUID) -> bool:
        self.probes += 1
        return self.responding

    async def remove(self, step_id: UUID) -> None:
        self.removed.append(step_id)


async def _started(cache: Path, mode: SandboxMode = "safe") -> tuple[Runner, FakeDocker, UUID]:
    docker = FakeDocker(cache)
    runner = Runner(docker)
    sid = uuid4()
    await runner.start_step(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode=mode)
    )
    return runner, docker, sid


def _run(sid: UUID, **kw: object) -> Run:
    return Run.model_validate({"op": "run", "step_id": sid, **kw})


async def test_read_only_mode_never_starts_a_container(cache: Path) -> None:
    docker = FakeDocker(cache)
    resp = await Runner(docker).dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"7/{SHA}", mode="read_only")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "mode_forbids_shell"
    assert docker.started == []


async def test_bad_snapshot_never_reaches_docker(cache: Path) -> None:
    docker = FakeDocker(cache)
    resp = await Runner(docker).dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"8/{SHA}", mode="safe")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "bad_snapshot"
    assert docker.started == []


async def test_start_twice_same_args_is_fine_other_args_refused(cache: Path) -> None:
    runner, docker, sid = await _started(cache)
    await runner.start_step(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="safe")
    )
    assert len(docker.started) == 1
    resp = await runner.dispatch(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="auto")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "step_exists"


async def test_run_ok_and_denylist_never_executes(cache: Path) -> None:
    runner, docker, sid = await _started(cache)
    res = await runner.run(_run(sid, argv=["ls"]))
    assert (res.exit_code, res.output, res.killed, res.timed_out) == (0, "ok\n", False, False)
    resp = await runner.dispatch(_run(sid, shell_cmd="cat .env").model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "denylisted"
    assert docker.execs == [["ls"]]


async def test_unknown_step(cache: Path) -> None:
    resp = await Runner(FakeDocker(cache)).dispatch(
        _run(STEP, argv=["ls"]).model_dump_json().encode()
    )
    assert resp.error is not None and resp.error.code == "unknown_step"


@pytest.mark.parametrize(
    ("done", "timed_out", "killed"),
    [
        (Completed(137, b"", False, False, 2100), True, False),  # timeout --signal=KILL
        (Completed(-9, b"", False, True, 9000), True, False),  # runner's own backstop
        (Completed(137, b"", False, False, 300), False, True),  # OOM kill before the timeout
    ],
)
async def test_timeout_or_kill_ends_the_step_sandbox(
    cache: Path, done: Completed, timed_out: bool, killed: bool
) -> None:
    runner, docker, sid = await _started(cache)
    docker.next = done
    res = await runner.run(_run(sid, argv=["x"], timeout_s=2))
    assert (res.timed_out, res.killed) == (timed_out, killed)
    assert docker.removed == [sid]
    resp = await runner.dispatch(_run(sid, argv=["ls"]).model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"
    assert len(docker.execs) == 1
    resp = await runner.dispatch(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="safe")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"


async def test_command_failure_vs_container_gone(cache: Path) -> None:
    runner, docker, sid = await _started(cache)
    docker.next = Completed(1, b"no such file\n", False, False, 10)
    res = await runner.run(_run(sid, argv=["cat", "x"]))
    assert res.exit_code == 1 and not res.killed and docker.removed == []
    docker.running = False
    res = await runner.run(_run(sid, argv=["cat", "x"]))
    assert res.killed and docker.removed == [sid]


async def test_sandbox_dead_while_docker_still_says_running(cache: Path) -> None:
    """gVisor: an OOM kills the whole sandbox; `docker exec` exits 128 and inspect lags."""
    runner, docker, sid = await _started(cache, "auto")
    docker.next = Completed(1, b"", False, False, 10)
    res = await runner.run(_run(sid, argv=["grep", "x"]))
    assert not res.killed and docker.probes == 0  # an ordinary failure is not probed
    docker.next = Completed(128, b"fatal: not a git repository\n", False, False, 10)
    res = await runner.run(_run(sid, argv=["git", "log"]))
    assert not res.killed and docker.probes == 1 and docker.removed == []
    docker.responding = False
    docker.next = Completed(
        128, b'urpc method "containerManager.WaitPID" failed: EOF\n', False, False, 600
    )
    res = await runner.run(_run(sid, argv=["python3", "-c", "x"]))
    assert res.killed and not res.timed_out and docker.removed == [sid]
    resp = await runner.dispatch(_run(sid, argv=["ls"]).model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"


async def test_end_step_is_idempotent(cache: Path) -> None:
    runner, docker, sid = await _started(cache)
    await runner.end_step(EndStep(op="end_step", step_id=sid))
    await runner.end_step(EndStep(op="end_step", step_id=sid))
    await runner.end_step(EndStep(op="end_step", step_id=uuid4()))
    assert docker.removed[:2] == [sid, sid]
    for req in (
        _run(sid, argv=["ls"]),
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="safe"),
    ):
        resp = await runner.dispatch(req.model_dump_json().encode())
        assert resp.error is not None and resp.error.code == "step_sandbox_ended"
    assert len(docker.started) == 1 and runner._locks == {}


async def test_step_lifetime_kills_the_container(cache: Path) -> None:
    docker = FakeDocker(cache)
    runner = Runner(docker, lifetime_s=0.05)
    sid = uuid4()
    await runner.start_step(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="auto")
    )
    await asyncio.sleep(0.08)
    assert docker.removed == [sid]
    resp = await runner.dispatch(_run(sid, argv=["ls"]).model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"
    await asyncio.sleep(0.08)  # the dead record becomes a tombstone after another lifetime
    resp = await runner.dispatch(_run(sid, argv=["ls"]).model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"


async def test_sandbox_failure_on_start(cache: Path) -> None:
    class Failing(FakeDocker):
        async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
            raise SandboxError("docker run failed (125)")

    resp = await Runner(Failing(cache)).dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"7/{SHA}", mode="safe")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "sandbox_failed"


# --- socket server and client ------------------------------------------------------------


@pytest.fixture
def sock_dir() -> Path:
    # Short path: macOS limits Unix socket paths to 104 bytes.
    return Path(tempfile.mkdtemp(prefix="ahoy-ut-", dir="/tmp")) / "d"


async def test_server_round_trip_and_permissions(cache: Path, sock_dir: Path) -> None:
    docker = FakeDocker(cache)
    stop = asyncio.Event()
    sock = sock_dir / "r.sock"
    task = asyncio.create_task(serve(Runner(docker), sock, stop))
    try:
        for _ in range(100):
            if sock.exists():
                break
            await asyncio.sleep(0.01)
        assert stat.S_IMODE(sock_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(os.lstat(sock).st_mode) == 0o600
        client = RunnerClient(str(sock))
        sid = uuid4()
        await client.start_step(sid, f"7/{SHA}", "safe")
        res = await client.run(sid, argv=["ls"])
        assert res.output == "ok\n"
        with pytest.raises(RunnerError) as err:
            await client.run(sid, shell_cmd="cat id_rsa")
        assert err.value.code == "denylisted"
        with pytest.raises(RunnerError) as err:
            await client.start_step(uuid4(), "../../etc", "safe")
        assert err.value.code == "bad_snapshot"
        await client.end_step(sid)
        # A line over the limit is refused, not read into memory.
        reader, writer = await asyncio.open_unix_connection(str(sock))
        writer.write(b"x" * (MAX_REQUEST_BYTES + 10) + b"\n")
        await writer.drain()
        line = await reader.readline()
        assert json.loads(line)["error"]["code"] == "bad_request"
        writer.close()
    finally:
        stop.set()
        await task
    assert not sock.exists()


async def test_client_unreachable_runner(sock_dir: Path) -> None:
    client = RunnerClient(str(sock_dir / "missing.sock"))
    with pytest.raises(RunnerUnavailable) as err:
        await client.end_step(uuid4())
    assert err.value.code == "runner_unavailable"
    assert not isinstance(err.value, RunnerTimeout)


@pytest.mark.parametrize(
    "reply", [None, b'{"ok": tr\n', b'{"ok": true}\n'], ids=["closed", "malformed", "no-result"]
)
async def test_client_broken_answer_after_sending_is_runner_timeout(
    sock_dir: Path, reply: bytes | None
) -> None:
    sock_dir.mkdir(parents=True)
    path = sock_dir / "r.sock"
    received: list[bytes] = []

    async def broken(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readline())  # accepts and reads the request ...
        if reply is not None:
            writer.write(reply)
            await writer.drain()
        writer.close()  # ... then hangs up without a usable answer
        await writer.wait_closed()

    server = await asyncio.start_unix_server(broken, path=str(path))
    try:
        with pytest.raises(RunnerTimeout) as err:
            await RunnerClient(str(path)).run(uuid4(), argv=["ls"])
        assert err.value.code == "runner_timeout"
        assert received and b'"run"' in received[0]
    finally:
        server.close()
        await server.wait_closed()


async def test_client_error_reply_is_a_definite_error(sock_dir: Path) -> None:
    sock_dir.mkdir(parents=True)
    path = sock_dir / "r.sock"

    async def refuse(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readline()
        writer.write(b'{"ok": false, "error": {"code": "sandbox_failed", "message": "x"}}\n')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_unix_server(refuse, path=str(path))
    try:
        with pytest.raises(RunnerError) as err:
            await RunnerClient(str(path)).start_step(uuid4(), f"7/{SHA}", "safe")
        assert err.value.code == "sandbox_failed"
        assert not isinstance(err.value, RunnerUnavailable)
    finally:
        server.close()
        await server.wait_closed()


async def test_client_timeout_after_sending_is_runner_timeout(
    sock_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock_dir.mkdir(parents=True)
    path = sock_dir / "r.sock"
    received: list[bytes] = []

    async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readline())
        await asyncio.sleep(10)  # accepts, reads, never answers

    server = await asyncio.start_unix_server(silent, path=str(path))
    monkeypatch.setattr("ahoy.sandbox.runner_client._START_TIMEOUT_S", 0.2)
    try:
        with pytest.raises(RunnerTimeout) as err:
            await RunnerClient(str(path)).start_step(uuid4(), f"7/{SHA}", "safe")
        assert err.value.code == "runner_timeout"
        assert isinstance(err.value, RunnerUnavailable)
        assert received and b"start_step" in received[0]
    finally:
        server.close()


def test_prepare_socket_path_refuses_non_socket(sock_dir: Path) -> None:
    sock_dir.mkdir(parents=True)
    (sock_dir / "r.sock").write_text("not a socket")
    with pytest.raises(SystemExit):
        prepare_socket_path(sock_dir / "r.sock")
    os.chmod(sock_dir, 0o755)  # noqa: S103 - prepare must tighten it
    (sock_dir / "r.sock").unlink()
    prepare_socket_path(sock_dir / "r.sock")
    assert stat.S_IMODE(sock_dir.stat().st_mode) == 0o700


# --- start/end races, tombstones, instances (review round 1) -----------------------------


class SlowStart(FakeDocker):
    """docker run takes a while; `remove` really removes (tracks live containers)."""

    def __init__(self, root: Path, delay: float = 0.1) -> None:
        super().__init__(root)
        self.delay = delay
        self.live: set[UUID] = set()

    async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
        await asyncio.sleep(self.delay)
        self.started.append((step_id, snapshot, mode))
        self.live.add(step_id)

    async def remove(self, step_id: UUID) -> None:
        self.removed.append(step_id)
        self.live.discard(step_id)


async def test_end_during_start_leaves_no_live_container(cache: Path) -> None:
    docker = SlowStart(cache)
    runner = Runner(docker)
    sid = uuid4()
    start = StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="safe")

    async def end_later() -> None:
        await asyncio.sleep(0.05)
        await runner.end_step(EndStep(op="end_step", step_id=sid))

    results = await asyncio.gather(runner.dispatch(start.model_dump_json().encode()), end_later())
    resp = results[0]
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"
    assert docker.live == set()
    assert sid not in runner._steps and runner._locks == {}
    resp = await runner.dispatch(_run(sid, argv=["ls"]).model_dump_json().encode())
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"


async def test_end_before_start_refuses_the_start(cache: Path) -> None:
    docker = SlowStart(cache, delay=0)
    runner = Runner(docker)
    sid = uuid4()
    await runner.end_step(EndStep(op="end_step", step_id=sid))
    resp = await runner.dispatch(
        StartStep(op="start_step", step_id=sid, snapshot_id=f"7/{SHA}", mode="safe")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "step_sandbox_ended"
    assert docker.started == [] and docker.live == set()


async def test_tombstones_are_bounded_fifo(cache: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_mod, "_TOMBSTONES", 3)
    runner = Runner(FakeDocker(cache))
    ids = [uuid4() for _ in range(4)]
    for sid in ids:
        await runner.end_step(EndStep(op="end_step", step_id=sid))
    assert list(runner._ended) == ids[1:]


async def test_failed_start_drops_its_lock(cache: Path) -> None:
    class Failing(FakeDocker):
        async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
            raise SandboxError("docker run failed (125)")

    runner = Runner(Failing(cache))
    await runner.dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"7/{SHA}", mode="safe")
        .model_dump_json()
        .encode()
    )
    assert runner._locks == {}


def test_runner_instance(tmp_path: Path) -> None:
    a = runner_instance(tmp_path / "a.sock", None)
    assert a == runner_instance(tmp_path / "x" / ".." / "a.sock", None)
    assert a != runner_instance(tmp_path / "b.sock", None)
    assert len(a) == 12
    assert runner_instance(tmp_path / "a.sock", " e2e-1 ") == "e2e-1"
    for bad in ("a b", "x" * 65, "a/b", "a=b"):
        with pytest.raises(RuntimeRefused):
            runner_instance(tmp_path / "a.sock", bad)


async def test_startup_cleanup_filters_on_this_instance(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    class Recording(Docker):
        async def _call(self, *args: str, deadline_s: float = 60) -> Completed:
            calls.append(args)
            return Completed(0, b"abc123\n" if args[0] == "ps" else b"", False, False, 1)

    assert await Recording(_config(tmp_path), {}).remove_labelled() == 1
    assert calls[0] == (
        "ps",
        "--all",
        "--quiet",
        "--filter",
        "label=ahoy-sandbox=1",
        "--filter",
        "label=ahoy-runner=inst1",
    )
    assert calls[1] == ("rm", "--force", "abc123")


async def test_prepare_socket_path_refuses_a_live_runner(sock_dir: Path) -> None:
    sock_dir.mkdir(parents=True, mode=0o700)
    path = sock_dir / "r.sock"
    server = await asyncio.start_unix_server(lambda r, w: w.close(), path=str(path))
    try:
        with pytest.raises(SystemExit, match="another runner"):
            await asyncio.to_thread(prepare_socket_path, path)
        assert path.exists()
    finally:
        server.close()
        await server.wait_closed()
    # Closed but the file is left behind: stale, so it is removed.
    if not path.exists():
        stale = socket.socket(socket.AF_UNIX)
        stale.bind(str(path))
        stale.close()
    prepare_socket_path(path)
    assert not path.exists()


async def test_unexpected_error_after_docker_run_removes_the_container(cache: Path) -> None:
    class Broken(SlowStart):
        async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
            self.live.add(step_id)  # docker run succeeded ...
            raise RuntimeError("... then something unexpected failed")

    docker = Broken(cache, delay=0)
    runner = Runner(docker)
    resp = await runner.dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"7/{SHA}", mode="auto")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "sandbox_failed"
    assert docker.live == set() and docker.removed == [STEP]
    assert STEP not in runner._steps and runner._locks == {}


async def test_sandbox_error_on_start_also_removes_the_container(cache: Path) -> None:
    class CopyFails(SlowStart):
        async def start(self, step_id: UUID, snapshot: Path, mode: SandboxMode) -> None:
            self.live.add(step_id)
            raise SandboxError("copying the snapshot into /work failed (1)")

    docker = CopyFails(cache, delay=0)
    resp = await Runner(docker).dispatch(
        StartStep(op="start_step", step_id=STEP, snapshot_id=f"7/{SHA}", mode="auto")
        .model_dump_json()
        .encode()
    )
    assert resp.error is not None and resp.error.code == "sandbox_failed"
    assert docker.live == set()


def test_client_start_timeout_exceeds_the_runner_worst_case() -> None:
    from ahoy.runner.docker import START_WORST_CASE_S
    from ahoy.sandbox import runner_client

    assert START_WORST_CASE_S == 270
    assert runner_client._START_TIMEOUT_S >= START_WORST_CASE_S + 30
