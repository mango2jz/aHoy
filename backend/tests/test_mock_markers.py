"""B3: mock failure markers exercise persisted retry history and cancellation."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.app import create_app
from ahoy.auth import crypto
from ahoy.auth.sessions import AuthState
from ahoy.config import Settings
from ahoy.harness.loop import ERR_CANCELLED, ERR_INVALID_TWICE
from ahoy.harness.runner import StepRunner
from ahoy.harness.schemas import GraphNode, Session, Step, User
from ahoy.providers.mock import MockProvider
from ahoy.store import repo
from conftest import MakeSession, SameSession, SignUp

pytestmark = pytest.mark.db
ORIGIN = "http://127.0.0.1:5173"
INSTRUCTION = "Explain the result [[mock:fail-once]]"


async def make_app(
    db: AsyncSession,
    sign_up: SignUp,
    make_session: MakeSession,
    tmp_path: Path,
) -> tuple[StepRunner, User, Session, GraphNode, Session, GraphNode]:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        repo_cache_dir=str(tmp_path / "cache"),
    )
    app = create_app(settings, "mock", "mock")
    auth: AuthState = app.state.auth
    auth.sessionmaker = SameSession(db).maker()
    owner = await sign_up(auth, "alice")

    async def fetch(session: Session, dest: Path) -> None:
        (dest / "README.md").write_text("# fixture\n", encoding="utf-8")

    app.state.runner.snapshot_fetch = lambda _session: lambda dest: fetch(_session, dest)
    first = await make_session(owner)
    first_root = next(node for node in await repo.load_nodes(db, first.id) if node.kind == "root")
    second = await make_session(owner)
    second_root = next(node for node in await repo.load_nodes(db, second.id) if node.kind == "root")
    return app.state.runner, owner, first, first_root, second, second_root


async def admit(
    db: AsyncSession,
    runner: StepRunner,
    owner: User,
    session: Session,
    root: GraphNode,
    instruction: str,
) -> Step:
    return await runner.admit(
        db,
        session,
        owner,
        parent_node_id=root.id,
        wedge="deeper",
        instruction=instruction,
    )


async def test_fail_once_uses_persisted_session_history(
    db: AsyncSession, sign_up: SignUp, make_session: MakeSession, tmp_path: Path
) -> None:
    runner, owner, session, root, other_session, other_root = await make_app(
        db, sign_up, make_session, tmp_path
    )

    first = await admit(db, runner, owner, session, root, INSTRUCTION)
    await asyncio.wait_for(runner.drain(), timeout=5)
    assert (await repo.get_step(db, first.id)).status == "error"
    failure = (await repo.step_nodes(db, first.id))[-1]
    assert failure.kind == "error" and failure.error == ERR_INVALID_TWICE

    different = await admit(
        db, runner, owner, session, root, "A different question [[mock:fail-once]]"
    )
    await asyncio.wait_for(runner.drain(), timeout=5)
    assert (await repo.get_step(db, different.id)).status == "error"

    retry = await admit(db, runner, owner, session, root, INSTRUCTION)
    await asyncio.wait_for(runner.drain(), timeout=5)
    assert (await repo.get_step(db, retry.id)).status == "done"
    waypoint = (await repo.step_nodes(db, retry.id))[-1]
    assert waypoint.kind == "waypoint"

    isolated = await admit(db, runner, owner, other_session, other_root, INSTRUCTION)
    await asyncio.wait_for(runner.drain(), timeout=5)
    assert (await repo.get_step(db, isolated.id)).status == "error"
    isolated_failure = (await repo.step_nodes(db, isolated.id))[-1]
    assert isolated_failure.kind == "error" and isolated_failure.error == ERR_INVALID_TWICE


async def test_hang_marker_is_cancelled_cleanly_on_runner_shutdown(
    db: AsyncSession,
    sign_up: SignUp,
    make_session: MakeSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner, owner, session, root, _other, _other_root = await make_app(
        db, sign_up, make_session, tmp_path
    )
    reached = asyncio.Event()
    returned = asyncio.Event()
    original = MockProvider.next_turn

    async def observe_hang(provider, messages, schema):
        if any("[[mock:hang]]" in message.text for message in messages):
            reached.set()
        result = await original(provider, messages, schema)
        returned.set()
        return result

    monkeypatch.setattr(MockProvider, "next_turn", observe_hang)
    step = await admit(db, runner, owner, session, root, "Wait [[mock:hang]]")
    task = runner.tasks(session.id)[0]
    try:
        await asyncio.wait_for(reached.wait(), timeout=2)
        assert not returned.is_set()
        assert (await repo.get_step(db, step.id)).status == "running"
        assert not task.done()
    finally:
        await asyncio.wait_for(runner.shutdown(), timeout=2)
    assert task.cancelled()
    assert (await repo.get_step(db, step.id)).status == "error"
    failure = (await repo.step_nodes(db, step.id))[-1]
    assert failure.kind == "error" and failure.error == ERR_CANCELLED
