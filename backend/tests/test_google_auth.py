"""T62: Google-only sign-in, document use, and provider discovery."""

import asyncio
import base64
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.app import create_app
from ahoy.auth import crypto, sessions
from ahoy.auth.sessions import AuthState
from ahoy.config import Settings
from ahoy.runner import ExtractResult
from ahoy.sources.fetch import MockFetcher
from ahoy.sources.models import ExtractedDocument, Paragraph, Section
from ahoy.store import auth as auth_store
from ahoy.store.models import GitHubTokensRow
from conftest import GitHubCalls, SameSession

ORIGIN = "http://127.0.0.1:5173"
CSRF = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}
BOUNDARY = "googlefixtureboundary"
PDF = b"%PDF-1.7\n" + b"0" * 2048


class StubExtractor:
    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult:
        text = "A short source for testing a Google-only document session. " * 10
        kind = "pdf" if original_path.endswith(".pdf") else "html"
        section = Section(
            id="p1" if kind == "pdf" else "s1",
            title="Source",
            paragraphs=[Paragraph(n=1, text=text)],
        )
        result = ExtractedDocument(
            extractor="pypdf/1.0" if kind == "pdf" else "trafilatura/1.0",
            title="Google source",
            sections=[section],
            char_count=len(text),
        )
        return ExtractResult(
            exit_code=0,
            stdout_b64=base64.b64encode(result.model_dump_json().encode()).decode(),
            timed_out=False,
            duration_ms=1,
        )


def make_google_app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        repo_cache_dir=str(tmp_path / "cache"),
        doc_store_dir=str(tmp_path / "docs"),
        google_client_id="mock-google-client",
        google_client_secret="mock-google-secret",
    )
    app = create_app(settings, "mock", "mock", "mock")

    async def override() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[sessions.get_db] = override
    auth: AuthState = app.state.auth
    auth.sessionmaker = SameSession(db).maker()
    app.state.preparer.fetcher = MockFetcher(settings)
    app.state.preparer.extractor = StubExtractor()
    return app


@pytest.fixture
def google_app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    return make_google_app(db, tmp_path)


async def client_for(stack: AsyncExitStack, app: FastAPI) -> httpx.AsyncClient:
    return await stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    )


async def sign_in_google(client: httpx.AsyncClient, user: str = "carol") -> None:
    response = await client.get("/auth/mock/login", params={"user": user, "provider": "google"})
    assert response.status_code == 303, response.text


@pytest.mark.db
async def test_google_only_user_has_no_github_tokens_or_calls(
    google_app: FastAPI, db: AsyncSession
) -> None:
    calls = GitHubCalls(google_app)
    async with AsyncExitStack() as stack:
        client = await client_for(stack, google_app)
        await sign_in_google(client)
        me = (await client.get("/api/me")).json()
        assert me["github"] == "none" and me["google"] is True
        assert me["avatar_url"] is None
        assert (await client.get("/api/sessions")).status_code == 200
    user = await auth_store.user_by_google_sub(db, "g-carol")
    assert user is not None
    assert (
        await db.scalar(select(GitHubTokensRow.user_id).where(GitHubTokensRow.user_id == user.id))
        is None
    )
    assert calls.names == []


@pytest.mark.db
async def test_google_only_user_can_create_and_steer_link_and_upload(
    google_app: FastAPI,
) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, google_app)
        await sign_in_google(client)
        assert (await client.post("/api/me/document-notice", headers=CSRF)).status_code == 204
        upload_body = (
            (
                f"--{BOUNDARY}\r\n"
                'Content-Disposition: form-data; name="file"; filename="notes.pdf"\r\n'
                "Content-Type: application/pdf\r\n\r\n"
            ).encode()
            + PDF
            + f"\r\n--{BOUNDARY}--\r\n".encode()
        )
        for source in ("link", "upload"):
            if source == "link":
                response = await client.post(
                    "/api/sessions",
                    headers=CSRF,
                    json={
                        "source": {
                            "kind": "web_url",
                            "url": "https://example.com/article",
                        }
                    },
                )
            else:
                response = await client.post(
                    "/api/sessions/upload",
                    content=upload_body,
                    headers=CSRF | {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"},
                )
            assert response.status_code == 201, response.text
            session_id = UUID(response.json()["id"])
            preparer = google_app.state.preparer
            while preparer.tasks:
                await asyncio.gather(*list(preparer.tasks))
            await google_app.state.runner.drain()
            session = (await client.get(f"/api/sessions/{session_id}")).json()
            assert session["status"] == "ready"
            intake = await client.post(f"/api/sessions/{session_id}/intake", headers=CSRF, json={})
            assert intake.status_code == 201, intake.text
            await google_app.state.runner.drain()
            detail = (await client.get(f"/api/sessions/{session_id}")).json()
            waypoint = next(node for node in detail["nodes"] if node["kind"] == "waypoint")
            steered = await client.post(
                f"/api/sessions/{session_id}/steer",
                headers=CSRF,
                json={"parent_id": waypoint["id"], "wedge": "deeper", "instruction": "Continue"},
            )
            assert steered.status_code == 201, steered.text
            await google_app.state.runner.drain()
            final = (await client.get(f"/api/sessions/{session_id}")).json()
            steered_nodes = [
                node for node in final["nodes"] if node["step_id"] == steered.json()["step_id"]
            ]
            assert any(node["kind"] == "waypoint" for node in steered_nodes), steered_nodes


@pytest.mark.db
async def test_auth_providers_is_public_and_reports_google(google_app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        client = await client_for(stack, google_app)
        response = await client.get("/auth/providers")
        assert response.status_code == 200
        assert response.json() == {"github": True, "google": True}
        assert "max-age=300" in response.headers["cache-control"]
