"""T45: Link and Upload sessions, the document notice, the document store.

Runs the real app (mock provider, mock GitHub) against the test database. The Link fetch
uses the dev/test mock fetcher (or a stub), and extraction a stub extractor in place of the
runner client: no network, no Docker. `mallory` has no GitHub App installation, so her
sessions show that documents need none (success criterion 15, API half).
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import stat
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.api.sessions import Preparer
from ahoy.app import create_app
from ahoy.auth import crypto, sessions
from ahoy.auth.sessions import AuthState
from ahoy.config import Settings
from ahoy.harness.limits import Limits
from ahoy.harness.schemas import ToolTurn
from ahoy.providers.base import Message
from ahoy.providers.mock import MockProvider, demo_script
from ahoy.runner import ExtractResult
from ahoy.runner.docker import KILL_DRAIN_S, run_capture
from ahoy.sources import upload as upload_mod
from ahoy.sources.fetch import Fetched, FetchError, MockFetcher
from ahoy.sources.models import ExtractedDocument, Paragraph, Section
from ahoy.sources.store import INCOMING, SWEEP_GRACE_S, DocStore, stored_html
from ahoy.store import repo
from ahoy.store.db import make_engine
from ahoy.store.models import ClaimEventRow, ClaimRow, DocumentRow, SessionRow
from conftest import SameSession

ORIGIN = "http://127.0.0.1:5173"
CSRF = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}
BOUNDARY = "ahoyboundary1234"
CANARY = "tok-canary-7f3a9c"
LINK = f"https://example.com/paper?token={CANARY}"
PDF = b"%PDF-1.7\n" + b"0" * 2048


# --- helpers ---------------------------------------------------------------------------


def extracted(kind: str) -> ExtractedDocument:
    """A valid extraction result over the 500-character floor."""
    text = "The document explains its subject in enough words to pass the floor. " * 10
    if kind == "pdf":
        sections = [Section(id="p1", title="Page 1", paragraphs=[Paragraph(n=1, text=text)])]
        return ExtractedDocument(
            extractor="pypdf/5.0.0", title="A paper", sections=sections, char_count=len(text)
        )
    sections = [Section(id="s1", title="Intro", paragraphs=[Paragraph(n=1, text=text)])]
    return ExtractedDocument(
        extractor="trafilatura/2.0.0", title="A page", sections=sections, char_count=len(text)
    )


class StubExtractor:
    """Stands in for the runner's `extract` call; records what it was given."""

    def __init__(self, stdout: bytes | None = None) -> None:
        self.stdout = stdout
        self.calls: list[tuple[UUID, str]] = []

    async def extract(self, session_id: UUID, original_path: str) -> ExtractResult:
        self.calls.append((session_id, original_path))
        kind = "pdf" if original_path.endswith(".pdf") else "html"
        out = self.stdout if self.stdout is not None else extracted(kind).model_dump_json().encode()
        return ExtractResult(
            exit_code=0, stdout_b64=base64.b64encode(out).decode(), timed_out=False, duration_ms=1
        )


def make_app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    settings = Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        github_app_slug="ahoy-test-app",
        repo_cache_dir=str(tmp_path / "cache"),
        doc_store_dir=str(tmp_path / "docs"),
    )
    app = create_app(settings, "mock", "mock")

    async def override() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[sessions.get_db] = override
    auth: AuthState = app.state.auth
    auth.sessionmaker = SameSession(db).maker()
    prep: Preparer = app.state.preparer
    prep.fetcher = MockFetcher(settings)
    prep.extractor = StubExtractor()
    return app


@pytest.fixture
def app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    return make_app(db, tmp_path)


def store_of(app: FastAPI) -> DocStore:
    prep: Preparer = app.state.preparer
    return prep.doc_store


async def signed_in(stack: AsyncExitStack, app: FastAPI, name: str) -> httpx.AsyncClient:
    client = await stack.enter_async_context(
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    )
    resp = await client.get("/auth/mock/login", params={"user": name})
    assert resp.status_code == 303, resp.text
    return client


async def settle(app: FastAPI) -> None:
    prep: Preparer = app.state.preparer
    while prep.tasks:
        await asyncio.gather(*list(prep.tasks))
    await app.state.runner.drain()


def multipart(data: bytes, filename: str = "paper.pdf", ctype: str = "application/pdf") -> bytes:
    return (
        (
            f"--{BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {ctype}\r\n\r\n"
        ).encode()
        + data
        + f"\r\n--{BOUNDARY}--\r\n".encode()
    )


UPLOAD_HEADERS = CSRF | {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"}


async def post_upload(client: httpx.AsyncClient, body: Any) -> httpx.Response:
    return await client.post("/api/sessions/upload", content=body, headers=UPLOAD_HEADERS)


async def post_link(client: httpx.AsyncClient, url: str = LINK) -> httpx.Response:
    return await client.post(
        "/api/sessions", json={"source": {"kind": "web_url", "url": url}}, headers=CSRF
    )


async def ack(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/me/document-notice", headers=CSRF)
    assert resp.status_code == 204


async def count(db: AsyncSession, column: Any, *where: Any) -> int:
    n = (await db.execute(select(func.count()).select_from(column.table).where(*where))).scalar()
    await db.commit()
    return int(n or 0)


async def chunks(data: bytes, size: int, seen: list[int]) -> AsyncIterator[bytes]:
    for start in range(0, len(data), size):
        seen.append(start)
        yield data[start : start + size]


# --- uploads (unit) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\boot.ini", "boot.ini"),
        ("a/b/../paper\x00\x1b[31m.pdf", "paper[31m.pdf"),
        ("rtl‮FDP.exe", "rtlFDP.exe"),
        ("..", upload_mod.FALLBACK_NAME),
        ("", upload_mod.FALLBACK_NAME),
        (None, upload_mod.FALLBACK_NAME),
        ("x" * 500 + ".pdf", "x" * 200),
    ],
)
def test_file_name_sanitised(raw: str | None, want: str) -> None:
    assert upload_mod.sanitize_file_name(raw) == want


async def test_receive_pdf_writes_and_hashes(tmp_path: Path) -> None:
    got = await upload_mod.receive_pdf(
        chunks(multipart(PDF, "../../x/My\x07 paper.pdf"), 7, []),
        f"multipart/form-data; boundary={BOUNDARY}",
        tmp_path,
    )
    assert got.path.read_bytes() == PDF
    assert got.size == len(PDF)
    assert got.sha256 == hashlib.sha256(PDF).hexdigest()
    assert got.file_name == "My paper.pdf"


async def test_non_pdf_bytes_refused_despite_pdf_content_type(tmp_path: Path) -> None:
    with pytest.raises(upload_mod.UploadError) as err:
        await upload_mod.receive_pdf(
            chunks(multipart(b"<html>not a pdf</html>" * 10), 1024, []),
            f"multipart/form-data; boundary={BOUNDARY}",
            tmp_path,
        )
    assert err.value.reason == "unsupported_type"


async def test_25_mb_body_cut_off_while_streaming(tmp_path: Path) -> None:
    body = multipart(b"%PDF-" + b"0" * (25 * 1024 * 1024))
    seen: list[int] = []
    with pytest.raises(upload_mod.UploadError) as err:
        await upload_mod.receive_pdf(
            chunks(body, 64 * 1024, seen), f"multipart/form-data; boundary={BOUNDARY}", tmp_path
        )
    assert err.value.reason == "too_large"
    read = len(seen) * 64 * 1024
    assert read <= upload_mod.MAX_PDF_BYTES + 2 * 64 * 1024 < len(body)  # stopped early
    assert (tmp_path / "original.pdf").stat().st_size <= upload_mod.MAX_PDF_BYTES


@pytest.mark.parametrize(
    ("body", "ctype"),
    [
        (multipart(PDF), "application/pdf"),  # not multipart
        (multipart(PDF), "multipart/form-data"),  # no boundary
        (multipart(PDF).replace(b'name="file"', b'name="other"'), None),
        (multipart(PDF).replace(b'; filename="paper.pdf"', b""), None),
        (multipart(PDF) + multipart(PDF), None),  # a second part after the end is ignored
        (multipart(PDF)[:-20], None),  # truncated
    ],
)
async def test_malformed_uploads(tmp_path: Path, body: bytes, ctype: str | None) -> None:
    content_type = ctype or f"multipart/form-data; boundary={BOUNDARY}"
    try:
        await upload_mod.receive_pdf(chunks(body, 512, []), content_type, tmp_path)
    except upload_mod.UploadError as exc:
        assert exc.reason == "bad_upload"
    else:
        # Only the trailing junk after the closing boundary may be accepted.
        assert body.startswith(multipart(PDF)) and len(body) == 2 * len(multipart(PDF))


async def test_two_file_parts_refused(tmp_path: Path) -> None:
    two = (
        (
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n'
        ).encode()
        + PDF
        + (
            f"\r\n--{BOUNDARY}\r\n"
            'Content-Disposition: form-data; name="file"; filename="b.pdf"\r\n\r\n'
        ).encode()
        + PDF
        + f"\r\n--{BOUNDARY}--\r\n".encode()
    )
    with pytest.raises(upload_mod.UploadError) as err:
        await upload_mod.receive_pdf(
            chunks(two, 4096, []), f"multipart/form-data; boundary={BOUNDARY}", tmp_path
        )
    assert err.value.reason == "bad_upload"


# --- store (unit) ------------------------------------------------------------------------


def _age(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t))


def test_retention_sweep(tmp_path: Path) -> None:
    store = DocStore(tmp_path / "docs")
    keep = UUID("00000000-0000-4000-8000-000000000001")
    orphan = UUID("00000000-0000-4000-8000-000000000002")
    young = UUID("00000000-0000-4000-8000-000000000003")
    for sid in (keep, orphan, young):
        store.write_original(sid, "pdf", PDF)
    store.make_read_only(orphan)  # a read-only directory is still removed
    old_in = store.new_incoming()
    (old_in / "original.pdf").write_bytes(PDF)
    new_in = store.new_incoming()
    other = store.root / "not-a-session"
    other.mkdir()
    for path in (store.session_dir(keep), store.session_dir(orphan), old_in, other):
        _age(path, SWEEP_GRACE_S + 60)

    assert store.sweep({keep}) == 2
    assert store.session_dir(keep).is_dir()
    assert not store.session_dir(orphan).exists()
    assert store.session_dir(young).is_dir()  # younger than the grace period
    assert not old_in.exists() and new_in.is_dir()
    assert other.is_dir()  # not a session id: never touched


def test_sweep_never_follows_a_symlinked_incoming(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    victim = outside / "victim"
    victim.mkdir(parents=True)
    (victim / "keep.txt").write_bytes(b"x")
    _age(victim, SWEEP_GRACE_S + 60)
    store = DocStore(tmp_path / "docs")
    store.root.mkdir()
    (store.root / INCOMING).symlink_to(outside, target_is_directory=True)
    assert store.sweep(set()) == 0
    assert (victim / "keep.txt").read_bytes() == b"x"


def test_remove_never_chmods_through_a_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o500)
    store = DocStore(tmp_path / "docs")
    sid = UUID("00000000-0000-4000-8000-00000000000b")
    store.write_original(sid, "pdf", PDF)
    # A read-only directory two levels down: removing its link goes through the retry.
    inner = store.session_dir(sid) / "sub" / "inner"
    inner.mkdir(parents=True)
    (inner / "link").symlink_to(outside, target_is_directory=True)
    os.chmod(inner, 0o500)
    store.make_read_only(sid)
    store.remove(sid)
    assert not store.session_dir(sid).exists()
    assert outside.is_dir() and stat.S_IMODE(outside.stat().st_mode) == 0o500
    os.chmod(outside, 0o700)


def test_read_only_after_extraction_and_remove(tmp_path: Path) -> None:
    store = DocStore(tmp_path / "docs")
    sid = UUID("00000000-0000-4000-8000-000000000009")
    path = store.write_original(sid, "html", b"<p>x</p>")
    store.make_read_only(sid)
    assert not os.access(path, os.W_OK)
    with pytest.raises(PermissionError):
        (store.session_dir(sid) / "new").write_bytes(b"x")
    store.remove(sid)
    assert not store.session_dir(sid).exists()
    store.remove(sid)  # missing is fine


def test_non_utf8_html_stored_as_utf8() -> None:
    body = "<html><body><p>Café crème</p></body></html>".encode("latin-1")
    fetched = Fetched(
        final_url="https://example.com/",
        kind="html",
        content_type="text/html",
        body=body,
        sha256=hashlib.sha256(body).hexdigest(),
        charset="iso-8859-1",
    )
    assert stored_html(fetched).decode("utf-8") == body.decode("latin-1")
    plain = Fetched("https://e/", "html", "text/html", b"<p>ok</p>", "x")
    assert stored_html(plain) == b"<p>ok</p>"


# --- mock provider, runner drain (unit) -----------------------------------------------------


def test_demo_script_uses_doc_tools_for_documents() -> None:
    script = demo_script("[[shell: ls]]", None, "intake")
    tools = [t.tool for t in script.document if isinstance(t, ToolTurn)]
    assert tools == ["outline"]
    assert "shell" in [t.tool for t in script if isinstance(t, ToolTurn)]
    answer = script.document[-1].model_dump()
    assert all(c["refs"] == [] for c in answer["intake"]["claims"])


async def test_mock_provider_switches_to_document_script() -> None:
    from ahoy.harness.context import data_block
    from ahoy.harness.schemas import AnyTurnModel

    provider = MockProvider(demo_script("", "ls -la", "overview"))
    doc_ctx = [
        Message(role="system", text="sys"),
        Message(role="user", text="Outline:\n" + data_block("document_map", "s1 Intro (1 ¶)")),
    ]
    first = await provider.next_turn(doc_ctx, AnyTurnModel)
    assert isinstance(first, ToolTurn) and first.tool == "outline"
    second = await provider.next_turn(doc_ctx, AnyTurnModel)
    assert not isinstance(second, ToolTurn)  # the answer: never a shell call


async def test_mock_document_answer_cites_a_passage_it_read() -> None:
    """The mock reads the outline's first section and cites a verbatim quote of it, so the
    harness marks the DocRef valid (the E2E reaches the text viewer through it)."""
    import json

    from ahoy.harness.context import data_block
    from ahoy.harness.schemas import AnswerTurn, AnyTurnModel
    from ahoy.sources import doc_tools

    doc = extracted("html")
    provider = MockProvider(demo_script("", None, "overview"))
    ctx = [
        Message(role="system", text="sys"),
        Message(role="user", text="Outline:\n" + data_block("document_map", "s1 Intro")),
    ]

    def result(turn: ToolTurn, output: str) -> list[Message]:
        call = {"action": "tool", "tool": turn.tool, "args": turn.args}
        return [
            Message(role="assistant", text=json.dumps(call, sort_keys=True)),
            Message(role="user", text="Result:\n" + data_block("tool_output", output)),
        ]

    first = await provider.next_turn(ctx, AnyTurnModel)
    assert isinstance(first, ToolTurn) and first.tool == "outline"
    ctx += result(first, doc_tools.outline(doc))
    second = await provider.next_turn(ctx, AnyTurnModel)
    assert isinstance(second, ToolTurn) and second.tool == "read_section"
    assert second.args == {"section_id": "s1"}
    ctx += result(second, doc_tools.read_section(doc, "s1"))
    answer = await provider.next_turn(ctx, AnyTurnModel)
    assert isinstance(answer, AnswerTurn)
    [ref] = answer.answer.refs
    assert ref.kind == "doc" and doc_tools.check_doc_ref(doc, ref)
    assert answer.answer.key_points[0].ref_ids == [0]


async def test_run_capture_drain_yields_to_the_loop() -> None:
    """Output far past the cap is drained without starving the event loop: other tasks
    keep running while 50 MB are read and discarded."""
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(ticker())
    try:
        done = await run_capture(
            ["head", "-c", str(50 * 1024 * 1024), "/dev/zero"],
            {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            deadline_s=30,
            cap=16,
        )
    finally:
        task.cancel()
    assert done.exit_code == 0 and done.truncated and not done.wall_timeout
    assert done.output == b"\0" * 16
    assert ticks > 10


@pytest.mark.parametrize("stdout_only", [False, True])
async def test_run_capture_endless_writer_ends_after_the_deadline(stdout_only: bool) -> None:
    """`yes` never stops: the deadline (or, stdout_only, the cap) kills it, and the full
    pipe is drained so the call returns instead of waiting forever."""
    start = time.monotonic()
    done = await asyncio.wait_for(
        run_capture(
            ["yes"],
            {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            deadline_s=0.5,
            cap=16,
            stdout_only=stdout_only,
        ),
        0.5 + KILL_DRAIN_S + 3,
    )
    assert done.truncated and done.output == b"y\n" * 8
    assert done.wall_timeout is not stdout_only  # stdout_only stops at the cap at once
    assert done.exit_code != 0
    assert time.monotonic() - start < 0.5 + KILL_DRAIN_S + 3


# --- app wiring (no database, no network, no runner) ---------------------------------------


def _bare_settings(tmp_path: Path, **extra: Any) -> Settings:
    return Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        repo_cache_dir=str(tmp_path / "cache"),
        doc_store_dir=str(tmp_path / "docs"),
        **extra,
    )


def test_app_wires_fetcher_and_shared_runner_client(tmp_path: Path) -> None:
    app = create_app(_bare_settings(tmp_path), "mock", "mock")
    prep: Preparer = app.state.preparer
    assert isinstance(prep.fetcher, MockFetcher)
    assert prep.extractor is None and app.state.runner.shell is None
    sock = str(tmp_path / "runner.sock")
    app = create_app(_bare_settings(tmp_path, runner_socket=sock), "mock", "mock")
    prep = app.state.preparer
    assert prep.extractor is not None and prep.extractor is app.state.runner.shell


async def test_lifespan_configures_extraction_and_runs_the_sweeper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    configured: list[int] = []
    monkeypatch.setattr("ahoy.app.configure_concurrency", configured.append)
    app = create_app(_bare_settings(tmp_path, extract_concurrency=3), "mock", "mock")
    prep: Preparer = app.state.preparer
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_sweep_forever(interval_s: float = 0) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(prep, "sweep_forever", fake_sweep_forever)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(started.wait(), 5)
        assert configured == [3]
        assert not cancelled.is_set()
    assert cancelled.is_set()


# --- API (database) -------------------------------------------------------------------------


@pytest.mark.db
async def test_notice_409_then_link_reaches_intake_without_installation(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        mallory = await signed_in(stack, app, "mallory")
        assert (await mallory.get("/api/repos")).json()["repos"] == []
        resp = await post_link(mallory)
        assert resp.status_code == 409 and resp.json()["detail"] == "document_notice_required"
        resp = await post_upload(mallory, multipart(PDF))
        assert resp.status_code == 409 and resp.json()["detail"] == "document_notice_required"
        assert await count(db, SessionRow.id) == 0
        assert not store_of(app).root.exists()  # no incoming directory either

        await ack(mallory)
        await ack(mallory)  # idempotent
        resp = await post_link(mallory)
        assert resp.status_code == 201, resp.text
        out = resp.json()
        assert out["status"] == "preparing" and out["source_kind"] == "web_url"
        assert out["repo_id"] is None and out["private"] is True
        sid = UUID(out["id"])
        await settle(app)

        detail = (await mallory.get(f"/api/sessions/{sid}")).json()
        assert detail["status"] == "ready" and detail["source_kind"] == "web_url"
        assert any(n["kind"] == "intake" for n in detail["nodes"])
        assert [s["wedge"] for s in detail["steps"]] == ["intake"]
        listed = (await mallory.get("/api/sessions")).json()
        assert [s["id"] for s in listed] == [str(sid)]

    document = await repo.get_document(db, sid)
    assert document is not None and document.kind == "web_url"
    session = await repo.get_session(db, sid)
    assert session is not None and document.owner_id == session.owner_id
    assert document.title == "A page" and document.page_count is None
    original = store_of(app).original_path(sid, "html")
    assert original.is_file() and not os.access(original, os.W_OK)
    assert (store_of(app).session_dir(sid) / "extracted.json").is_file()


@pytest.mark.db
async def test_upload_reaches_intake_and_name_is_sanitised(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        mallory = await signed_in(stack, app, "mallory")
        await ack(mallory)
        resp = await post_upload(mallory, multipart(PDF, filename="../../etc/My\x01 paper.pdf"))
        assert resp.status_code == 201, resp.text
        sid = UUID(resp.json()["id"])
        assert resp.json()["source_kind"] == "upload_pdf"
        await settle(app)
        detail = (await mallory.get(f"/api/sessions/{sid}")).json()
        assert detail["status"] == "ready"
        assert any(n["kind"] == "intake" for n in detail["nodes"])
    document = await repo.get_document(db, sid)
    assert document is not None
    assert document.file_name == "My paper.pdf"
    assert document.sha256 == hashlib.sha256(PDF).hexdigest()
    assert document.byte_size == len(PDF) and document.page_count == 1
    store = store_of(app)
    assert store.original_path(sid, "pdf").read_bytes() == PDF
    assert list((store.root / INCOMING).iterdir()) == []


@pytest.mark.db
async def test_list_and_detail_carry_document_label_never_a_url(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        created = (await post_link(alice)).json()
        assert (created["doc_title"], created["doc_host"], created["doc_file_name"]) == (
            None,
            None,
            None,
        )  # nothing is known before extraction
        assert created["owner"] == "You" and created["is_owner"] is True
        link_id = created["id"]
        await settle(app)  # one preparation at a time: the test shares one DB session
        upload_id = (await post_upload(alice, multipart(PDF, filename="notes.pdf"))).json()["id"]
        await settle(app)
        listed = await alice.get("/api/sessions")
        link_detail = await alice.get(f"/api/sessions/{link_id}")
        upload_detail = await alice.get(f"/api/sessions/{upload_id}")

    rows = {row["id"]: row for row in listed.json()}
    for row in (rows[link_id], link_detail.json()):
        assert row["owner"] == "You" and row["is_owner"] is True
        assert (row["doc_title"], row["doc_host"], row["doc_file_name"]) == (
            "A page",
            "example.com",
            None,
        )
    for row in (rows[upload_id], upload_detail.json()):
        assert row["owner"] == "You" and row["is_owner"] is True
        assert (row["doc_title"], row["doc_host"], row["doc_file_name"]) == (
            "A paper",
            None,
            "notes.pdf",
        )
    document = await repo.get_document(db, UUID(link_id))
    assert document is not None and document.final_url is not None
    for resp in (listed, link_detail):
        assert CANARY not in resp.text and "/paper" not in resp.text
        assert document.final_url not in resp.text and LINK not in resp.text


@pytest.mark.db
async def test_upload_refusals_create_nothing(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        resp = await post_upload(alice, multipart(b"GIF89a" + b"0" * 4096))
        assert resp.status_code == 422 and resp.json()["detail"]["reason"] == "unsupported_type"
        big = multipart(b"%PDF-" + b"0" * (25 * 1024 * 1024))
        resp = await post_upload(alice, big)
        assert resp.status_code == 422 and resp.json()["detail"]["reason"] == "too_large"
    assert await count(db, SessionRow.id) == 0
    assert list((store_of(app).root / INCOMING).iterdir()) == []


@pytest.mark.db
async def test_quota_429_before_the_body_is_read(app: FastAPI, db: AsyncSession) -> None:
    app.state.runner.limits = Limits(user_max_daily_steps=1)
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        seen: list[int] = []
        resp = await post_upload(alice, chunks(multipart(PDF), 256, seen))
        assert resp.status_code == 429 and resp.json()["detail"]["reason"] == "quota_exceeded"
        assert len(seen) <= 1  # the transport may prefetch one chunk; the app read none
        resp = await post_link(alice)
        assert resp.status_code == 429 and resp.json()["detail"]["reason"] == "quota_exceeded"
        app.state.runner.limits = Limits(user_max_sessions=0 + 1)
        assert (await post_link(alice)).status_code == 201
        await settle(app)
        resp = await post_link(alice)
        assert resp.status_code == 429 and resp.json()["detail"]["reason"] == "session_limit"
    assert await count(db, SessionRow.id) == 1
    assert not (store_of(app).root / INCOMING).exists() or not any(
        (store_of(app).root / INCOMING).iterdir()
    )


@pytest.mark.db
async def test_repo_route_also_needs_two_steps_left(app: FastAPI, db: AsyncSession) -> None:
    app.state.runner.limits = Limits(user_max_daily_steps=1)
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        for body in ({"repo_id": 7002}, {"source": {"kind": "github_repo", "repo_id": 7002}}):
            resp = await alice.post("/api/sessions", json=body, headers=CSRF)
            assert resp.status_code == 429 and resp.json()["detail"]["reason"] == "quota_exceeded"
        resp = await alice.post(
            "/api/sessions",
            json={"repo_id": 7002, "source": {"kind": "web_url", "url": "https://e/"}},
            headers=CSRF,
        )
        assert resp.status_code == 422
    assert await count(db, SessionRow.id) == 0


@pytest.mark.db
@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda: FailingFetcher("url_not_public"), "url_not_public"),
        (lambda: StubExtractor(json.dumps({"error": "encrypted_pdf"}).encode()), "encrypted_pdf"),
        (lambda: StubExtractor(b"not json"), "extract_failed"),
    ],
)
async def test_preparation_failures_set_reason_and_remove_dir(
    app: FastAPI, db: AsyncSession, make: Callable[[], Any], reason: str
) -> None:
    prep: Preparer = app.state.preparer
    stub = make()
    if isinstance(stub, FailingFetcher):
        prep.fetcher = stub
    else:
        prep.extractor = stub
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        sid = UUID((await post_link(alice)).json()["id"])
        await settle(app)
        detail = (await alice.get(f"/api/sessions/{sid}")).json()
    assert detail["status"] == "failed" and detail["status_reason"] == reason
    assert detail["steps"] == []
    assert await repo.get_document(db, sid) is None
    assert not store_of(app).session_dir(sid).exists()


class FailingFetcher:
    def __init__(self, reason: Any) -> None:
        self.reason = reason

    async def __call__(self, url: str) -> Fetched:
        raise FetchError(self.reason)


@pytest.mark.db
async def test_non_utf8_link_stored_as_utf8_hash_of_fetched_bytes(
    app: FastAPI, db: AsyncSession
) -> None:
    body = ("<html><body><h1>Café</h1>" + "<p>crème</p>" * 50 + "</body></html>").encode("latin-1")

    async def latin1(url: str) -> Fetched:
        return Fetched(
            final_url="https://example.com/final",
            kind="html",
            content_type="text/html",
            body=body,
            sha256=hashlib.sha256(body).hexdigest(),
            charset="iso-8859-1",
        )

    prep: Preparer = app.state.preparer
    prep.fetcher = latin1
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        sid = UUID((await post_link(alice)).json()["id"])
        await settle(app)
    stored = store_of(app).original_path(sid, "html").read_bytes()
    assert stored.decode("utf-8") == body.decode("latin-1")
    document = await repo.get_document(db, sid)
    assert document is not None
    assert document.sha256 == hashlib.sha256(body).hexdigest()
    assert document.byte_size == len(body)
    assert document.source_url == LINK and document.final_url == "https://example.com/final"


@pytest.mark.db
async def test_link_url_not_logged_when_recording_the_document_fails(
    app: FastAPI,
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database error's text carries its bound parameters: the Link URL must still
    reach no log record."""

    async def broken(*_args: Any, **kwargs: Any) -> None:
        raise DBAPIError.instance(
            "INSERT INTO documents (source_url) VALUES ($1)",
            {"source_url": kwargs.get("source_url"), "final_url": kwargs.get("final_url")},
            RuntimeError("boom"),
            RuntimeError,
        )

    monkeypatch.setattr(repo, "complete_document", broken)
    caplog.set_level(logging.DEBUG)
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        sid = UUID((await post_link(alice)).json()["id"])
        await settle(app)
        detail = (await alice.get(f"/api/sessions/{sid}")).json()
    assert detail["status"] == "failed" and detail["status_reason"] == "internal_error"
    assert "could not record its document (DBAPIError)" in caplog.text
    assert CANARY not in caplog.text
    for record in caplog.records:  # tracebacks and args too, not only the message
        assert CANARY not in str(record.args) and record.exc_info is None
    assert not store_of(app).session_dir(sid).exists()


def test_engine_hides_bound_parameters() -> None:
    engine = make_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x_test")
    assert engine.sync_engine.hide_parameters is True


@pytest.mark.db
@pytest.mark.parametrize(
    "body",
    [
        {"source": {"kind": "web_url", "url": f"https://example.com/?t={CANARY}" + "a" * 2049}},
        {"source": {"kind": "web_url", "url": f"https://example.com/?t={CANARY}", "x": 1}},
        {"source": {"kind": "web_url", "url": [f"https://example.com/?t={CANARY}"]}},
    ],
)
async def test_422_never_echoes_the_url(app: FastAPI, body: dict[str, Any]) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        resp = await alice.post("/api/sessions", json=body, headers=CSRF)
        bad_json = await alice.post(
            "/api/sessions",
            content=f'{{"source": {{"kind": "web_url", "url": "{CANARY}',
            headers=CSRF | {"Content-Type": "application/json"},
        )
    for r in (resp, bad_json):
        assert r.status_code == 422
        assert CANARY not in r.text
        errors = r.json()["detail"]
        assert errors and all({"type", "loc", "msg"} <= set(e) for e in errors)
        assert all("input" not in e and "ctx" not in e for e in errors)


@pytest.mark.db
async def test_link_url_never_logged_nor_in_model_context(
    app: FastAPI,
    db: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts = tmp_path / "prompts.jsonl"
    monkeypatch.setenv("AHOY_MOCK_PROMPT_LOG", str(prompts))
    monkeypatch.setenv("AHOY_ENV", "test")
    caplog.set_level(logging.DEBUG)
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        sid = UUID((await post_link(alice)).json()["id"])
        await settle(app)
        detail = (await alice.get(f"/api/sessions/{sid}")).json()
    assert detail["status"] == "ready"
    assert any(n["kind"] == "intake" for n in detail["nodes"])
    assert CANARY not in json.dumps(detail)  # not on the session either
    assert caplog.records and CANARY not in caplog.text
    assert prompts.read_text() and CANARY not in prompts.read_text()
    session_row = (await db.execute(select(SessionRow).where(SessionRow.id == sid))).scalar_one()
    await db.commit()
    assert CANARY not in repr(vars(session_row))


@pytest.mark.db
async def test_delete_removes_rows_and_directory(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        mallory = await signed_in(stack, app, "mallory")
        await ack(mallory)
        sid = UUID((await post_upload(mallory, multipart(PDF))).json()["id"])
        await settle(app)
        assert await count(db, DocumentRow.id, DocumentRow.session_id == sid) == 1
        assert await count(db, ClaimRow.id, ClaimRow.session_id == sid) > 0
        directory = store_of(app).session_dir(sid)
        assert directory.is_dir()
        resp = await mallory.delete(f"/api/sessions/{sid}", headers=CSRF)
        assert resp.status_code == 204
    for column, where in (
        (DocumentRow.id, DocumentRow.session_id == sid),
        (ClaimRow.id, ClaimRow.session_id == sid),
        (ClaimEventRow.id, ClaimEventRow.session_id == sid),
        (SessionRow.id, SessionRow.id == sid),
    ):
        assert await count(db, column, where) == 0
    assert not directory.exists()


@pytest.mark.db
async def test_preparing_at_start_becomes_failed_interrupted(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        me = (await alice.get("/api/me")).json()
    session, _ = await repo.create_document_session(
        db, owner_id=UUID(me["id"]), source_kind="web_url", model="mock"
    )
    prep: Preparer = app.state.preparer
    assert await prep.recover() >= 1
    after = await repo.get_session(db, session.id)
    assert after is not None and after.status == "failed"
    assert after.status_reason == "interrupted"


@pytest.mark.db
async def test_complete_document_checks_owner_kind_and_state(
    db: AsyncSession, make_user: Callable[[], Awaitable[UUID]]
) -> None:
    owner = await make_user()
    other = await make_user()
    session, _ = await repo.create_document_session(
        db, owner_id=owner, source_kind="upload_pdf", model="mock"
    )
    fields: dict[str, Any] = {
        "source_url": None,
        "final_url": None,
        "file_name": "a.pdf",
        "content_type": "application/pdf",
        "sha256": "0" * 64,
        "byte_size": 10,
        "page_count": 1,
        "title": "t",
        "extractor": "pypdf/5.0.0",
        "char_count": 600,
    }
    wrong_owner = await repo.complete_document(
        db, session_id=session.id, owner_id=other, kind="upload_pdf", **fields
    )
    wrong_kind = await repo.complete_document(
        db,
        session_id=session.id,
        owner_id=owner,
        kind="web_url",
        **fields | {"source_url": "https://e/", "final_url": "https://e/", "file_name": None},
    )
    assert wrong_owner is None and wrong_kind is None
    ok = await repo.complete_document(
        db, session_id=session.id, owner_id=owner, kind="upload_pdf", **fields
    )
    assert ok is not None and ok.owner_id == owner
    again = await repo.complete_document(
        db, session_id=session.id, owner_id=owner, kind="upload_pdf", **fields
    )
    assert again is None  # no longer preparing: no second row
    ready = await repo.get_session(db, session.id)
    assert ready is not None and ready.status == "ready"


@pytest.mark.db
async def test_sweep_store_keeps_documents_and_preparing(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        await ack(alice)
        done = UUID((await post_upload(alice, multipart(PDF))).json()["id"])
        await settle(app)
        me = (await alice.get("/api/me")).json()
    pending, _ = await repo.create_document_session(
        db, owner_id=UUID(me["id"]), source_kind="web_url", model="mock"
    )
    store = store_of(app)
    orphan = UUID("00000000-0000-4000-8000-0000000000aa")
    store.write_original(pending.id, "html", b"<p>x</p>")
    store.write_original(orphan, "html", b"<p>x</p>")
    for sid in (done, pending.id, orphan):
        _age(store.session_dir(sid), SWEEP_GRACE_S + 60)
    prep: Preparer = app.state.preparer
    assert await prep.sweep_store() == 1
    assert store.session_dir(done).is_dir() and store.session_dir(pending.id).is_dir()
    assert not store.session_dir(orphan).exists()
