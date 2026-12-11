"""T29: `DELETE /api/sessions/{id}`, `GET /api/me/inaccessible-sessions`, `DELETE /api/me`.

Runs on committed rows with the real sessionmaker (the `env` fixture of test_api_steer),
because requests, the runner and SSE streams run concurrently. Mock provider and mock
GitHub throughout.
"""

import asyncio
import logging
import secrets
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import test_api_steer
from ahoy.api import me as me_api
from ahoy.auth.sessions import hash_cookie
from ahoy.github.http import GitHubError
from ahoy.github.mock import INSTALLATION_ID
from ahoy.harness.schemas import Session, Step, User
from ahoy.store import auth as auth_store
from ahoy.store import repo
from ahoy.store.models import (
    AuthSessionRow,
    GitHubTokensRow,
    GraphNodeRow,
    SessionRow,
    StepRow,
    UserRow,
)
from test_api_steer import (
    CSRF,
    DEMO,
    PUBLIC,
    WAIT,
    Env,
    Gate,
    answer,
    done,
    events_url,
    list_dir,
    parse_sse,
    steer,
    subscribe,
    until,
)

pytestmark = pytest.mark.db

# test_api_steer's fixtures: committed rows, real sessionmaker, mock GitHub and provider.
sm = test_api_steer.sm
env = test_api_steer.env


async def delete_session(client: httpx.AsyncClient, session_id: UUID) -> httpx.Response:
    return await client.delete(f"/api/sessions/{session_id}", headers=CSRF)


async def delete_account(client: httpx.AsyncClient, login: str) -> httpx.Response:
    return await client.request("DELETE", "/api/me", json={"confirm_login": login}, headers=CSRF)


async def count(env: Env, model: Any, *where: Any) -> int:
    async with env.sm() as db:
        return int(
            (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()
        )


async def session_rows(env: Env, session_id: UUID) -> tuple[int, int, int]:
    return (
        await count(env, SessionRow, SessionRow.id == session_id),
        await count(env, StepRow, StepRow.session_id == session_id),
        await count(env, GraphNodeRow, GraphNodeRow.session_id == session_id),
    )


async def held_step(
    env: Env, client: httpx.AsyncClient, session: Session, owner: User
) -> tuple[UUID, Gate]:
    """A steer whose step is running and held at a gate."""
    overview = await env.overview(session, owner)
    gate = Gate()
    instruction = f"held {session.id}"
    env.providers.add(instruction, list_dir(), gate, answer("never"))
    resp = await steer(client, session.id, overview.id, instruction)
    assert resp.status_code == 201, resp.text
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    return UUID(resp.json()["step_id"]), gate


# --- DELETE /api/sessions/{id} ------------------------------------------------------------


async def test_owner_deletes_session_and_every_row_goes(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    other = await env.session(owner)
    await env.overview(session, owner)
    assert (await session_rows(env, session.id))[1:] != (0, 0)

    resp = await delete_session(alice, session.id)
    assert resp.status_code == 204, resp.text
    assert await session_rows(env, session.id) == (0, 0, 0)
    assert (await alice.get(f"/api/sessions/{session.id}")).status_code == 404
    assert (await delete_session(alice, session.id)).status_code == 404
    assert (await alice.get(f"/api/sessions/{other.id}")).status_code == 200


async def test_owner_deletes_after_losing_repo_access(env: Env) -> None:
    alice = await env.client("alice")
    session = await env.session(await env.user(alice))
    env.gh.revoke_access("alice", DEMO)
    assert (await alice.get(f"/api/sessions/{session.id}")).status_code == 404
    assert (await delete_session(alice, session.id)).status_code == 204
    assert await session_rows(env, session.id) == (0, 0, 0)


async def test_viewer_403_stranger_404_nothing_deleted(env: Env) -> None:
    alice, bob, mallory = [await env.client(n) for n in ("alice", "bob", "mallory")]
    owner = await env.user(alice)
    shared = await env.session(owner, shared=True)
    unshared = await env.session(owner)
    assert (await delete_session(bob, shared.id)).status_code == 403
    assert (await delete_session(bob, unshared.id)).status_code == 404
    assert (await delete_session(mallory, shared.id)).status_code == 404
    assert (await delete_session(mallory, unshared.id)).status_code == 404
    for s in (shared, unshared):
        assert (await session_rows(env, s.id))[0] == 1


async def test_delete_cancels_steps_and_closes_every_stream(env: Env) -> None:
    env.app.state.sse_recheck_s = WAIT * 10  # only the delete can end the streams
    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    step_id, _gate = await held_step(env, alice, session, owner)
    streams = [subscribe(env, c, step_id) for c in (alice, bob)]
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 2)

    assert (await delete_session(alice, session.id)).status_code == 204
    for stream in streams:
        resp = await done(stream)
        assert resp.status_code == 200
        assert parse_sse(resp.text)[0].event == "status"
    assert env.runner.tasks(session.id) == []
    assert env.app.state.bus.channel_count() == 0
    assert await session_rows(env, session.id) == (0, 0, 0)
    assert (await bob.get(events_url(step_id))).status_code == 404


def hold_purge(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Pause the first purge before it runs: (reached, release). Later ones run at once."""
    reached, release = asyncio.Event(), asyncio.Event()
    real = repo.purge

    async def purge(db: AsyncSession, owner_id: UUID, ids: Any) -> int:
        if not reached.is_set():
            reached.set()
            await release.wait()
        return await real(db, owner_id, ids)

    monkeypatch.setattr(repo, "purge", purge)
    return reached, release


async def test_steer_during_delete_is_refused_and_leaves_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    reached, release = hold_purge(monkeypatch)

    deleting = asyncio.create_task(delete_session(alice, session.id))
    await asyncio.wait_for(reached.wait(), WAIT)  # admits refused, purge not run yet
    resp = await steer(alice, session.id, overview.id, "too late")
    assert resp.status_code == 404
    assert await count(env, StepRow, StepRow.instruction == "too late") == 0
    release.set()
    assert (await done(deleting)).status_code == 204
    assert env.runner.tasks(session.id) == []
    assert await session_rows(env, session.id) == (0, 0, 0)


async def test_steer_inserted_as_delete_begins_starts_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step row is committed, then the delete begins before the runner starts it."""
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    inserted, release_steer = asyncio.Event(), asyncio.Event()
    real_create = repo.create_step

    async def create_step(db: AsyncSession, **kw: Any) -> Step:
        step = await real_create(db, **kw)
        inserted.set()
        await release_steer.wait()
        return step

    monkeypatch.setattr(repo, "create_step", create_step)
    reached, release_purge = hold_purge(monkeypatch)

    steering = asyncio.create_task(steer(alice, session.id, overview.id, "racing"))
    await asyncio.wait_for(inserted.wait(), WAIT)
    deleting = asyncio.create_task(delete_session(alice, session.id))
    await asyncio.wait_for(reached.wait(), WAIT)
    release_steer.set()
    assert (await done(steering)).status_code == 404
    assert env.runner.tasks(session.id) == []
    release_purge.set()
    assert (await done(deleting)).status_code == 204
    await env.runner.drain()
    assert await session_rows(env, session.id) == (0, 0, 0)
    assert await count(env, StepRow, StepRow.instruction == "racing") == 0


async def test_failed_purge_releases_the_delete_guard(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)

    async def broken(db: AsyncSession, owner_id: UUID, ids: Any) -> int:
        raise RuntimeError("purge failed")

    monkeypatch.setattr(repo, "purge", broken)
    try:
        resp = await delete_session(alice, session.id)
    except RuntimeError:  # the ASGI transport re-raises app errors
        pass
    else:
        assert resp.status_code == 500
    monkeypatch.undo()

    assert (await session_rows(env, session.id))[0] == 1
    resp = await steer(alice, session.id, overview.id, "after a failed delete")
    assert resp.status_code == 201, resp.text
    await env.runner.drain()
    assert (await env.step(UUID(resp.json()["step_id"]))).status == "done"


async def create_public(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)


async def test_create_during_account_delete_is_409(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    await env.session(owner)
    reached, release = hold_purge(monkeypatch)

    deleting = asyncio.create_task(delete_account(alice, "alice"))
    await asyncio.wait_for(reached.wait(), WAIT)
    resp = await create_public(alice)
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"reason": "account_deleting"}
    assert await count(env, SessionRow, SessionRow.owner_id == owner.id) == 1
    release.set()
    assert (await done(deleting)).status_code == 204
    assert (await user_rows(env, owner.id))["users"] == 0
    assert await count(env, SessionRow, SessionRow.owner_id == owner.id) == 0


async def test_create_inserted_as_account_delete_begins_is_409(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is inserted, then the delete begins before the create returns."""
    alice = await env.client("alice")
    owner = await env.user(alice)
    inserted, release_create = asyncio.Event(), asyncio.Event()
    real_create = repo.create_session

    async def create_session(db: AsyncSession, **kw: Any) -> Any:
        made = await real_create(db, **kw)
        inserted.set()
        await release_create.wait()
        return made

    monkeypatch.setattr(repo, "create_session", create_session)
    reached, release_purge = hold_purge(monkeypatch)

    creating = asyncio.create_task(create_public(alice))
    await asyncio.wait_for(inserted.wait(), WAIT)
    deleting = asyncio.create_task(delete_account(alice, "alice"))
    await asyncio.wait_for(reached.wait(), WAIT)  # the account delete has begun
    release_create.set()
    resp = await done(creating)
    assert resp.status_code == 409
    assert resp.json()["detail"] == {"reason": "account_deleting"}
    release_purge.set()
    assert (await done(deleting)).status_code == 204
    assert await user_rows(env, owner.id) == {
        "users": 0,
        "sessions": 0,
        "steps": 0,
        "tokens": 0,
        "auth_sessions": 0,
    }


# --- GET /api/me/inaccessible-sessions ----------------------------------------------------


async def test_inaccessible_lists_only_lost_access_sessions(env: Env) -> None:
    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    lost = [await env.session(owner), await env.session(owner)]
    kept = await env.session(owner, repo_id=PUBLIC)
    await env.session(await env.user(bob))  # bob's own session: never in alice's list
    assert (await alice.get("/api/me/inaccessible-sessions")).json() == []

    env.gh.revoke_access("alice", DEMO)
    env.app.state.auth.access.invalidate_user(owner.id)
    resp = await alice.get("/api/me/inaccessible-sessions")
    assert resp.status_code == 200
    body = resp.json()
    assert sorted(item["id"] for item in body) == sorted(str(s.id) for s in lost)
    assert str(kept.id) not in {item["id"] for item in body}
    assert set(body[0]) == {"id", "repo_full_name", "created_at"}
    assert body[0]["repo_full_name"] == "fixture/demo"
    assert (await bob.get("/api/me/inaccessible-sessions")).json() == []


async def test_inaccessible_github_error_is_503(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    alice = await env.client("alice")
    await env.session(await env.user(alice))

    async def broken(token: SecretStr, repo_id: int) -> bool:
        raise GitHubError("GitHub is down")

    monkeypatch.setattr(env.gh, "can_read_repo", broken)
    assert (await alice.get("/api/me/inaccessible-sessions")).status_code == 503


# --- DELETE /api/me ---------------------------------------------------------------------


async def test_wrong_login_400_and_nothing_deleted(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    for login in ("bob", "alice ", "", "alic"):
        resp = await delete_account(alice, login)
        assert resp.status_code == 400, login
    assert (await alice.get("/api/me")).status_code == 200
    assert (await session_rows(env, session.id))[0] == 1
    assert await count(env, GitHubTokensRow, GitHubTokensRow.user_id == owner.id) == 1


async def user_rows(env: Env, user_id: UUID) -> dict[str, int]:
    return {
        "users": await count(env, UserRow, UserRow.id == user_id),
        "sessions": await count(env, SessionRow, SessionRow.owner_id == user_id),
        "steps": await count(env, StepRow, StepRow.steered_by == user_id),
        "tokens": await count(env, GitHubTokensRow, GitHubTokensRow.user_id == user_id),
        "auth_sessions": await count(env, AuthSessionRow, AuthSessionRow.user_id == user_id),
    }


@pytest.mark.parametrize("linked", [False, True], ids=["github-only", "linked"])
async def test_account_delete_leaves_no_rows(
    env: Env, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    env.app.state.sse_recheck_s = WAIT * 10
    alice, bob = await env.client("alice"), await env.client("bob")
    second_login = await env.client("alice")  # another login session of alice's
    owner = await env.user(alice)
    if linked:
        async with env.sm() as db:
            await auth_store.link_identity(
                db,
                owner.id,
                "google",
                "google-linked-account-delete",
                "captain@example.test",
                None,
            )
            await db.commit()
        me = await alice.get("/api/me")
        assert me.status_code == 200
        assert me.json()["google"] is True
        assert me.json()["github"] == "linked"
    sessions = [await env.session(owner, shared=True), await env.session(owner, repo_id=PUBLIC)]
    await env.overview(sessions[1], owner)  # drains: before the held step
    step_id, _gate = await held_step(env, alice, sessions[0], owner)
    streams = [subscribe(env, c, step_id) for c in (alice, bob)]
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 2)
    bob_session = await env.session(await env.user(bob))
    assert (await alice.get("/api/repos")).status_code == 200  # fills the repo listing
    assert (await alice.get(f"/api/sessions/{sessions[0].id}")).status_code == 200
    key = (owner.id, DEMO, INSTALLATION_ID)
    assert env.app.state.auth.access.cached(key) is True
    revoked: list[str] = []
    real_revoke = env.gh.revoke_grant

    async def revoke(token: SecretStr) -> None:
        revoked.append(token.get_secret_value())
        await real_revoke(token)

    monkeypatch.setattr(env.gh, "revoke_grant", revoke)
    async with env.sm() as db:
        stored = await auth_store.get_tokens(db, env.app.state.auth.key, owner.id)
    assert stored is not None
    assert (await user_rows(env, owner.id))["steps"] > 0

    resp = await delete_account(alice, "ALICE")  # case-insensitive (P5)
    assert resp.status_code == 204, resp.text
    cookie = resp.headers["set-cookie"]
    assert "ahoy_sid=" in cookie and ("Max-Age=0" in cookie or "expires=" in cookie.lower())

    assert await user_rows(env, owner.id) == {
        "users": 0,
        "sessions": 0,
        "steps": 0,
        "tokens": 0,
        "auth_sessions": 0,
    }
    for s in sessions:
        assert await session_rows(env, s.id) == (0, 0, 0)
    assert revoked == [stored.access_token.get_secret_value()]
    for stream in streams:
        assert (await done(stream)).status_code == 200
    assert env.app.state.bus.channel_count() == 0
    assert env.app.state.auth.access.cached(key) is None
    assert len(env.app.state.repo_list) == 0
    # Every login session of alice's is over; bob and his session are untouched.
    for client in (alice, second_login):
        assert (await client.get("/api/me")).status_code == 401
    assert (await bob.get("/api/me")).status_code == 200
    assert (await session_rows(env, bob_session.id))[0] == 1


async def test_google_only_account_delete_purges_without_revoking_grant(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with env.sm() as db:
        owner = await auth_store.upsert_google_user(
            db, "google-account-delete", "captain@example.test", default_model="mock"
        )
        session, _root = await repo.create_document_session(
            db, owner_id=owner.id, source_kind="web_url", model="mock"
        )
        cookie = secrets.token_urlsafe(32)
        await auth_store.create_auth_session(db, hash_cookie(cookie), owner.id)

    client = await env.stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://testserver")
    )
    client.cookies.set("ahoy_sid", cookie)
    revoke_calls: list[UUID] = []

    async def revoke(auth: Any, db: AsyncSession, user: User) -> None:
        revoke_calls.append(user.id)

    monkeypatch.setattr(me_api, "_revoke_grant", revoke)
    resp = await delete_account(client, "captain@example.test")
    assert resp.status_code == 204, resp.text
    assert revoke_calls == []
    assert await user_rows(env, owner.id) == {
        "users": 0,
        "sessions": 0,
        "steps": 0,
        "tokens": 0,
        "auth_sessions": 0,
    }
    assert await session_rows(env, session.id) == (0, 0, 0)


async def test_revoke_failure_still_204_and_logs_no_token(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    await env.session(owner)
    async with env.sm() as db:
        stored = await auth_store.get_tokens(db, env.app.state.auth.key, owner.id)
    assert stored is not None
    token = stored.access_token.get_secret_value()

    async def failing(t: SecretStr) -> None:
        raise GitHubError(f"revoke failed for {t.get_secret_value()}")

    monkeypatch.setattr(env.gh, "revoke_grant", failing)
    with caplog.at_level(logging.DEBUG):
        resp = await delete_account(alice, "alice")
    assert resp.status_code == 204
    assert (await user_rows(env, owner.id))["users"] == 0
    assert any("revoking the GitHub grant failed" in r.getMessage() for r in caplog.records)
    assert token not in caplog.text
    assert all(token not in r.getMessage() for r in caplog.records)


async def test_revoke_refreshes_an_expired_token_first(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    async with env.sm() as db:
        old = await auth_store.get_tokens(db, env.app.state.auth.key, owner.id)
    assert old is not None
    revoked: list[str] = []

    async def revoke(token: SecretStr) -> None:
        revoked.append(token.get_secret_value())

    monkeypatch.setattr(env.gh, "revoke_grant", revoke)
    # The token expires between the request's own check and the revoke.
    real = me_api.github_token
    calls: list[int] = []

    async def expired_then_real(auth: Any, db: AsyncSession, user: User) -> SecretStr | None:
        calls.append(1)
        await db.execute(
            GitHubTokensRow.__table__.update()
            .where(GitHubTokensRow.user_id == user.id)
            .values(access_expires_at=func.now() - func.make_interval(0, 0, 0, 0, 1))
        )
        await db.commit()
        return await real(auth, db, user)

    monkeypatch.setattr(me_api, "github_token", expired_then_real)
    assert (await delete_account(alice, "alice")).status_code == 204
    assert calls == [1]
    assert len(revoked) == 1 and revoked[0] != old.access_token.get_secret_value()
