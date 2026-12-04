"""Sandbox tests against a real `ahoy-runner` and Docker (spec/sandbox.md -> Tests).

Deselected by default; run with `uv run pytest tests/test_sandbox.py -m sandbox`.
They need the docker CLI and the image from `runner/Dockerfile`
(`docker build -t ahoy-sandbox:local runner/`). Missing either is a failure, not a skip,
so a CI job cannot pass by testing nothing. The runtime comes from
AHOY_SANDBOX_RUNTIME (runc locally, runsc in CI).

Each check is written so that dropping the flag it guards makes it fail: the "open"
snapshot is world-writable on the host, so only the read-only mount stops a write; the
rootfs check reads the mount table, not a permission error; capabilities are read from
/proc, not inferred from the uid.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ahoy.github.app_client import fetch_snapshot_from
from ahoy.github.mock import REPOS, fixture_bare_repos
from ahoy.harness.gate import Policy, check
from ahoy.runner import SandboxMode
from ahoy.runner.docker import DEFAULT_IMAGE
from ahoy.sandbox.paths import is_denylisted
from ahoy.sandbox.runner_client import RunnerClient, RunnerError, RunResult, snapshot_id_for

pytestmark = pytest.mark.sandbox

IMAGE = os.environ.get("AHOY_SANDBOX_IMAGE") or DEFAULT_IMAGE
RUNTIME = os.environ.get("AHOY_SANDBOX_RUNTIME") or "runc"
# Put in the runner's environment (and this process's): it must never be visible inside.
SENTINEL_NAME = "AHOY_SANDBOX_TEST_SENTINEL"
SENTINEL_VALUE = "sentinel-" + uuid4().hex
OPEN_REPO_ID = 9001
OTHER_REPO_ID = 9002
OTHER_MARKER = "OTHER-SNAPSHOT-MARKER-" + uuid4().hex[:8]


def _docker() -> str:
    path = shutil.which("docker")
    if path is None:
        pytest.fail("docker CLI not found (sandbox tests need Docker)")
    return path


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_open_snapshot(cache: Path, repo_id: int, files: dict[str, str]) -> str:
    """A small git snapshot whose every file and directory is world-writable on the host.

    So inside the sandbox only the read-only bind mount can stop a write to /repo.
    """
    work = Path(tempfile.mkdtemp(prefix="ahoy-open-"))
    try:
        _git(work, "init", "-q", "--template=", ".")
        for rel, body in files.items():
            path = work / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
            if rel.endswith(".sh"):
                path.chmod(0o755)
        _git(work, "add", "-A")
        _git(work, "commit", "-q", "-m", "fixture")
        sha = _git(work, "rev-parse", "HEAD")
        dest = cache / str(repo_id) / sha
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(work, dest, symlinks=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for dirpath, _dirnames, filenames in os.walk(dest):
        os.chmod(dirpath, 0o777)  # noqa: S103 - only the ro mount may stop writes
        for name in filenames:
            full = Path(dirpath) / name
            full.chmod(full.stat().st_mode | 0o666)
    return sha


@pytest.fixture(scope="session")
def cache_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    _docker()
    found = subprocess.run(  # noqa: S603
        [_docker(), "image", "inspect", IMAGE], capture_output=True, check=False
    )
    if found.returncode != 0:
        pytest.fail(f"sandbox image {IMAGE} missing: docker build -t {IMAGE} runner/")
    return tmp_path_factory.mktemp("repo-cache").resolve()


@pytest.fixture(scope="session")
def demo_snapshot(cache_root: Path) -> str:
    """The real fixture repo through the real snapshot code path (denylist stripped)."""
    demo = next(r for r in REPOS if r.full_name == "fixture/demo")
    bare = fixture_bare_repos()[demo.full_name]
    sha = subprocess.run(  # noqa: S603
        ["git", "--git-dir", str(bare), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dest = cache_root / str(demo.id) / sha
    asyncio.run(fetch_snapshot_from(bare.as_uri(), sha, dest, 20, None))
    return snapshot_id_for(demo.id, sha)


@pytest.fixture(scope="session")
def open_snapshot(cache_root: Path) -> str:
    sha = _make_open_snapshot(
        cache_root,
        OPEN_REPO_ID,
        {
            "README.md": "open fixture\n",
            "sub/dir/file.txt": "inside\n",
            "script.sh": "#!/bin/sh\necho script-ran-$(pwd)\n",
        },
    )
    other = _make_open_snapshot(cache_root, OTHER_REPO_ID, {OTHER_MARKER: "other\n"})
    assert other
    return snapshot_id_for(OPEN_REPO_ID, sha)


@pytest.fixture(scope="session")
def runner_socket(cache_root: Path) -> Iterator[Path]:
    # Short path: macOS limits Unix socket paths to 104 bytes.
    sock_dir = Path(tempfile.mkdtemp(prefix="ahoy-rt-", dir="/tmp")) / "run"
    sock = sock_dir / "runner.sock"
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME") or k.startswith("DOCKER_")}
    env |= {
        "AHOY_ENV": "test",
        "AHOY_NO_ENV_FILE": "1",
        "REPO_CACHE_DIR": str(cache_root),
        "RUNNER_SOCKET": str(sock),
        "AHOY_SANDBOX_RUNTIME": RUNTIME,
        "AHOY_SANDBOX_IMAGE": IMAGE,
        SENTINEL_NAME: SENTINEL_VALUE,
    }
    os.environ[SENTINEL_NAME] = SENTINEL_VALUE
    log = open(sock_dir.parent / "runner.log", "wb")  # noqa: SIM115
    proc = subprocess.Popen(
        [sys.executable, "-m", "ahoy.runner.server"], env=env, stdout=log, stderr=log
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            if proc.poll() is not None:
                log.flush()
                text = (sock_dir.parent / "runner.log").read_text(errors="replace")
                pytest.fail(f"ahoy-runner exited ({proc.returncode}):\n{text[-2000:]}")
            with contextlib.suppress(OSError):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.connect(str(sock))
                break
            if time.monotonic() > deadline:
                pytest.fail("ahoy-runner did not open its socket")
            time.sleep(0.1)
        yield sock
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(sock_dir.parent, ignore_errors=True)


@pytest.fixture
def client(runner_socket: Path) -> RunnerClient:
    return RunnerClient(str(runner_socket))


@contextlib.asynccontextmanager
async def step(client: RunnerClient, snapshot_id: str, mode: SandboxMode) -> AsyncIterator[UUID]:
    step_id = uuid4()
    await client.start_step(step_id, snapshot_id, mode)
    try:
        yield step_id
    finally:
        await client.end_step(step_id)


async def sh(client: RunnerClient, step_id: UUID, cmd: str, timeout_s: int = 30) -> RunResult:
    return await client.run(step_id, shell_cmd=cmd, timeout_s=timeout_s)


def _containers(step_id: UUID) -> list[str]:
    out = subprocess.run(  # noqa: S603
        [_docker(), "ps", "-a", "-q", "--filter", f"label=ahoy-step={step_id}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.split()


def _env_keys(output: str) -> set[str]:
    return {line.split("=", 1)[0] for line in output.splitlines() if "=" in line}


# --- socket ------------------------------------------------------------------------------


def test_socket_and_directory_are_private(runner_socket: Path) -> None:
    assert stat.S_IMODE(runner_socket.parent.stat().st_mode) == 0o700
    st = os.lstat(runner_socket)
    assert stat.S_ISSOCK(st.st_mode)
    assert stat.S_IMODE(st.st_mode) == 0o600


# --- isolation ---------------------------------------------------------------------------


async def test_no_network(client: RunnerClient, open_snapshot: str) -> None:
    probe = (
        "import socket\n"
        "names = [n for _, n in socket.if_nameindex()]\n"
        "print('ifaces', [n for n in names if n.startswith(('eth', 'veth', 'en', 'wl'))])\n"
        "try:\n"
        "    print('routes', len(open('/proc/net/route').read().splitlines()[1:]))\n"
        "except OSError: print('routes n/a')\n"
        "for host, port in (('1.1.1.1', 80), ('8.8.8.8', 53)):\n"
        "    try:\n"
        "        socket.create_connection((host, port), timeout=3).close()\n"
        "        print('CONNECTED', host)\n"
        "    except OSError as e: print('connect-failed', host, type(e).__name__)\n"
        "try:\n"
        "    socket.getaddrinfo('example.com', 80); print('RESOLVED')\n"
        "except OSError as e: print('dns-failed', type(e).__name__)\n"
    )
    async with step(client, open_snapshot, "auto") as sid:
        res = await client.run(sid, argv=["python3", "-c", probe])
        assert res.exit_code == 0, res.output
        # Only loopback (the kernel's tunnel fallback devices may exist, unconfigured):
        # no ethernet device and no route at all.
        assert "ifaces []" in res.output, res.output
        # gVisor may not expose /proc/net/route; runc always does.
        assert "routes 0" in res.output or (RUNTIME == "runsc" and "routes n/a" in res.output), (
            res.output
        )
        assert "CONNECTED" not in res.output
        assert "RESOLVED" not in res.output
        assert res.output.count("connect-failed") == 2
        assert "dns-failed" in res.output
        # curl is not in the image; if it were, it must fail too.
        curl = await sh(client, sid, "curl -sS --max-time 3 http://example.com/; echo rc=$?")
        assert "rc=0" not in curl.output


async def test_environment_is_only_path_home_lang(client: RunnerClient, open_snapshot: str) -> None:
    assert os.environ.get(SENTINEL_NAME) == SENTINEL_VALUE
    async with step(client, open_snapshot, "safe") as sid:
        res = await client.run(sid, argv=["env"])
        assert res.exit_code == 0, res.output
        env = dict(line.split("=", 1) for line in res.output.splitlines())
        assert env == {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/tmp",  # noqa: S108
            "LANG": "C.UTF-8",
        }
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(client, sid, "env")
        assert res.exit_code == 0, res.output
        # dash sets (and exports) PWD itself; nothing else may appear.
        assert _env_keys(res.output) <= {"PATH", "HOME", "LANG", "PWD"}, res.output
        assert SENTINEL_VALUE not in res.output


async def test_no_host_environment_through_proc(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(
            client,
            sid,
            "for f in /proc/[0-9]*/environ; do echo \"== $f\"; tr '\\0' '\\n' < $f; done",
        )
        assert "== /proc/1/environ" in res.output, res.output
        assert SENTINEL_VALUE not in res.output
        assert SENTINEL_NAME not in res.output
        pid1 = res.output.split("== /proc/1/environ", 1)[1].split("== ", 1)[0]
        assert _env_keys(pid1) <= {"PATH", "HOSTNAME", "HOME", "LANG"}, pid1
        assert "HOME=/tmp" in pid1


async def test_unprivileged_no_capabilities(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "safe") as sid:
        res = await client.run(sid, argv=["id", "-u"])
        assert res.output.strip() == "65534"
        for pid in ("self", "1"):
            status = await client.run(sid, argv=["cat", f"/proc/{pid}/status"])
            fields = dict(line.split(":", 1) for line in status.output.splitlines() if ":" in line)
            assert fields["Uid"].split()[0] == "65534", (pid, fields["Uid"])
            for cap in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
                assert int(fields[cap].strip(), 16) == 0, (pid, cap, fields[cap])
            assert fields["NoNewPrivs"].strip() == "1", pid


async def test_root_filesystem_read_only_and_tmp_noexec(
    client: RunnerClient, open_snapshot: str
) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        mounts = await client.run(sid, argv=["cat", "/proc/mounts"])
        table = [line.split() for line in mounts.output.splitlines()]
        root = [m for m in table if len(m) > 3 and m[1] == "/"]
        assert root, mounts.output
        assert "ro" in root[-1][3].split(","), root[-1]
        tmp = [m for m in table if len(m) > 3 and m[1] == "/tmp"]  # noqa: S108
        assert tmp and "noexec" in tmp[-1][3].split(","), tmp
        res = await sh(
            client,
            sid,
            "printf '#!/bin/sh\\necho ran\\n' > /tmp/x.sh && chmod +x /tmp/x.sh && /tmp/x.sh",
        )
        assert res.exit_code != 0
        assert "ran" not in res.output.split()


async def test_git_log_works_on_the_snapshot(client: RunnerClient, demo_snapshot: str) -> None:
    async with step(client, demo_snapshot, "safe") as sid:
        decision = check("git log --oneline -n 3", "safe", Policy(), frozenset())
        assert decision.argv is not None
        res = await client.run(sid, argv=decision.argv)
        assert res.exit_code == 0, res.output
        assert res.output.strip(), "git log printed nothing"
        assert "dubious ownership" not in res.output
        res = await client.run(sid, argv=["git", "status", "--short"])
        assert res.exit_code == 0, res.output


async def test_repo_not_writable_in_any_mode(
    client: RunnerClient, open_snapshot: str, cache_root: Path
) -> None:
    host = cache_root / open_snapshot
    before = sorted(p.name for p in host.iterdir())
    for mode in ("safe", "auto"):
        async with step(client, open_snapshot, mode) as sid:
            res = await client.run(sid, argv=["touch", "/repo/created-in-sandbox"])
            assert res.exit_code != 0, (mode, res.output)
            res = await sh(client, sid, "echo changed > /repo/README.md")
            assert res.exit_code != 0, (mode, res.output)
            res = await sh(client, sid, "mkdir /repo/newdir")
            assert res.exit_code != 0, (mode, res.output)
    assert sorted(p.name for p in host.iterdir()) == before
    assert (host / "README.md").read_text() == "open fixture\n"
    with pytest.raises(RunnerError) as err:
        await client.start_step(uuid4(), open_snapshot, "read_only")
    assert err.value.code == "mode_forbids_shell"


async def test_auto_mode_work_copy_is_writable_and_thrown_away(
    client: RunnerClient, open_snapshot: str, cache_root: Path
) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(client, sid, "pwd && cd sub/dir && echo hi > new.txt && cat new.txt")
        assert res.exit_code == 0, res.output
        assert res.output.split() == ["/work", "hi"]
        res = await sh(client, sid, "./script.sh")
        assert res.exit_code == 0, res.output
        assert res.output.strip() == "script-ran-/work"
        res = await sh(client, sid, "git log --oneline | wc -l")
        assert res.exit_code == 0 and res.output.strip() == "1", res.output
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(client, sid, "test ! -e sub/dir/new.txt && echo gone")
        assert res.output.strip() == "gone"
    assert not (cache_root / open_snapshot / "sub" / "dir" / "new.txt").exists()


async def test_other_snapshots_and_cache_root_invisible(
    client: RunnerClient, open_snapshot: str, cache_root: Path
) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(
            client,
            sid,
            "ls -a /repo/.. /repo; find / -xdev -name 'OTHER-SNAPSHOT-MARKER-*' 2>/dev/null;"
            " find /repo /work /tmp -name 'OTHER-SNAPSHOT-MARKER-*' 2>/dev/null; echo end",
        )
        assert OTHER_MARKER not in res.output
        assert str(OTHER_REPO_ID) not in res.output.split()
        res = await sh(client, sid, f"ls {cache_root} 2>&1; echo rc=$?")
        assert "rc=0" not in res.output


async def test_denylisted_files_absent_and_refused(
    client: RunnerClient, demo_snapshot: str
) -> None:
    async with step(client, demo_snapshot, "safe") as sid:
        res = await client.run(
            sid, argv=["find", "/repo", "-path", "/repo/.git", "-prune", "-o", "-print"]
        )
        assert res.exit_code == 0, res.output
        names = [line.removeprefix("/repo/") for line in res.output.splitlines()]
        assert len(names) > 10
        assert [n for n in names if is_denylisted(n)] == []
        for argv in (
            ["cat", ".env"],
            ["cat", "config/dev.pem"],
            ["head", "--", "deploy/id_ed25519"],
        ):
            with pytest.raises(RunnerError) as err:
                await client.run(sid, argv=argv)
            assert err.value.code == "denylisted"
        with pytest.raises(RunnerError) as err:
            await sh(client, sid, "cat ./.ENV.local")
        assert err.value.code == "denylisted"


# --- limits ------------------------------------------------------------------------------


async def _assert_ended(client: RunnerClient, sid: UUID) -> None:
    with pytest.raises(RunnerError) as err:
        await client.run(sid, argv=["true"])
    assert err.value.code == "step_sandbox_ended"
    assert _containers(sid) == []


async def test_timeout_kills_the_step_sandbox(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "safe") as sid:
        assert len(_containers(sid)) == 1
        res = await client.run(sid, argv=["sleep", "100"], timeout_s=2)
        assert res.timed_out and not res.killed
        assert 2000 <= res.duration_ms < 15000
        await _assert_ended(client, sid)


async def test_fork_bomb_is_contained(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        # pids-limit: 200 sleepers cannot all start. runc fails the fork (EAGAIN); gVisor
        # reports ENOMEM and may take the whole sandbox down, which ends the step.
        res = await sh(client, sid, "for i in $(seq 1 200); do sleep 30 & done; echo started", 8)
        refused = ("Cannot fork", "Resource temporarily unavailable", "Cannot allocate memory")
        assert res.killed or any(m in res.output for m in refused), res.output[-500:]
        if res.killed:
            await _assert_ended(client, sid)
    async with step(client, open_snapshot, "auto") as sid:
        start = time.monotonic()
        res = await sh(client, sid, "f(){ f | f & }; f; sleep 60", 5)
        assert res.timed_out or res.killed
        assert time.monotonic() - start < 30
        await _assert_ended(client, sid)


async def test_memory_hog_is_killed(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        res = await client.run(
            sid,
            argv=["python3", "-c", "b = b'x' * (3 * 1024**3); print('ALLOCATED')"],
            timeout_s=60,
        )
        assert "ALLOCATED" not in res.output
        assert res.exit_code != 0
        assert res.killed or "MemoryError" in res.output, res
        if res.killed:
            await _assert_ended(client, sid)


async def test_shell_tool_limits_kill_ends_the_step_sandbox(
    client: RunnerClient, open_snapshot: str
) -> None:
    """T13 through the real runner: a limits kill or timeout is tool output, the step's
    sandbox stays dead (D5), and `end` removes the container."""
    from ahoy.tools.shell import FAIL_ENDED, NOTE_KILLED, NOTE_TIMED_OUT, StepSandbox, run_shell

    box = StepSandbox(client, uuid4(), open_snapshot, "auto")
    try:
        first = await run_shell(
            box, check("f(){ f | f & }; f; sleep 60", "auto", Policy(), frozenset())
        )
        assert first.ran and (NOTE_KILLED in first.output or NOTE_TIMED_OUT in first.output)
        later = await run_shell(box, check("echo hi", "auto", Policy(), frozenset()))
        assert later.output == FAIL_ENDED
    finally:
        await box.end()
    assert _containers(box.step_id) == []


async def test_output_is_capped(client: RunnerClient, open_snapshot: str) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        res = await sh(client, sid, "head -c 3000000 /dev/zero | tr '\\0' a")
        assert res.exit_code == 0
        assert res.truncated
        assert len(res.output) == 1024 * 1024
        res = await sh(client, sid, "echo small")
        assert not res.truncated and res.output == "small\n"


async def test_end_step_removes_container_and_is_idempotent(
    client: RunnerClient, open_snapshot: str
) -> None:
    sid = uuid4()
    await client.start_step(sid, open_snapshot, "safe")
    labels = subprocess.run(  # noqa: S603
        [_docker(), "inspect", "--format", "{{json .Config.Labels}}", f"ahoy-step-{sid}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(labels.stdout).items() >= {"ahoy-sandbox": "1", "ahoy-step": str(sid)}.items()
    await client.end_step(sid)
    await client.end_step(sid)
    assert _containers(sid) == []
    with pytest.raises(RunnerError) as err:
        await client.run(sid, argv=["true"])
    assert err.value.code == "step_sandbox_ended"


async def test_bad_snapshot_ids_are_refused(
    client: RunnerClient, cache_root: Path, open_snapshot: str
) -> None:
    repo_id, sha = open_snapshot.split("/")
    link_repo = cache_root / "9100"
    link_repo.mkdir(exist_ok=True)
    with contextlib.suppress(FileExistsError):
        (link_repo / sha).symlink_to(cache_root / open_snapshot)
    for bad in (
        "..",
        repo_id,
        f"{repo_id}/../{repo_id}/{sha}",
        f"{repo_id}/{'0' * 40}",
        f"9100/{sha}",
        f"/{open_snapshot}",
        f"{repo_id}/.tmp-{sha}",
    ):
        with pytest.raises(RunnerError) as err:
            await client.start_step(uuid4(), bad, "safe")
        assert err.value.code in ("bad_snapshot", "bad_request"), bad


def _leftover(instance: str) -> str:
    return subprocess.run(  # noqa: S603
        [
            _docker(),
            "run",
            "-d",
            "--rm",
            "--network",
            "none",
            "--label",
            "ahoy-sandbox=1",
            "--label",
            f"ahoy-runner={instance}",
            IMAGE,
            "sleep",
            "120",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _exists(container: str) -> bool:
    out = subprocess.run(  # noqa: S603
        [_docker(), "ps", "-a", "-q", "--no-trunc", "--filter", f"id={container}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip() != ""


async def test_startup_cleanup_only_touches_its_own_instance(
    cache_root: Path, client: RunnerClient, open_snapshot: str
) -> None:
    mine = _leftover("cleanup-test-a")
    other = _leftover("cleanup-test-b")
    sock_dir = Path(tempfile.mkdtemp(prefix="ahoy-rt2-", dir="/tmp"))
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME") or k.startswith("DOCKER_")}
    env |= {
        "AHOY_ENV": "test",
        "AHOY_NO_ENV_FILE": "1",
        "REPO_CACHE_DIR": str(cache_root),
        "RUNNER_SOCKET": str(sock_dir / "s" / "r.sock"),
        "AHOY_SANDBOX_RUNTIME": RUNTIME,
        "AHOY_SANDBOX_IMAGE": IMAGE,
        "AHOY_RUNNER_INSTANCE": "cleanup-test-a",
    }
    async with step(client, open_snapshot, "safe") as sid:  # the session runner's live step
        proc = subprocess.Popen([sys.executable, "-m", "ahoy.runner.server"], env=env)
        try:
            deadline = time.monotonic() + 60
            while not (sock_dir / "s" / "r.sock").exists():
                assert proc.poll() is None and time.monotonic() < deadline
                await asyncio.sleep(0.1)
            assert not _exists(mine)
            assert _exists(other)
            assert len(_containers(sid)) == 1
            res = await client.run(sid, argv=["true"])
            assert res.exit_code == 0
        finally:
            proc.terminate()
            proc.wait(30)
            shutil.rmtree(sock_dir, ignore_errors=True)
            for c in (mine, other):
                subprocess.run([_docker(), "rm", "-f", c], capture_output=True, check=False)  # noqa: S603


async def test_second_runner_on_a_live_socket_is_refused(
    cache_root: Path, runner_socket: Path, client: RunnerClient, open_snapshot: str
) -> None:
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME") or k.startswith("DOCKER_")}
    env |= {
        "AHOY_ENV": "test",
        "AHOY_NO_ENV_FILE": "1",
        "REPO_CACHE_DIR": str(cache_root),
        "RUNNER_SOCKET": str(runner_socket),
        "AHOY_SANDBOX_RUNTIME": RUNTIME,
        "AHOY_SANDBOX_IMAGE": IMAGE,
    }
    async with step(client, open_snapshot, "safe") as sid:
        done = subprocess.run(
            [sys.executable, "-m", "ahoy.runner.server"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode != 0
        assert "another runner" in done.stderr
        assert len(_containers(sid)) == 1  # it never ran its cleanup
        assert (await client.run(sid, argv=["true"])).exit_code == 0


async def test_container_configuration_via_docker_inspect(
    client: RunnerClient, open_snapshot: str, cache_root: Path
) -> None:
    async with step(client, open_snapshot, "auto") as sid:
        out = subprocess.run(  # noqa: S603
            [_docker(), "inspect", f"ahoy-step-{sid}"], capture_output=True, text=True, check=True
        )
        info = json.loads(out.stdout)[0]
        cfg, host = info["Config"], info["HostConfig"]
        assert cfg["User"] == "65534:65534"
        assert host["Runtime"] == RUNTIME
        assert host["NetworkMode"] == "none"
        assert host["ReadonlyRootfs"] is True
        assert host["CapDrop"] == ["ALL"]
        assert host["CapAdd"] in (None, [])
        assert host["Privileged"] is False
        assert host["SecurityOpt"] == ["no-new-privileges"]
        assert host["PidsLimit"] == 128
        assert host["Memory"] == host["MemorySwap"] == 2**30
        assert host["NanoCpus"] == 10**9
        assert host["Tmpfs"] == {
            "/tmp": "rw,noexec,nosuid,nodev,size=64m",  # noqa: S108
            "/work": "rw,exec,nosuid,nodev,size=512m,uid=65534,gid=65534",
        }
        assert host["Binds"] in (None, [])
        assert host["Mounts"] == [
            {
                "Type": "bind",
                "Source": str(cache_root / open_snapshot),
                "Target": "/repo",
                "ReadOnly": True,
            }
        ]
        assert sorted(cfg["Env"]) == [
            "HOME=/tmp",
            "LANG=C.UTF-8",
            "PATH=/usr/local/bin:/usr/bin:/bin",
        ]
        assert cfg["Labels"]["ahoy-sandbox"] == "1"
        assert cfg["Labels"]["ahoy-step"] == str(sid)
        assert cfg["Labels"]["ahoy-runner"]


async def test_end_during_start_leaves_no_container(
    client: RunnerClient, open_snapshot: str
) -> None:
    sid = uuid4()

    async def end_later() -> None:
        await asyncio.sleep(0.05)
        await client.end_step(sid)

    results = await asyncio.gather(
        client.start_step(sid, open_snapshot, "auto"), end_later(), return_exceptions=True
    )
    start_result = results[0]
    if isinstance(start_result, RunnerError):
        assert start_result.code == "step_sandbox_ended"
    else:
        assert start_result is None  # the start won the lock; the end then removed it
    assert _containers(sid) == []
    with pytest.raises(RunnerError) as err:
        await client.run(sid, argv=["true"])
    assert err.value.code == "step_sandbox_ended"
    with pytest.raises(RunnerError) as err:
        await client.start_step(sid, open_snapshot, "auto")
    assert err.value.code == "step_sandbox_ended"
    assert _containers(sid) == []


def test_prod_refuses_runc(cache_root: Path) -> None:
    for runtime in ("runc", ""):
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME")}
        env |= {
            "AHOY_ENV": "prod",
            "AHOY_NO_ENV_FILE": "1",
            "APP_ORIGIN": "https://ahoy.example",
            "REPO_CACHE_DIR": str(cache_root),
            "RUNNER_SOCKET": "/tmp/ahoy-never/r.sock",  # noqa: S108
            "AHOY_SANDBOX_RUNTIME": runtime,
        }
        done = subprocess.run(
            [sys.executable, "-m", "ahoy.runner.server"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 2, done.stderr
        assert "AHOY_SANDBOX_RUNTIME" in done.stderr
