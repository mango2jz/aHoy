"""T54: the document API returns only bounded, extracted paragraph text."""

from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.app import create_app
from ahoy.auth import crypto, sessions
from ahoy.auth.sessions import AuthState
from ahoy.config import Settings
from ahoy.harness.schemas import User
from ahoy.sources.models import ExtractedDocument, Paragraph, Section
from ahoy.store import auth as auth_store
from ahoy.store import repo
from conftest import SameSession

ORIGIN = "http://127.0.0.1:5173"
CSRF = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}


@pytest.fixture
def app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        doc_store_dir=str(tmp_path / "docs"),
    )
    app = create_app(settings, "mock", "mock")

    async def override():
        yield db

    app.dependency_overrides[sessions.get_db] = override
    auth: AuthState = app.state.auth
    auth.sessionmaker = SameSession(db).maker()
    return app


async def signed_in(stack: AsyncExitStack, app: FastAPI, name: str) -> httpx.AsyncClient:
    client = await stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    )
    assert (await client.get("/auth/mock/login", params={"user": name})).status_code == 303
    return client


async def seed_document(
    db: AsyncSession,
    app: FastAPI,
    owner: User,
    *,
    upload: bool = False,
):
    session, _root = await repo.create_document_session(
        db, owner_id=owner.id, source_kind="upload_pdf" if upload else "web_url", model="mock"
    )
    paragraphs = [Paragraph(n=1, text="First paragraph"), Paragraph(n=2, text="Second paragraph")]
    section_id = "p1" if upload else "s1"
    extracted = ExtractedDocument(
        extractor="pypdf/5.0.0" if upload else "trafilatura/2.0.0",
        title="Page",
        sections=[Section(id=section_id, title="Intro", paragraphs=paragraphs)],
        char_count=sum(len(p.text) for p in paragraphs),
    )
    store = Path(app.state.auth.settings.doc_store_dir) / str(session.id)
    store.mkdir(parents=True)
    (store / ("original.pdf" if upload else "original.html")).write_bytes(b"ORIGINAL-CANARY")
    (store / "extracted.json").write_text(extracted.model_dump_json(), encoding="utf-8")
    await repo.complete_document(
        db,
        session_id=session.id,
        owner_id=owner.id,
        kind="upload_pdf" if upload else "web_url",
        source_url=None if upload else "https://example.com/private?secret=canary",
        final_url=None if upload else "https://example.com/final",
        file_name="paper.pdf" if upload else None,
        content_type="application/pdf" if upload else "text/html",
        sha256="a" * 64,
        byte_size=12,
        page_count=1 if upload else None,
        title="Page",
        extractor=extracted.extractor,
        char_count=extracted.char_count,
    )
    ready = await repo.get_session(db, session.id)
    assert ready is not None
    return ready


@pytest.mark.db
async def test_document_returns_extracted_range_without_original_or_source_url(
    app: FastAPI,
    db: AsyncSession,
) -> None:
    async with AsyncExitStack() as stack:
        client = await signed_in(stack, app, "alice")
        user = await auth_store.get_user(db, UUID((await client.get("/api/me")).json()["id"]))
        assert user is not None
        session = await seed_document(db, app, user)
        response = await client.get(
            f"/api/sessions/{session.id}/document",
            params={"section": "s1", "start": 2, "end": 2},
        )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.json() == {
        "section": "s1",
        "title": "Intro",
        "start_par": 2,
        "end_par": 2,
        "total_paragraphs": 2,
        "paragraphs": [{"n": 2, "text": "Second paragraph"}],
        "truncated": False,
        "final_url": "https://example.com/final",
    }
    assert "source_url" not in response.text
    assert "secret=canary" not in response.text
    assert "ORIGINAL-CANARY" not in response.text


@pytest.mark.db
async def test_document_rejects_bad_ranges_and_unknown_sections(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        client = await signed_in(stack, app, "alice")
        user = await auth_store.get_user(db, UUID((await client.get("/api/me")).json()["id"]))
        assert user is not None
        session = await seed_document(db, app, user)
        url = f"/api/sessions/{session.id}/document"
        for params in (
            {"section": "s1", "start": 0},
            {"section": "s1", "start": 2, "end": 1},
            {"section": "s1", "start": 1, "end": 3},
        ):
            response = await client.get(url, params=params)
            assert response.status_code == 422, response.text
        response = await client.get(url, params={"section": "s404"})
    assert response.status_code == 404


@pytest.mark.db
async def test_document_caps_response_and_omits_upload_original_link(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        client = await signed_in(stack, app, "alice")
        user = await auth_store.get_user(db, UUID((await client.get("/api/me")).json()["id"]))
        assert user is not None
        session = await seed_document(db, app, user, upload=True)
        store = Path(app.state.auth.settings.doc_store_dir) / str(session.id)
        huge = "x" * 13_000
        extracted = ExtractedDocument(
            extractor="pypdf/5.0.0",
            title="Page",
            sections=[Section(id="p1", title="Intro", paragraphs=[Paragraph(n=1, text=huge)])],
            char_count=len(huge),
        )
        (store / "extracted.json").write_text(extracted.model_dump_json(), encoding="utf-8")
        await db.commit()
        response = await client.get(
            f"/api/sessions/{session.id}/document", params={"section": "p1"}
        )
    assert response.status_code == 200, response.text
    assert len(response.json()["paragraphs"][0]["text"]) == 12_000
    assert response.json()["truncated"] is True
    assert "final_url" not in response.json()
