"""T63: confirmed identity links, reconnect and token compare-and-swap races."""

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool
from starlette.requests import Request

from ahoy.app import create_app
from ahoy.auth import crypto, deps, github_oauth, linking, sessions
from ahoy.auth.sessions import AuthState, hash_cookie
from ahoy.config import Settings
from ahoy.store import auth as auth_store
from ahoy.store import webhooks as store_webhooks
from ahoy.store.db import make_engine, make_sessionmaker
from ahoy.store.models import AuthSessionRow, GitHubTokensRow, UserRow
from conftest import SameSession
from test_api_repos import CSRF, ORIGIN, gh_of

pytestmark = pytest.mark.db


@pytest.fixture
def app(db: AsyncSession, tmp_path: Any) -> FastAPI:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        google_client_id="mock-google-client",
        google_client_secret="mock-google-secret",
        repo_cache_dir=str(tmp_path / "cache"),
        doc_store_dir=str(tmp_path / "docs"),
    )
    app = create_app(settings, "mock", "mock", "mock")

    async def override() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[sessions.get_db] = override
    app.state.auth.sessionmaker = SameSession(db).maker()
    return app


async def client_for(stack: AsyncExitStack, app: FastAPI) -> httpx.AsyncClient:
    return await stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    )


async def sign_in(client: httpx.AsyncClient, user: str, provider: str) -> UUID:
    response = await client.get("/auth/mock/login", params={"user": user, "provider": provider})
    assert response.status_code == 303, response.text
    return UUID((await client.get("/api/me")).json()["id"])


async def begin_link(client: httpx.AsyncClient, provider: str) -> str:
    response = await client.post(f"/auth/{provider}/link", headers=CSRF)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"authorize_url"}
    return response.json()["authorize_url"]


async def finish_mock_authorize(
    client: httpx.AsyncClient, authorize_url: str, *, user: str | None = None
) -> httpx.Response:
    query = parse_qs(urlsplit(authorize_url).query)
    if user is not None:
        query["user"] = [user]
    params = {key: value[0] for key, value in query.items()}
    mock = await client.get("/auth/mock/authorize", params=params)
    assert mock.status_code == 302, mock.text
    callback = urlsplit(mock.headers["location"])
    return await client.get(f"{callback.path}?{callback.query}")


async def user_rows(db: AsyncSession, user_id: UUID) -> Any:
    return (
        await db.execute(
            select(UserRow.github_id, UserRow.google_sub, UserRow.google_email).where(
                UserRow.id == user_id
            )
        )
    ).one()


async def test_google_user_confirms_github_without_preconfirm_database_write(
    app: FastAPI, db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="ahoy.auth")
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        user_id = await sign_in(client, "carol", "google")
        original_cookie = client.cookies.get(sessions.SESSION_COOKIE_DEV)
        before_user = await user_rows(db, user_id)
        before_tokens = await db.scalar(
            select(GitHubTokensRow.user_id).where(GitHubTokensRow.user_id == user_id)
        )
        authorize = await begin_link(client, "github")
        callback = await finish_mock_authorize(client, authorize, user="dave")

        assert callback.status_code == 303
        assert callback.headers["location"] == "/settings/link"
        assert await user_rows(db, user_id) == before_user
        assert (
            await db.scalar(
                select(GitHubTokensRow.user_id).where(GitHubTokensRow.user_id == user_id)
            )
            == before_tokens
        )
        assert app.state.auth.pending_links
        pending_entry = next(iter(app.state.auth.pending_links.values()))
        github_tokens = pending_entry["github_tokens"]
        token_values = {
            github_tokens.access_token.get_secret_value(),
            github_tokens.refresh_token.get_secret_value(),
        }
        link_cookie = client.cookies.get(sessions.LINK_COOKIE_DEV)
        assert link_cookie and link_cookie.split(".", 1)[0] in app.state.auth.pending_links
        pending = await client.get("/auth/link/pending")
        assert pending.status_code == 200
        assert pending.json() == {"provider": "github", "display": "dave"}
        assert all(token not in pending.text for token in token_values)
        assert all(token not in callback.headers.get("set-cookie", "") for token in token_values)

        confirmed = await client.post("/auth/link/confirm", headers=CSRF)
        assert confirmed.status_code == 303
        assert confirmed.headers["location"] == "/settings"
        assert client.cookies.get(sessions.SESSION_COOKIE_DEV) != original_cookie
        assert (
            await db.scalar(
                select(AuthSessionRow.id_hash).where(
                    AuthSessionRow.id_hash == hash_cookie(original_cookie or "")
                )
            )
            is None
        )
        assert await auth_store.get_user(db, user_id) is not None
        linked = await auth_store.get_user(db, user_id)
        assert linked is not None and linked.github_id == 1004
        assert await auth_store.get_tokens(db, app.state.auth.key, user_id) is not None
        clear_header = next(
            header
            for header in confirmed.headers.get_list("set-cookie")
            if header.startswith("ahoy_link=")
        )
        assert "Max-Age=0" in clear_header
        assert "Path=/auth/link" in clear_header
        assert all(token not in confirmed.text for token in token_values)
        assert any("identity_linked provider=github" in record.message for record in caplog.records)
        assert all(
            token not in record.message for token in token_values for record in caplog.records
        )


async def test_linking_github_user_to_google_and_occupied_google_identity(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        github_client = await client_for(stack, app)
        github_user_id = await sign_in(github_client, "alice", "github")
        authorize = await begin_link(github_client, "google")
        callback = await finish_mock_authorize(github_client, authorize, user="dave")
        assert callback.status_code == 303 and callback.headers["location"] == "/settings/link"
        assert (await github_client.get("/auth/link/pending")).json() == {
            "provider": "google",
            "display": "dave@example.test",
        }
        confirmed = await github_client.post("/auth/link/confirm", headers=CSRF)
        assert confirmed.headers["location"] == "/settings"
        linked = await auth_store.get_user(db, github_user_id)
        assert linked is not None and linked.google_sub == "g-dave"

        occupied_client = await client_for(stack, app)
        occupied_id = await sign_in(occupied_client, "bob", "github")
        authorize = await begin_link(occupied_client, "google")
        callback = await finish_mock_authorize(occupied_client, authorize, user="dave")
        assert callback.status_code == 303 and callback.headers["location"] == "/settings/link"
        failed = await occupied_client.post("/auth/link/confirm", headers=CSRF)
        assert failed.status_code == 303
        assert failed.headers["location"] == "/settings?link_error=account_in_use"
        assert (await user_rows(db, occupied_id)).google_sub is None


@pytest.mark.parametrize("order", ["sign-in-first", "confirm-first"])
async def test_github_sign_in_and_link_commits_assign_one_identity(
    app: FastAPI,
    test_database: Any,
    monkeypatch: pytest.MonkeyPatch,
    order: str,
) -> None:
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker
    app.dependency_overrides.pop(sessions.get_db, None)
    paused = asyncio.Event()
    release = asyncio.Event()
    original_link = auth_store.link_identity
    original_upsert = auth_store.upsert_user
    user_ids: set[UUID] = set()

    try:
        async with AsyncExitStack() as stack:
            owner = await client_for(stack, app)
            owner_id = await sign_in(owner, "carol", "google")
            user_ids.add(owner_id)
            authorize = await begin_link(owner, "github")
            callback = await finish_mock_authorize(owner, authorize, user="dave")
            assert callback.headers["location"] == "/settings/link"
            sign_in_client = await client_for(stack, app)

            if order == "sign-in-first":

                async def pause_link(
                    db: AsyncSession,
                    uid: UUID,
                    provider: str,
                    subject: str,
                    login_or_email: str,
                    avatar: str | None,
                ) -> None:
                    paused.set()
                    await release.wait()
                    await original_link(db, uid, provider, subject, login_or_email, avatar)

                monkeypatch.setattr(auth_store, "link_identity", pause_link)
                confirm = asyncio.create_task(owner.post("/auth/link/confirm", headers=CSRF))
                await asyncio.wait_for(paused.wait(), timeout=5)
                dave_id = await sign_in(sign_in_client, "dave", "github")
                user_ids.add(dave_id)
                release.set()
                failed = await asyncio.wait_for(confirm, timeout=5)
                assert failed.headers["location"] == "/settings?link_error=account_in_use"
                assert dave_id != owner_id
                async with maker() as verify_db:
                    assert (await auth_store.get_user(verify_db, owner_id)).github_id is None
                    assert (await auth_store.get_user(verify_db, dave_id)).github_id == 1004
            else:

                async def pause_upsert(db: AsyncSession, info: Any, *, default_model: str) -> Any:
                    paused.set()
                    await release.wait()
                    return await original_upsert(db, info, default_model=default_model)

                monkeypatch.setattr(auth_store, "upsert_user", pause_upsert)
                sign_in_request = asyncio.create_task(sign_in(sign_in_client, "dave", "github"))
                await asyncio.wait_for(paused.wait(), timeout=5)
                confirmed = await owner.post("/auth/link/confirm", headers=CSRF)
                assert confirmed.headers["location"] == "/settings"
                release.set()
                dave_id = await asyncio.wait_for(sign_in_request, timeout=5)
                assert dave_id == owner_id
                async with maker() as verify_db:
                    assert (await auth_store.get_user(verify_db, owner_id)).github_id == 1004
    finally:
        release.set()
        for user_id in user_ids:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()


async def test_link_conflict_cancel_pending_ownership_and_expiry(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        owner = await client_for(stack, app)
        await sign_in(owner, "carol", "google")
        other = await client_for(stack, app)
        await sign_in(other, "erin", "google")
        authorize = await begin_link(owner, "github")
        callback = await finish_mock_authorize(owner, authorize, user="dave")
        assert callback.status_code == 303

        other.cookies.set(
            sessions.LINK_COOKIE_DEV, owner.cookies.get(sessions.LINK_COOKIE_DEV) or ""
        )
        other_pending = await other.get("/auth/link/pending")
        assert other_pending.status_code == 404
        wrong_owner_confirm = await other.post("/auth/link/confirm", headers=CSRF)
        assert wrong_owner_confirm.status_code == 400
        assert (await owner.get("/auth/link/pending")).status_code == 200
        canceled = await owner.post("/auth/link/cancel", headers=CSRF)
        assert canceled.status_code == 204
        assert not app.state.auth.pending_links

        owner.cookies.delete(sessions.LINK_COOKIE_DEV, path="/auth/link")
        assert (await owner.get("/auth/link/pending")).status_code == 400

        unknown_id = secrets.token_urlsafe(32)
        owner.cookies.set(
            sessions.LINK_COOKIE_DEV,
            f"{unknown_id}.{linking._link_signature(app.state.auth, unknown_id)}",
            path="/auth/link",
        )
        assert (await owner.get("/auth/link/pending")).status_code == 400
        assert (await owner.post("/auth/link/confirm", headers=CSRF)).status_code == 400

        owner.cookies.delete(sessions.LINK_COOKIE_DEV, path="/auth/link")
        authorize = await begin_link(owner, "github")
        await finish_mock_authorize(owner, authorize, user="dave")
        origin_only = await owner.post("/auth/link/confirm", headers={"Origin": ORIGIN})
        assert origin_only.status_code == 403
        cancel = await owner.post("/auth/link/cancel", headers=CSRF)
        assert cancel.status_code == 204
        assert not app.state.auth.pending_links

        authorize = await begin_link(owner, "github")
        await finish_mock_authorize(owner, authorize, user="dave")
        entry = next(iter(app.state.auth.pending_links.values()))
        entry["expires"] = app.state.auth.now() - timedelta(seconds=1)
        assert (await owner.get("/auth/link/pending")).status_code == 400
        assert (await owner.post("/auth/link/confirm", headers=CSRF)).status_code == 400


async def test_github_callback_rejects_lone_surrogate_state(app: FastAPI) -> None:
    auth: AuthState = app.state.auth
    state = "valid-state"
    value = github_oauth.encode_preauth(
        auth,
        state,
        "valid-pkce-verifier-with-enough-characters-1234567890",
        int(auth.now().timestamp()) + github_oauth.PREAUTH_TTL_S,
    )
    cookie = f"{sessions.PREAUTH_COOKIE_DEV}={value}"
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": github_oauth.CALLBACK_PATH,
            "headers": [(b"cookie", cookie.encode("ascii"))],
            "query_string": b"",
            "server": ("testserver", 80),
            "scheme": "http",
            "client": ("127.0.0.1", 12345),
        }
    )

    response = await github_oauth.callback(request, auth, code="callback-code", state="\ud800")

    assert response.status_code == 400


async def test_refresh_racing_github_relogin_returns_the_winning_tokens(
    app: FastAPI,
    test_database: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker
    app.dependency_overrides.pop(sessions.get_db, None)
    refresh_started = asyncio.Event()
    allow_refresh_to_finish = asyncio.Event()
    refresh_task: asyncio.Task[Any] | None = None
    user_id: UUID | None = None

    try:
        async with AsyncExitStack() as stack:
            client = await client_for(stack, app)
            user_id = await sign_in(client, "alice", "github")
            async with maker() as setup_db:
                user = await auth_store.get_user(setup_db, user_id)
                assert user is not None
                await setup_db.execute(
                    text("UPDATE github_tokens SET access_expires_at = :now WHERE user_id = :user"),
                    {"now": app.state.auth.now(), "user": user_id},
                )
                await setup_db.commit()

            gh = gh_of(app)
            original_refresh = gh.refresh

            async def paused_refresh(refresh_token: Any) -> Any:
                refresh_started.set()
                await allow_refresh_to_finish.wait()
                return await original_refresh(refresh_token)

            monkeypatch.setattr(gh, "refresh", paused_refresh)

            async def refresh_signed_in_user() -> Any:
                async with maker() as refresh_db:
                    return await deps.github_token(app.state.auth, refresh_db, user)

            refresh_task = asyncio.create_task(refresh_signed_in_user())
            await asyncio.wait_for(refresh_started.wait(), timeout=5)

            relogin_client = await client_for(stack, app)
            relogin = await relogin_client.get(
                "/auth/mock/login", params={"user": "alice", "provider": "github"}
            )
            assert relogin.status_code == 303
            async with maker() as verify_db:
                winning_tokens = await auth_store.get_tokens(verify_db, app.state.auth.key, user_id)
                assert winning_tokens is not None

            allow_refresh_to_finish.set()
            refreshed = await asyncio.wait_for(refresh_task, timeout=5)
            assert refreshed is not None
            assert refreshed.get_secret_value() == winning_tokens.access_token.get_secret_value()
            async with maker() as verify_db:
                assert await auth_store.get_user(verify_db, user_id) is not None
                assert (
                    await verify_db.scalar(
                        select(func.count())
                        .select_from(AuthSessionRow)
                        .where(AuthSessionRow.user_id == user_id)
                    )
                    == 2
                )
    finally:
        allow_refresh_to_finish.set()
        if refresh_task is not None and not refresh_task.done():
            await asyncio.wait_for(refresh_task, timeout=5)
        if user_id is not None:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()


async def test_callback_rejects_link_if_session_user_changed(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        original_id = await sign_in(client, "carol", "google")
        authorize = await begin_link(client, "github")
        query = parse_qs(urlsplit(authorize).query)
        mock = await client.get(
            "/auth/mock/authorize",
            params={key: values[0] for key, values in query.items()},
            follow_redirects=False,
        )
        callback = urlsplit(mock.headers["location"])
        other = await client_for(stack, app)
        await sign_in(other, "erin", "google")
        other.cookies.set(
            sessions.PREAUTH_COOKIE_DEV,
            client.cookies.get(sessions.PREAUTH_COOKIE_DEV) or "",
        )
        changed = await other.get(f"{callback.path}?{callback.query}")
        assert changed.status_code == 400
        assert not app.state.auth.pending_links
        assert (await auth_store.get_user(db, original_id)).github_id is None


async def test_token_save_failure_rolls_back_identity_and_does_not_rotate(
    app: FastAPI, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        user_id = await sign_in(client, "carol", "google")
        old_cookie = client.cookies.get(sessions.SESSION_COOKIE_DEV)
        authorize = await begin_link(client, "github")
        await finish_mock_authorize(client, authorize, user="dave")

        async def reject_save(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("synthetic token save failure")

        monkeypatch.setattr(auth_store, "save_tokens_rows", reject_save)
        failed = await client.post("/auth/link/confirm", headers=CSRF)
        assert failed.status_code == 303
        assert failed.headers["location"] == "/settings?link_error=link_failed"
        assert client.cookies.get(sessions.SESSION_COOKIE_DEV) == old_cookie
        assert (await auth_store.get_user(db, user_id)).github_id is None
        assert (
            await db.scalar(
                select(GitHubTokensRow.user_id).where(GitHubTokensRow.user_id == user_id)
            )
            is None
        )


async def test_link_start_and_pending_routes_require_sign_in(app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        endpoints = [
            ("GET", "/auth/link/pending"),
            ("POST", "/auth/link/confirm"),
            ("POST", "/auth/link/cancel"),
            ("POST", "/auth/github/link"),
            ("POST", "/auth/google/link"),
        ]
        for method, path in endpoints:
            response = await client.request(method, path, headers=CSRF)
            assert response.status_code == 401, (method, path, response.text)


async def test_mock_google_nonce_mismatch_fails_real_callback(app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        await sign_in(client, "carol", "google")
        authorize = await begin_link(client, "google")
        authorize_query = parse_qs(urlsplit(authorize).query)
        mock = await client.get(
            "/auth/mock/authorize",
            params={key: values[0] for key, values in authorize_query.items()},
            follow_redirects=False,
        )
        assert mock.status_code == 302
        callback = urlsplit(mock.headers["location"])
        params = parse_qs(callback.query)
        preauth_name = sessions.preauth_cookie_name(app.state.auth.settings)
        original = client.cookies.get(preauth_name)
        assert original is not None
        payload = github_oauth.decode_preauth(app.state.auth, original, "google")
        assert payload is not None
        changed = github_oauth.encode_preauth(
            app.state.auth,
            payload["state"],
            payload["verifier"],
            payload["exp"],
            provider="google",
            nonce="different-nonce",
            intent="link",
            link_user_id=payload["link_user_id"],
        )
        client.cookies.set(preauth_name, changed)
        failed = await client.get(
            f"{callback.path}?{urlencode({key: values[0] for key, values in params.items()})}"
        )
        assert failed.status_code == 400
        assert not app.state.auth.pending_links


async def test_mock_github_wrong_verifier_fails_real_callback(app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        await sign_in(client, "carol", "google")
        authorize = await begin_link(client, "github")
        authorize_query = parse_qs(urlsplit(authorize).query)
        mock = await client.get(
            "/auth/mock/authorize",
            params={key: values[0] for key, values in authorize_query.items()},
            follow_redirects=False,
        )
        assert mock.status_code == 302
        callback = urlsplit(mock.headers["location"])
        params = parse_qs(callback.query)
        preauth_name = sessions.preauth_cookie_name(app.state.auth.settings)
        original = client.cookies.get(preauth_name)
        assert original is not None
        payload = github_oauth.decode_preauth(app.state.auth, original, "github")
        assert payload is not None
        changed = github_oauth.encode_preauth(
            app.state.auth,
            payload["state"],
            "wrong-verifier-that-is-long-enough-for-pkce-1234567890",
            payload["exp"],
            intent="link",
            link_user_id=payload["link_user_id"],
        )
        client.cookies.set(preauth_name, changed)
        failed = await client.get(
            f"{callback.path}?{urlencode({key: values[0] for key, values in params.items()})}"
        )
        assert failed.status_code == 400
        assert not app.state.auth.pending_links


async def test_link_reconnect_conflict_and_install_bounce(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        github_user_id = await sign_in(client, "alice", "github")
        original_cookie = client.cookies.get(sessions.SESSION_COOKIE_DEV)

        # A linked account with missing tokens is sent to an explicit Connect action.
        await db.execute(
            text("DELETE FROM github_tokens WHERE user_id = :user"), {"user": github_user_id}
        )
        await db.commit()
        direct = await client.get("/auth/github/login", follow_redirects=False)
        assert direct.status_code == 302
        assert direct.headers["location"] == "/settings?connect=github"
        assert client.cookies.get(sessions.SESSION_COOKIE_DEV) == original_cookie

        bounce = await client.get(
            "/auth/github/callback", params={"setup_action": "install"}, follow_redirects=False
        )
        assert bounce.status_code == 302
        assert bounce.headers["location"] == "/settings?connect=github"
        assert client.cookies.get(sessions.SESSION_COOKIE_DEV) == original_cookie

        # Reconnecting the same numeric GitHub id restores tokens without confirmation.
        link = await begin_link(client, "github")
        callback = await finish_mock_authorize(client, link, user="alice")
        assert callback.status_code == 303 and callback.headers["location"] == "/settings"
        assert not app.state.auth.pending_links
        assert await auth_store.get_tokens(db, app.state.auth.key, github_user_id) is not None

        # A different GitHub id reaches confirmation and the set-once update conflicts.
        await db.execute(
            text("DELETE FROM github_tokens WHERE user_id = :user"), {"user": github_user_id}
        )
        await db.commit()
        link = await begin_link(client, "github")
        callback = await finish_mock_authorize(client, link, user="dave")
        assert callback.status_code == 303 and callback.headers["location"] == "/settings/link"
        failed = await client.post("/auth/link/confirm", headers=CSRF)
        assert failed.headers["location"] == "/settings?link_error=link_conflict"
        assert (await auth_store.get_user(db, github_user_id)).github_id == 1001

        # A Google-only account also gets the explicit connect redirect.
        google_client = await client_for(stack, app)
        google_id = await sign_in(google_client, "carol", "google")
        google_cookie = google_client.cookies.get(sessions.SESSION_COOKIE_DEV)
        direct = await google_client.get("/auth/github/login", follow_redirects=False)
        assert direct.status_code == 302
        assert direct.headers["location"] == "/settings?connect=github"
        assert google_client.cookies.get(sessions.SESSION_COOKIE_DEV) == google_cookie
        bounce = await google_client.get(
            "/auth/github/callback", params={"setup_action": "install"}, follow_redirects=False
        )
        assert bounce.headers["location"] == "/settings?connect=github"
        assert google_client.cookies.get(sessions.SESSION_COOKIE_DEV) == google_cookie
        assert (await auth_store.get_user(db, google_id)).github_id is None


async def test_prod_link_cookie_attributes_and_clear_header(app: FastAPI, db: AsyncSession) -> None:
    auth: AuthState = app.state.auth
    auth.settings = auth.settings.model_copy(update={"ahoy_env": "prod"})
    async with AsyncExitStack() as stack:
        client = await client_for(stack, app)
        client.base_url = httpx.URL("https://testserver")
        cookie_value = secrets.token_urlsafe(32)
        user = await auth_store.upsert_google_user(
            db, "prod-link-cookie-test", "cookie@example.test", default_model="mock"
        )
        await auth_store.create_auth_session(db, hash_cookie(cookie_value), user.id)
        client.cookies.set(sessions.SESSION_COOKIE_PROD, cookie_value)
        response = await client.post("/auth/github/link", headers=CSRF)
        assert response.status_code == 200
        preauth = response.headers["set-cookie"]
        assert "__Host-ahoy_preauth=" in preauth
        assert "Secure" in preauth and "HttpOnly" in preauth
        # Callback needs a production-cookie client base URL to send Secure cookies.
        authorize = response.json()["authorize_url"]
        challenge = parse_qs(urlsplit(authorize).query)["code_challenge"][0]
        code = gh_of(app).issue_code("dave", challenge)
        state = parse_qs(urlsplit(authorize).query)["state"][0]
        callback = await client.get("/auth/github/callback", params={"code": code, "state": state})
        assert callback.headers["location"] == "/settings/link"
        link_cookie = next(
            header
            for header in callback.headers.get_list("set-cookie")
            if header.startswith("__Secure-ahoy_link=")
        )
        assert link_cookie.startswith("__Secure-ahoy_link=")
        assert "Secure" in link_cookie and "HttpOnly" in link_cookie
        assert "SameSite=lax" in link_cookie and "Path=/auth/link" in link_cookie
        assert "Domain=" not in link_cookie
        cleared = await client.post("/auth/link/cancel", headers=CSRF)
        header = next(
            item
            for item in cleared.headers.get_list("set-cookie")
            if item.startswith("__Secure-ahoy_link=")
        )
        assert header.startswith("__Secure-ahoy_link=")
        assert "Max-Age=0" in header and "Path=/auth/link" in header
        assert "Domain=" not in header


async def test_refresh_racing_webhook_revocation_does_not_resurrect_tokens(
    app: FastAPI,
    test_database: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker
    user_id: UUID | None = None
    try:
        async with maker() as setup_db:
            google_user = await auth_store.upsert_google_user(
                setup_db, "cas-revocation-user", "cas@example.test", default_model="mock"
            )
            user_id = google_user.id
            await auth_store.link_identity(setup_db, user_id, "github", "1001", "alice", None)
            gh = gh_of(app)
            tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
            await auth_store.save_tokens(setup_db, app.state.auth.key, user_id, tokens)
            await setup_db.execute(
                text("UPDATE github_tokens SET access_expires_at = :now WHERE user_id = :user"),
                {"now": app.state.auth.now(), "user": user_id},
            )
            await setup_db.commit()
            user = await auth_store.get_user(setup_db, user_id)
        assert user is not None

        gh = gh_of(app)
        original_refresh = gh.refresh
        refresh_started = asyncio.Event()
        allow_refresh_to_finish = asyncio.Event()

        async def paused_refresh(refresh_token: Any) -> Any:
            refresh_started.set()
            await allow_refresh_to_finish.wait()
            return await original_refresh(refresh_token)

        monkeypatch.setattr(gh, "refresh", paused_refresh)
        refresh = asyncio.create_task(deps._refresh_locked(app.state.auth, user))
        await asyncio.wait_for(refresh_started.wait(), timeout=5)
        async with maker() as revoke_db:
            result = await store_webhooks.record_revocation(
                revoke_db, f"cas-refresh-{secrets.token_hex(8)}", 1001
            )
            assert result.user_id == user_id
        allow_refresh_to_finish.set()
        assert await asyncio.wait_for(refresh, timeout=5) is None
        async with maker() as verify_db:
            assert await auth_store.get_tokens(verify_db, app.state.auth.key, user_id) is None
    finally:
        if user_id is not None:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()


async def test_stale_cleanup_after_reconnect_preserves_the_new_token_row(
    app: FastAPI,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gh = gh_of(app)
    github_tokens = await gh.exchange_code(gh.issue_code("alice"), "", "")
    info = await gh.get_user(github_tokens.access_token)
    user = await auth_store.upsert_user(db, info, default_model="mock")
    await auth_store.save_tokens(db, app.state.auth.key, user.id, github_tokens)
    old = await auth_store.get_tokens(db, app.state.auth.key, user.id)
    assert old is not None

    await db.execute(
        text("UPDATE github_tokens SET access_token_enc = :cipher WHERE user_id = :user"),
        {"cipher": b"x" * 32, "user": user.id},
    )
    await db.commit()
    cleanup_started = asyncio.Event()
    allow_cleanup = asyncio.Event()
    original_delete = auth_store.delete_tokens_if_nonce

    async def delayed_delete(session: AsyncSession, user_id: UUID, nonce: bytes) -> None:
        cleanup_started.set()
        await allow_cleanup.wait()
        await original_delete(session, user_id, nonce)

    monkeypatch.setattr(auth_store, "delete_tokens_if_nonce", delayed_delete)
    stale_user = await auth_store.get_user(db, user.id)
    assert stale_user is not None
    cleanup = asyncio.create_task(deps.get_github_status(app.state.auth, db, stale_user))
    await asyncio.wait_for(cleanup_started.wait(), timeout=5)
    fresh = await gh.exchange_code(gh.issue_code("alice"), "", "")
    await auth_store.save_tokens(db, app.state.auth.key, user.id, fresh)
    allow_cleanup.set()
    assert await asyncio.wait_for(cleanup, timeout=5) == "reconnect"
    current = await auth_store.get_tokens(db, app.state.auth.key, user.id)
    assert current is not None
    assert current.refresh_token.get_secret_value() == fresh.refresh_token.get_secret_value()


@pytest.mark.parametrize("order", ["gate-first", "confirm-first"])
async def test_http_link_confirm_serializes_with_github_token_loss(
    app: FastAPI,
    test_database: Any,
    monkeypatch: pytest.MonkeyPatch,
    order: str,
) -> None:
    """A real Confirm and token-loss request observe the same user-row lock."""
    engine = make_engine(test_database, poolclass=NullPool)
    maker = make_sessionmaker(engine)
    app.state.auth.sessionmaker = maker
    app.dependency_overrides.pop(sessions.get_db, None)
    row_lock_attempted = asyncio.Event()
    gate_lock_attempted = asyncio.Event()
    sync_engine = engine.sync_engine

    def observe_lock(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        normalized = " ".join(statement.lower().split())
        if "for update" not in normalized or "from users" not in normalized:
            return
        if "select users.id" in normalized:
            row_lock_attempted.set()
        elif "select users.google_sub" in normalized:
            gate_lock_attempted.set()

    event.listen(sync_engine, "before_cursor_execute", observe_lock)
    confirm_locked = asyncio.Event()
    release_confirm = asyncio.Event()
    gate_committing = asyncio.Event()
    release_gate = asyncio.Event()
    original_link_identity = auth_store.link_identity
    original_gate = auth_store.end_if_github_only
    user_id: UUID | None = None

    try:
        async with AsyncExitStack() as stack:
            client = await client_for(stack, app)
            user_id = await sign_in(client, "alice", "github")
            original_cookie = client.cookies.get(sessions.SESSION_COOKIE_DEV)
            authorize = await begin_link(client, "google")
            callback = await finish_mock_authorize(client, authorize, user="dave")
            assert callback.status_code == 303
            assert callback.headers["location"] == "/settings/link"

            async with maker() as setup_db:
                user = await auth_store.get_user(setup_db, user_id)
                assert user is not None
                await setup_db.execute(
                    text("DELETE FROM github_tokens WHERE user_id = :user"),
                    {"user": user_id},
                )
                await setup_db.commit()

            async def held_link_identity(
                db: AsyncSession,
                uid: UUID,
                provider: str,
                subject: str,
                login_or_email: str,
                avatar: str | None,
            ) -> None:
                await original_link_identity(db, uid, provider, subject, login_or_email, avatar)
                confirm_locked.set()
                await release_confirm.wait()

            async def run_gate() -> int | None:
                async with maker() as gate_db:
                    try:
                        await deps.github_token(app.state.auth, gate_db, user)
                    except HTTPException as exc:
                        return exc.status_code
                    return None

            if order == "gate-first":

                async def held_gate(
                    db: AsyncSession,
                    uid: UUID,
                    *,
                    end_sessions: bool = True,
                ) -> bool:
                    if end_sessions:
                        original_commit = db.commit

                        async def wait_to_commit() -> None:
                            gate_committing.set()
                            await release_gate.wait()
                            await original_commit()

                        monkeypatch.setattr(db, "commit", wait_to_commit)
                    return await original_gate(
                        db,
                        uid,
                        end_sessions=end_sessions,
                    )

                monkeypatch.setattr(auth_store, "end_if_github_only", held_gate)
                gate = asyncio.create_task(run_gate())
                await asyncio.wait_for(gate_committing.wait(), timeout=5)
                # Confirm reads the still-live session before it waits on the held user lock.
                confirm = asyncio.create_task(client.post("/auth/link/confirm", headers=CSRF))
                await asyncio.wait_for(row_lock_attempted.wait(), timeout=5)
                assert not confirm.done()
                release_gate.set()
                assert await asyncio.wait_for(gate, timeout=5) == 401
                response = await asyncio.wait_for(confirm, timeout=5)
            else:
                monkeypatch.setattr(auth_store, "link_identity", held_link_identity)
                confirm = asyncio.create_task(client.post("/auth/link/confirm", headers=CSRF))
                await asyncio.wait_for(confirm_locked.wait(), timeout=5)
                gate = asyncio.create_task(run_gate())
                await asyncio.wait_for(gate_lock_attempted.wait(), timeout=5)
                assert not gate.done()
                release_confirm.set()
                response = await asyncio.wait_for(confirm, timeout=5)
                assert response.status_code == 303
                assert await asyncio.wait_for(gate, timeout=5) is None

            if order == "gate-first":
                assert response.status_code == 303
            assert response.headers["location"] == "/settings"
            assert client.cookies.get(sessions.SESSION_COOKIE_DEV) != original_cookie
            async with maker() as verify_db:
                linked = await auth_store.get_user(verify_db, user_id)
                assert linked is not None and linked.google_sub == "g-dave"
                sessions_left = await verify_db.scalar(
                    select(func.count())
                    .select_from(AuthSessionRow)
                    .where(AuthSessionRow.user_id == user_id)
                )
                assert sessions_left == 1
    finally:
        release_gate.set()
        release_confirm.set()
        event.remove(sync_engine, "before_cursor_execute", observe_lock)
        if user_id is not None:
            async with maker() as cleanup_db:
                await auth_store.delete_user(cleanup_db, user_id)
        await engine.dispose()
