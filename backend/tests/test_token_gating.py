"""T61: GitHub token gating for Google-capable accounts."""

import asyncio
import secrets
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

import test_api_steer
from ahoy import authz
from ahoy.auth import deps, sessions
from ahoy.auth.sessions import hash_cookie
from ahoy.github.http import GitHubAuthError
from ahoy.store import auth as auth_store
from ahoy.store.db import make_engine, make_sessionmaker
from ahoy.store.models import UserRow
from conftest import MakeDocSession, MakeSession, SignUp
from test_api_repos import CSRF, gh_of, make_api_app

env = test_api_steer.env
sm = test_api_steer.sm

pytestmark = pytest.mark.db

PUBLIC = 7002


@pytest.fixture
def app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    return make_api_app(db, tmp_path / "cache")


async def client_for_user(
    stack: AsyncExitStack, app: FastAPI, db: AsyncSession, user_id: UUID
) -> httpx.AsyncClient:
    client = await stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    )
    cookie = secrets.token_urlsafe(32)
    await auth_store.create_auth_session(db, hash_cookie(cookie), user_id)
    client.cookies.set("ahoy_sid", cookie)
    return client


async def google_user(db: AsyncSession) -> Any:
    return await auth_store.upsert_google_user(
        db, f"sub-{secrets.token_hex(8)}", "captain@example.test", default_model="mock"
    )


async def linked_user(db: AsyncSession, app: FastAPI) -> Any:
    user = await google_user(db)
    await auth_store.link_identity(db, user.id, "github", "1001", "alice", None)
    gh = gh_of(app)
    tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
    await auth_store.save_tokens(db, app.state.auth.key, user.id, tokens)
    return await auth_store.get_user(db, user.id)


async def drop_tokens(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(text("DELETE FROM github_tokens WHERE user_id = :user"), {"user": user_id})
    await db.commit()


async def test_google_only_repos_shape_and_repo_create_conflict(
    app: FastAPI, db: AsyncSession
) -> None:
    user = await google_user(db)
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, user.id)
        repos = await client.get("/api/repos")
        assert repos.status_code == 200
        assert repos.json() == {
            "github": "none",
            "repos": [],
            "install_url": "https://github.com/apps/ahoy-test-app/installations/new",
        }
        created = await client.post("/api/sessions", json={"repo_id": PUBLIC}, headers=CSRF)
        assert created.status_code == 409
        assert created.json()["detail"] == {"reason": "github_not_linked"}


@pytest.mark.parametrize("linked", [False, True])
async def test_document_request_makes_no_github_call(
    app: FastAPI,
    db: AsyncSession,
    make_doc_session: MakeDocSession,
    monkeypatch: pytest.MonkeyPatch,
    linked: bool,
) -> None:
    user = await linked_user(db, app) if linked else await google_user(db)
    if linked:
        await db.execute(
            text("UPDATE github_tokens SET access_expires_at = :expiry WHERE user_id = :user"),
            {"expiry": datetime.now(UTC) + timedelta(seconds=1), "user": user.id},
        )
        await db.commit()
    session = await make_doc_session(user)
    gh = gh_of(app)
    calls: list[str] = []

    async def should_not_call(*_args: Any, **_kwargs: Any) -> Any:
        calls.append("github")
        raise AssertionError("document request called GitHub")

    monkeypatch.setattr(gh, "refresh", should_not_call)
    monkeypatch.setattr(gh, "get_user", should_not_call)
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, user.id)
        response = await client.get(f"/api/sessions/{session.id}")
        assert response.status_code == 200
    assert calls == []


@pytest.mark.parametrize("failure", ["expired", "decrypt"])
async def test_expired_and_undecryptable_tokens_gate_to_reconnect(
    app: FastAPI, db: AsyncSession, failure: str
) -> None:
    user = await linked_user(db, app)
    assert user is not None
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, user.id)
        if failure == "expired":
            await db.execute(
                text("UPDATE github_tokens SET refresh_expires_at = :expiry WHERE user_id = :user"),
                {"expiry": app.state.auth.now() - timedelta(seconds=1), "user": user.id},
            )
        else:
            await db.execute(
                text("UPDATE github_tokens SET access_token_enc = :cipher WHERE user_id = :user"),
                {"cipher": b"x" * 32, "user": user.id},
            )
        await db.commit()
        me = await client.get("/api/me")
        assert me.status_code == 200
        assert me.json()["github"] == "reconnect"
        assert me.json()["google"] is True
        assert (
            await db.scalar(
                text("SELECT count(*) FROM github_tokens WHERE user_id = :user"), {"user": user.id}
            )
            == 0
        )
        assert (
            await db.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE user_id = :user"), {"user": user.id}
            )
            == 1
        )


async def test_token_loss_keeps_google_session_and_revocation_hides_shared_repo_immediately(
    app: FastAPI,
    db: AsyncSession,
    make_session: MakeSession,
    sign_up: SignUp,
) -> None:
    user = await linked_user(db, app)
    assert user is not None
    owner = await sign_up(app.state.auth, "bob")
    shared = await make_session(owner, repo_id=PUBLIC, shared=True)
    own = await make_session(user, repo_id=PUBLIC)
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, user.id)
        assert (await client.get("/api/repos")).status_code == 200
        assert (await client.get(f"/api/sessions/{shared.id}")).status_code == 200
        assert {item["id"] for item in (await client.get("/api/sessions")).json()} == {str(own.id)}
        await drop_tokens(db, user.id)
        me = await client.get("/api/me")
        assert me.status_code == 200 and me.json()["github"] == "reconnect"
        assert len(app.state.auth.access) == 0
        assert len(app.state.repo_list) == 0
        assert (await client.get(f"/api/sessions/{shared.id}")).status_code == 404
        assert (await client.get("/api/sessions")).json() == []
        assert (await client.get("/api/me/inaccessible-sessions")).json() == []
        assert (
            await db.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE user_id = :user"), {"user": user.id}
            )
            == 1
        )


@pytest.mark.parametrize("failure", ["refused", "expired", "save"])
async def test_linked_refresh_failures_reconnect_and_hide_shared_repos(
    app: FastAPI,
    db: AsyncSession,
    make_session: MakeSession,
    sign_up: SignUp,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    user = await linked_user(db, app)
    assert user is not None
    owner = await sign_up(app.state.auth, "bob")
    shared = await make_session(owner, repo_id=PUBLIC, shared=True)
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, user.id)
        assert (await client.get(f"/api/sessions/{shared.id}")).status_code == 200
        assert (await client.get("/api/repos")).status_code == 200
        assert len(app.state.auth.access) > 0
        assert len(app.state.repo_list) > 0

        await db.execute(
            text("UPDATE github_tokens SET access_expires_at = :expiry WHERE user_id = :user"),
            {"expiry": app.state.auth.now(), "user": user.id},
        )
        if failure == "expired":
            await db.execute(
                text("UPDATE github_tokens SET refresh_expires_at = :expiry WHERE user_id = :user"),
                {"expiry": app.state.auth.now() - timedelta(seconds=1), "user": user.id},
            )
        await db.commit()
        if failure == "refused":

            async def refused(_token: Any) -> Any:
                raise GitHubAuthError("refused")

            monkeypatch.setattr(gh_of(app), "refresh", refused)
        if failure == "save":

            async def rejected(*_args: Any, **_kwargs: Any) -> None:
                raise ValueError("invalid refreshed token")

            monkeypatch.setattr(auth_store, "save_tokens", rejected)

        result = await client.get("/api/repos")
        assert result.status_code == 200
        assert result.json()["github"] == "reconnect"
        assert result.json()["repos"] == []
        assert len(app.state.auth.access) == 0
        assert len(app.state.repo_list) == 0
        assert (await client.get("/api/me")).json()["github"] == "reconnect"
        assert (await client.get(f"/api/sessions/{shared.id}")).status_code == 404
        assert (await client.get("/api/me/inaccessible-sessions")).json() == []
        assert (
            await db.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE user_id = :user"), {"user": user.id}
            )
            == 1
        )


async def test_stale_github_only_object_after_link_does_not_sign_out(
    app: FastAPI, db: AsyncSession
) -> None:
    gh = gh_of(app)
    tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
    info = await gh.get_user(tokens.access_token)
    stale = await auth_store.upsert_user(db, info, default_model="mock")
    await auth_store.save_tokens(db, app.state.auth.key, stale.id, tokens)
    async with AsyncExitStack() as stack:
        client = await client_for_user(stack, app, db, stale.id)
        await auth_store.link_identity(
            db, stale.id, "google", "google-stale-test", "x@example.test", None
        )
        await drop_tokens(db, stale.id)
        me = await client.get("/api/me")
        assert me.status_code == 200
        assert me.json()["google"] is True
        assert me.json()["github"] == "reconnect"
        assert (
            await db.scalar(
                text("SELECT count(*) FROM auth_sessions WHERE user_id = :user"), {"user": stale.id}
            )
            == 1
        )


async def test_github_only_parallel_failed_token_requests_both_clear_cookie(
    app: FastAPI, test_database: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker

    async def independent_db() -> AsyncIterator[AsyncSession]:
        async with maker() as db:
            yield db

    app.dependency_overrides[sessions.get_db] = independent_db
    gh = gh_of(app)
    gate_barrier = asyncio.Barrier(2)
    original_gate = auth_store.end_if_github_only

    async def wait_for_both_gates(
        db: AsyncSession, user_id: UUID, *, end_sessions: bool = True
    ) -> bool:
        if end_sessions:
            await gate_barrier.wait()
        return await original_gate(db, user_id, end_sessions=end_sessions)

    monkeypatch.setattr(auth_store, "end_if_github_only", wait_for_both_gates)
    user_id: UUID | None = None
    try:
        async with maker() as db:
            tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
            info = await gh.get_user(tokens.access_token)
            user = await auth_store.upsert_user(db, info, default_model="mock")
            user_id = user.id
            await auth_store.save_tokens(db, app.state.auth.key, user.id, tokens)
            await drop_tokens(db, user.id)
            cookie_values = [secrets.token_urlsafe(32), secrets.token_urlsafe(32)]
            for cookie in cookie_values:
                await auth_store.create_auth_session(db, hash_cookie(cookie), user.id)
        async with AsyncExitStack() as stack:
            clients = []
            for cookie in cookie_values:
                client = await stack.enter_async_context(
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
                    )
                )
                client.cookies.set("ahoy_sid", cookie)
                clients.append(client)
            one, two = await asyncio.wait_for(
                asyncio.gather(*(client.get("/api/repos") for client in clients)), timeout=5
            )
            for response in (one, two):
                assert response.status_code == 401
                assert response.headers["set-cookie"].startswith("ahoy_sid=")
                assert "Max-Age=0" in response.headers["set-cookie"]
    finally:
        if user_id is not None:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()


@pytest.mark.parametrize("failure", ["missing", "decrypt", "refused", "expired", "save"])
@pytest.mark.parametrize("entrypoint", ["signed-in", "repo-access", "repos"])
async def test_github_only_token_failures_clear_cookie_at_repos_and_repo_access(
    app: FastAPI,
    db: AsyncSession,
    make_session: MakeSession,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    entrypoint: str,
) -> None:
    gh = gh_of(app)
    tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
    info = await gh.get_user(tokens.access_token)
    user = await auth_store.upsert_user(db, info, default_model="mock")
    await auth_store.save_tokens(db, app.state.auth.key, user.id, tokens)
    session = await make_session(user, repo_id=PUBLIC, shared=True)
    if failure == "missing":
        await drop_tokens(db, user.id)
    elif failure == "decrypt":
        await db.execute(
            text("UPDATE github_tokens SET access_token_enc = :cipher WHERE user_id = :user"),
            {"cipher": b"x" * 32, "user": user.id},
        )
        await db.commit()
    else:
        now = app.state.auth.now()
        await db.execute(
            text("UPDATE github_tokens SET access_expires_at = :expiry WHERE user_id = :user"),
            {"expiry": now, "user": user.id},
        )
        if failure == "expired":
            await db.execute(
                text("UPDATE github_tokens SET refresh_expires_at = :expiry WHERE user_id = :user"),
                {"expiry": now - timedelta(seconds=1), "user": user.id},
            )
        await db.commit()
        if failure == "refused":

            async def refused(_token: Any) -> Any:
                raise GitHubAuthError("refused")

            monkeypatch.setattr(gh, "refresh", refused)
        if failure == "save":

            async def rejected(*_args: Any, **_kwargs: Any) -> None:
                raise ValueError("invalid refreshed token")

            monkeypatch.setattr(auth_store, "save_tokens", rejected)

    if entrypoint == "repo-access":
        assert session.installation_id is not None
        with pytest.raises(HTTPException) as info:
            await authz.check_repo_access(app.state.auth, db, user, PUBLIC, session.installation_id)
        assert info.value.status_code == 401
        assert (info.value.headers or {})["set-cookie"].startswith("ahoy_sid=")
    else:
        async with AsyncExitStack() as stack:
            client = await client_for_user(stack, app, db, user.id)
            endpoint = "/api/me" if entrypoint == "signed-in" else "/api/repos"
            response = await client.get(endpoint)
        assert response.status_code == 401
        assert response.headers["set-cookie"].startswith("ahoy_sid=")
        assert "Max-Age=0" in response.headers["set-cookie"]


@pytest.mark.parametrize("order", ["link-first", "gate-first"])
async def test_link_and_gating_commit_orders_preserve_signed_in_linked_user(
    app: FastAPI,
    test_database: Any,
    monkeypatch: pytest.MonkeyPatch,
    order: str,
) -> None:
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker
    gh = gh_of(app)
    token_pair = await gh.exchange_code(gh.issue_code("alice"), "", "")
    info = await gh.get_user(token_pair.access_token)
    user_id: UUID | None = None
    try:
        async with maker() as db:
            user = await auth_store.upsert_user(db, info, default_model="mock")
            user_id = user.id
            cookie = secrets.token_urlsafe(32)
            await auth_store.create_auth_session(db, hash_cookie(cookie), user.id)

        if order == "link-first":
            entered = asyncio.Event()
            resume = asyncio.Event()
            real_gate = auth_store.end_if_github_only

            async def paused_gate(
                db: AsyncSession, uid: UUID, *, end_sessions: bool = True
            ) -> bool:
                if end_sessions:
                    entered.set()
                    await resume.wait()
                return await real_gate(db, uid, end_sessions=end_sessions)

            monkeypatch.setattr(auth_store, "end_if_github_only", paused_gate)
            async with maker() as gate_db:
                check = asyncio.create_task(deps.github_token(app.state.auth, gate_db, user))
                await asyncio.wait_for(entered.wait(), timeout=5)
                async with maker() as link_db:
                    await link_db.execute(
                        select(UserRow.id).where(UserRow.id == user.id).with_for_update()
                    )
                    await auth_store.link_identity(
                        link_db, user.id, "google", "link-first-sub", "a@example.test", None
                    )
                    await link_db.commit()
                resume.set()
                assert await check is None
        else:
            gate_committing = asyncio.Event()
            release_gate = asyncio.Event()
            link_started = asyncio.Event()
            link_completed = asyncio.Event()
            async with maker() as gate_db:
                real_gate = auth_store.end_if_github_only

                async def hold_gate_commit(
                    db: AsyncSession, uid: UUID, *, end_sessions: bool = True
                ) -> bool:
                    if not end_sessions:
                        return await real_gate(db, uid, end_sessions=False)
                    original_commit = db.commit

                    async def held_commit() -> None:
                        gate_committing.set()
                        await release_gate.wait()
                        await original_commit()

                    monkeypatch.setattr(db, "commit", held_commit)
                    return await real_gate(db, uid, end_sessions=True)

                monkeypatch.setattr(auth_store, "end_if_github_only", hold_gate_commit)

                async def gating_request() -> int:
                    with pytest.raises(HTTPException) as info:
                        await deps.github_token(app.state.auth, gate_db, user)
                    return info.value.status_code

                async def linking_request() -> None:
                    async with maker() as link_db:
                        link_started.set()
                        await link_db.execute(
                            select(UserRow.id).where(UserRow.id == user.id).with_for_update()
                        )
                        await auth_store.link_identity(
                            link_db,
                            user.id,
                            "google",
                            "gate-first-sub",
                            "a@example.test",
                            None,
                        )
                        await link_db.commit()
                    link_completed.set()

                check = asyncio.create_task(gating_request())
                await asyncio.wait_for(gate_committing.wait(), timeout=5)
                link = asyncio.create_task(linking_request())
                await asyncio.wait_for(link_started.wait(), timeout=5)
                async with maker() as probe_db:
                    locked = (
                        await probe_db.execute(
                            select(UserRow.id)
                            .where(UserRow.id == user.id)
                            .with_for_update(skip_locked=True)
                        )
                    ).scalar_one_or_none()
                assert locked is None
                assert not link_completed.is_set()
                release_gate.set()
                assert await check == 401
                await link
            async with maker() as link_db:
                # Link confirmation rotates/reopens the cookie after its commit.
                cookie = secrets.token_urlsafe(32)
                await auth_store.create_auth_session(link_db, hash_cookie(cookie), user.id)

        async with maker() as check_db:
            fresh = await deps._signed_in(app.state.auth, check_db, cookie)
            assert fresh.google_sub is not None
            assert (
                await check_db.scalar(
                    text("SELECT count(*) FROM auth_sessions WHERE user_id = :user"),
                    {"user": user.id},
                )
                == 1
            )
    finally:
        if user_id is not None:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()


async def test_sse_guard_closes_when_access_fails_at_next_recheck(env: Any) -> None:
    from test_api_steer import WAIT, Gate, done, kinds, list_dir, parse_sse, steer, subscribe, until

    env.app.state.sse_recheck_s = 0.05
    owner_client = await env.client("alice")
    viewer_client = await env.client("bob")
    owner = await env.user(owner_client)
    viewer = await env.user(viewer_client)
    async with env.sm() as db:
        await auth_store.link_identity(
            db, viewer.id, "google", "sse-viewer-google", "bob@example.test", None
        )
        await db.commit()

    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("hold for access recheck", list_dir(), gate)
    step_response = await steer(owner_client, session.id, overview.id, "hold for access recheck")
    step_id = UUID(step_response.json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    assert (await viewer_client.get(f"/api/sessions/{session.id}")).status_code == 200
    key = (viewer.id, session.repo_id, session.installation_id)
    assert env.app.state.auth.access.cached(key) is True
    stream = subscribe(env, viewer_client, step_id)
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 1)

    async with env.sm() as db:
        await drop_tokens(db, viewer.id)
    me = await viewer_client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["google"] is True
    assert me.json()["github"] == "reconnect"
    assert env.app.state.auth.access.cached(key) is None

    response = await done(stream)
    events = parse_sse(response.text)
    assert response.status_code == 200
    assert [event for event, _event_id in kinds(events)] == ["status", "tool_done"]
    assert env.app.state.bus.subscriber_count(step_id) == 0
    gate.release.set()
