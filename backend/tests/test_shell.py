"""Shell tool (T13): gate decisions to the runner, output caps, failures as tool output."""

import asyncio
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ahoy.harness.gate import Decision, Policy, check
from ahoy.harness.schemas import AnswerTurn, CommandMode, ToolTurn
from ahoy.providers.mock import demo_script
from ahoy.runner import RunResult
from ahoy.sandbox.runner_client import (
    RunnerClient,
    RunnerError,
    RunnerTimeout,
    RunnerUnavailable,
)
from ahoy.tools import shell
from ahoy.tools.shell import (
    FAIL_DENYLISTED,
    FAIL_ENDED,
    FAIL_NO_ANSWER,
    FAIL_READ_ONLY,
    FAIL_UNAVAILABLE,
    MODEL_MAX_BYTES,
    MODEL_MAX_LINES,
    NOTE_KILLED,
    NOTE_STORED_CAP,
    NOTE_TIMED_OUT,
    SHELL_TIMEOUT_S,
    STORED_MAX_BYTES,
    StepSandbox,
    clean_args,
    clean_text,
    model_output,
    run_shell,
)


def result(output: str = "ok\n", **over: Any) -> RunResult:
    base: dict[str, Any] = {
        "exit_code": 0,
        "output": output,
        "truncated": False,
        "timed_out": False,
        "killed": False,
        "duration_ms": 5,
    }
    return RunResult(**(base | over))


class FakeClient:
    """Records every call; returns `results` in order, or raises the configured errors."""

    def __init__(
        self,
        results: list[RunResult] | None = None,
        *,
        start_exc: BaseException | None = None,
        run_exc: BaseException | None = None,
        end_exc: BaseException | None = None,
    ) -> None:
        self.results = list(results or [])
        self.start_exc = start_exc
        self.run_exc = run_exc
        self.end_exc = end_exc
        self.calls: list[tuple[str, Any]] = []

    def ops(self) -> list[str]:
        return [op for op, _ in self.calls]

    async def start_step(self, step_id: UUID, snapshot_id: str, mode: str) -> None:
        self.calls.append(("start_step", (step_id, snapshot_id, mode)))
        if self.start_exc is not None:
            raise self.start_exc

    async def run(
        self,
        step_id: UUID,
        *,
        argv: list[str] | None = None,
        shell_cmd: str | None = None,
        timeout_s: int = 30,
    ) -> RunResult:
        self.calls.append(("run", {"argv": argv, "shell_cmd": shell_cmd, "timeout_s": timeout_s}))
        if self.run_exc is not None:
            raise self.run_exc
        return self.results.pop(0) if self.results else result()

    async def end_step(self, step_id: UUID) -> None:
        self.calls.append(("end_step", step_id))
        if self.end_exc is not None:
            raise self.end_exc


def sandbox(client: Any, mode: CommandMode = "safe") -> StepSandbox:
    return StepSandbox(client, uuid4(), "4242/" + "a" * 40, mode)


def decide(cmd: str, mode: CommandMode, pre: frozenset[str] = frozenset()) -> Decision:
    return check(cmd, mode, Policy(), pre)


# --- argv vs shell_cmd -------------------------------------------------------------------


async def test_safe_runs_argv_and_starts_once() -> None:
    client = FakeClient()
    box = sandbox(client)
    await run_shell(box, decide("ls -la", "safe"))
    await run_shell(box, decide("ls", "safe"))
    assert client.ops() == ["start_step", "run", "run"]
    assert client.calls[0][1] == (box.step_id, box.snapshot_id, "safe")
    first = client.calls[1][1]
    assert first == {"argv": ["ls", "-la"], "shell_cmd": None, "timeout_s": SHELL_TIMEOUT_S}


async def test_auto_runs_through_the_shell() -> None:
    client = FakeClient()
    await run_shell(sandbox(client, "auto"), decide("ls | wc -l", "auto"))
    assert client.calls[1][1] == {"argv": None, "shell_cmd": "ls | wc -l", "timeout_s": 30}
    assert client.calls[0][1][2] == "auto"


async def test_pre_authorized_safe_command_runs_through_the_shell() -> None:
    client = FakeClient()
    cmd = "echo hi | cat"
    await run_shell(sandbox(client), decide(cmd, "safe", frozenset({cmd})))
    assert client.calls[1][1]["shell_cmd"] == cmd and client.calls[1][1]["argv"] is None


async def test_a_block_decision_is_refused() -> None:
    client = FakeClient()
    with pytest.raises(ValueError):
        await run_shell(sandbox(client), decide("ls; rm -rf x", "safe"))
    assert client.calls == []


async def test_read_only_never_reaches_the_runner() -> None:
    client = FakeClient()
    out = await run_shell(sandbox(client, "read_only"), Decision("run", "x", argv=["ls"]))
    assert out.output == FAIL_READ_ONLY and client.calls == []


# --- results and failures (D3) -------------------------------------------------------------


async def test_success_keeps_exit_code_and_output() -> None:
    client = FakeClient([result("a\nb\n", exit_code=2)])
    out = await run_shell(sandbox(client), decide("ls", "safe"))
    assert (out.output, out.exit_code, out.ran) == ("a\nb\n", 2, True)


async def test_no_client_fails_closed() -> None:
    box = sandbox(None)
    out = await run_shell(box, decide("ls", "safe"))
    assert (out.output, out.exit_code, out.ran) == (FAIL_UNAVAILABLE, None, False)
    assert not box.needs_end


@pytest.mark.parametrize(
    ("exc", "text"),
    [
        (RunnerUnavailable("runner unreachable (FileNotFoundError)"), FAIL_UNAVAILABLE),
        (RunnerError("step_sandbox_ended", "ended"), FAIL_ENDED),
        (RunnerError("denylisted", "named"), FAIL_DENYLISTED),
        (RunnerError("sandbox_failed", "docker said /secret"), "shell failed: sandbox error"),
    ],
)
async def test_run_errors_become_tool_output(exc: RunnerError, text: str) -> None:
    client = FakeClient(run_exc=exc)
    box = sandbox(client)
    out = await run_shell(box, decide("ls", "safe"))
    assert out.output.startswith(text) and out.exit_code is None and not out.ran
    assert "secret" not in out.output  # the runner's message never reaches the model
    assert box.needs_end  # the container was started: end_step is still due


async def test_start_failure_is_tool_output_and_needs_no_end() -> None:
    client = FakeClient(start_exc=RunnerError("sandbox_failed", "x"))
    box = sandbox(client)
    out = await run_shell(box, decide("ls", "safe"))
    assert out.output.startswith("shell failed: sandbox error (sandbox_failed)")
    again = await run_shell(box, decide("ls", "safe"))  # no second start for this step
    assert again.output == FAIL_UNAVAILABLE
    assert client.ops() == ["start_step"]
    assert not box.needs_end
    await box.end()
    assert client.ops() == ["start_step"]


@pytest.mark.parametrize(
    ("over", "note"),
    [({"timed_out": True, "exit_code": 137}, NOTE_TIMED_OUT), ({"killed": True}, NOTE_KILLED)],
)
async def test_timeout_or_kill_ends_the_sandbox_for_the_step(
    over: dict[str, Any], note: str
) -> None:
    client = FakeClient([result("partial\n", **over)])
    box = sandbox(client)
    out = await run_shell(box, decide("ls", "safe"))
    assert out.output == "partial\n\n" + note
    assert "30 s" in NOTE_TIMED_OUT
    later = await run_shell(box, decide("ls", "safe"))
    assert later.output == FAIL_ENDED
    assert client.ops() == ["start_step", "run"]  # D5: no call to a dead sandbox


async def test_client_side_deadline_never_hangs(monkeypatch: pytest.MonkeyPatch) -> None:
    class Hanging(FakeClient):
        async def run(self, step_id: UUID, **kw: Any) -> RunResult:
            await asyncio.sleep(3600)
            raise AssertionError

    monkeypatch.setattr(shell, "RUN_DEADLINE_S", 0.05)
    client = Hanging()
    box = sandbox(client)
    out = await asyncio.wait_for(run_shell(box, decide("ls", "safe")), 5)  # fail, never hang
    assert out.output == FAIL_NO_ANSWER
    assert box.dead and box.needs_end
    await box.end()
    assert client.ops() == ["start_step", "end_step"]


@pytest.mark.parametrize("where", ["start", "run"])
async def test_runner_timeout_is_an_unknown_outcome(where: str) -> None:
    exc = RunnerTimeout("runner did not answer in time (outcome unknown)")
    client = FakeClient(**{f"{where}_exc": exc})  # type: ignore[arg-type]
    box = sandbox(client)
    out = await run_shell(box, decide("ls", "safe"))
    assert (out.output, out.exit_code, out.ran) == (FAIL_NO_ANSWER, None, False)
    later = await run_shell(box, decide("ls", "safe"))
    assert later.output == FAIL_ENDED  # D5: the step's sandbox is given up
    calls = client.ops()
    assert calls == (["start_step"] if where == "start" else ["start_step", "run"])
    assert box.needs_end
    await box.end()
    assert client.ops() == [*calls, "end_step"]  # a container may exist: always ended


async def test_unavailable_on_start_is_definitely_not_started() -> None:
    client = FakeClient(start_exc=RunnerUnavailable("runner unreachable (ConnectionRefused)"))
    box = sandbox(client)
    out = await run_shell(box, decide("ls", "safe"))
    assert out.output == FAIL_UNAVAILABLE and not box.needs_end
    await box.end()
    assert client.ops() == ["start_step"]


def test_run_deadline_is_above_the_runner_timeout() -> None:
    # runner_client allows the command timeout plus 30 s; ours must not cut it short.
    assert SHELL_TIMEOUT_S + 30 < shell.RUN_DEADLINE_S <= SHELL_TIMEOUT_S + 60


# --- end_step ------------------------------------------------------------------------------


async def test_end_is_sent_once_and_its_failure_is_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeClient(end_exc=RunnerError("sandbox_failed", "boom"))
    box = sandbox(client)
    await run_shell(box, decide("cat README.md", "safe"))
    await box.end()
    await box.end()
    assert client.ops() == ["start_step", "run", "end_step"]
    assert "README" not in caplog.text  # command text never logged


async def test_cancel_during_start_still_ends() -> None:
    started = asyncio.Event()

    class Slow(FakeClient):
        async def start_step(self, step_id: UUID, snapshot_id: str, mode: str) -> None:
            self.calls.append(("start_step", None))
            started.set()
            await asyncio.sleep(3600)

    client = Slow()
    box = sandbox(client)
    task = asyncio.create_task(run_shell(box, decide("ls", "safe")))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert box.needs_end  # outcome unknown: the runner's end_step cleans a half start
    await box.end()
    assert client.ops() == ["start_step", "end_step"]


# --- output caps ---------------------------------------------------------------------------


def test_model_output_caps_lines_with_a_marker() -> None:
    text = "".join(f"line {i}\n" for i in range(1, 1001))
    out = model_output(text)
    assert "line 299\n" in out and "line 300" not in out  # the marker is line 300
    assert len(out.splitlines()) == MODEL_MAX_LINES
    assert "[output truncated: 1000 lines" in out


def test_model_output_caps_bytes_with_a_marker() -> None:
    text = "é" * 40_000  # one line, 80 KB of UTF-8
    out = model_output(text)
    assert len(out.encode()) <= MODEL_MAX_BYTES
    assert out.endswith("KB]") and "[output truncated" in out


def test_short_output_is_unchanged() -> None:
    text = "".join(f"{i}\n" for i in range(MODEL_MAX_LINES))
    assert model_output(text) == text


async def test_stored_output_is_at_most_1_mb_and_marked() -> None:
    big = "x" * (STORED_MAX_BYTES + 10)
    client = FakeClient([result(big, truncated=True)])
    out = await run_shell(sandbox(client), decide("ls", "safe"))
    assert len(out.output.encode()) <= STORED_MAX_BYTES
    assert out.output.endswith(NOTE_STORED_CAP)


def test_non_utf8_and_nul_are_made_storable() -> None:
    text = clean_text("a\x00b\ud800c�")
    assert "\x00" not in text
    text.encode("utf-8")  # no lone surrogate left


def test_clean_args_reaches_nested_strings() -> None:
    args = {"command": "ls\x00", "k\x00": ["a\ud800", {"n": 1, "s": "\x00"}], "b": True}
    out = clean_args(args)
    assert out == {"command": "ls�", "k�": ["a?", {"n": 1, "s": "�"}], "b": True}


# --- mock provider trigger -----------------------------------------------------------------


def test_demo_script_default_is_unchanged() -> None:
    script = demo_script()
    assert [type(t) for t in script] == [ToolTurn, AnswerTurn]
    assert demo_script("Go one level deeper.") == script


def test_demo_script_shell_trigger() -> None:
    script = demo_script("Look closer [[shell: git log --oneline]] please")
    assert [getattr(t, "tool", "answer") for t in script] == ["list_dir", "shell", "answer"]
    call = script[1]
    assert isinstance(call, ToolTurn)
    assert call.args == {"command": "git log --oneline"} and call.why


# --- review follow-ups -----------------------------------------------------------------------


def _within_cap(text: str) -> bool:
    return len(text.splitlines()) <= MODEL_MAX_LINES and len(text.encode()) <= MODEL_MAX_BYTES


def test_model_copy_keeps_the_timeout_note_of_a_long_output() -> None:
    stored = shell.stored_output(
        result("".join(f"l{i}\n" for i in range(5000)), exit_code=137, timed_out=True)
    )
    assert stored.endswith(NOTE_TIMED_OUT)
    seen = model_output(stored)
    assert seen.endswith(NOTE_TIMED_OUT) and "[output truncated" in seen
    assert _within_cap(seen)


def test_model_copy_keeps_the_notes_of_a_huge_multibyte_line() -> None:
    stored = shell.stored_output(result("é" * 1_500_000, truncated=True, killed=True))  # 3 MB
    assert len(stored.encode()) <= STORED_MAX_BYTES
    seen = model_output(stored)
    assert seen.endswith(f"{NOTE_STORED_CAP}\n{NOTE_KILLED}") and "[output truncated" in seen
    assert _within_cap(seen)


async def test_a_dropped_connection_after_sending_still_ends_the_sandbox() -> None:
    path = Path(tempfile.mkdtemp(prefix="ahoy-sh-", dir="/tmp")) / "r.sock"  # short path
    seen: list[str] = []

    async def runner(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = (await reader.readline()).decode()
        op = line.split('"op":"', 1)[1].split('"', 1)[0]
        seen.append(op)
        if op != "run":  # start_step and end_step answer ok; run hangs up
            writer.write(b'{"ok": true}\n')
            await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_unix_server(runner, path=str(path))
    try:
        box = StepSandbox(RunnerClient(str(path)), uuid4(), "7/" + "a" * 40, "safe")
        out = await run_shell(box, decide("ls", "safe"))
        assert out.output == FAIL_NO_ANSWER and box.dead
        await box.end()
        assert seen == ["start_step", "run", "end_step"]
    finally:
        server.close()
        await server.wait_closed()


async def test_a_second_cancel_does_not_stop_end_step() -> None:
    in_flight = asyncio.Event()
    release = asyncio.Event()

    class SlowEnd(FakeClient):
        async def end_step(self, step_id: UUID) -> None:
            self.calls.append(("end_step", step_id))
            in_flight.set()
            await release.wait()
            self.calls.append(("end_done", step_id))

    client = SlowEnd()
    box = sandbox(client)
    await run_shell(box, decide("ls", "safe"))

    async def step() -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            await box.end()

    task = asyncio.create_task(step())
    await asyncio.sleep(0)
    task.cancel()  # first cancel: the finally starts end_step
    await in_flight.wait()
    task.cancel()  # second cancel while end_step is in flight
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(shell._ending) == 1  # the in-flight end is still referenced
    release.set()
    for _ in range(10):
        await asyncio.sleep(0)
    assert client.ops() == ["start_step", "run", "end_step", "end_done"]
    assert not shell._ending  # and released once done
