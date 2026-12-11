"""`/api/sessions`: create, list, read and delete sessions (SPEC -> GitHub integration ->
Creating a session, steps 1, 2 and 4-7; the session limit, step 3, is T28; starting the
Overview is T7; deletion is T29).

Deleting (owner only, no repo check, US15): the runner first refuses new steps for the
session (`begin_delete`), then cancels and awaits its running steps and ends its SSE
streams, then `purge_sessions()` removes it. A steer racing the delete gets 404 and leaves
nothing behind.

Creation answers quickly: access check, private-repo notice, ref -> SHA, tree size check,
then the `preparing` row (201). A background task (`Preparer`) leases the snapshot through
the repo cache, checks its on-disk size and sets `ready` or `failed` with a short, fixed
reason (never exception text, which could carry a URL or token).

Refs: GitHub resolves commits that exist only in a fork of the repo (pasted SHAs, and refs
like `refs/pull/N/head`). So a ref is accepted as is only when it is the default branch or
exactly the name of a branch or tag of the repo; any other ref GitHub resolves must be
reachable from the default branch (`compare default...sha` is "identical" or "behind"),
else 422 `ref_not_on_default_branch`.

Visibility and the default branch come from GitHub by repo id at creation time (the 60 s
listing only supplies the installation), so a repo made private a moment ago needs the
notice.
"""

import asyncio
import hashlib
import logging
import re
from collections.abc import Coroutine, Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.api.repos import repo_list
from ahoy.auth.deps import CurrentUser, get_github_status
from ahoy.auth.sessions import DB, Auth, AuthState
from ahoy.authz import Action, check_repo_access, has_repo_access, load_session
from ahoy.github.app_client import GitHubApp, RepoTarget, SnapshotError, Tree, check_ref
from ahoy.github.http import GitHubError, GitHubHTTPError, GitHubRateLimitedError
from ahoy.github.repo_cache import Fetch, RepoCache
from ahoy.harness import limits
from ahoy.harness.runner import StepRunner
from ahoy.harness.schemas import (
    Document,
    DocumentKind,
    GraphNode,
    Session,
    SessionStatus,
    SourceKind,
    StepStatus,
    User,
)
from ahoy.sources import fetch as fetch_mod
from ahoy.sources import upload as upload_mod
from ahoy.sources.extract import ExtractError, Extractor, extract_document
from ahoy.sources.fetch import Fetcher, FetchError
from ahoy.sources.store import SWEEP_INTERVAL_S, DocStore, stored_html
from ahoy.store import auth as auth_store
from ahoy.store import repo

log = logging.getLogger("ahoy.sessions")

MAX_SOURCE_FILES = 500
MAX_TREE_BYTES = 200 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 200 * 1024 * 1024
INTERRUPTED = "interrupted"

# A path under any of these directories (at any depth) is vendored, not source.
VENDORED_DIRS = frozenset({"node_modules", "vendor", "third_party", "dist", "build", ".git"})
# Binary or minified by extension: images, fonts, archives, media, compiled objects.
BINARY_EXTENSIONS = frozenset(
    {
        # images
        ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".tif", ".tiff",
        ".psd", ".svg", ".avif", ".heic",
        # fonts
        ".ttf", ".otf", ".woff", ".woff2", ".eot",
        # archives
        ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".jar", ".war",
        ".whl", ".zst",
        # media and documents
        ".mp3", ".mp4", ".wav", ".ogg", ".mov", ".avi", ".webm", ".pdf",
        # compiled
        ".exe", ".dll", ".so", ".dylib", ".a", ".o", ".class", ".pyc", ".wasm", ".bin",
        # minified / generated
        ".map", ".lock",
    }
)  # fmt: skip
MINIFIED_SUFFIXES = (".min.js", ".min.css")

router = APIRouter(prefix="/api")


MAX_URL_CHARS = 2048


class RepoSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["github_repo"]
    repo_id: int = Field(gt=0)
    ref: str | None = Field(default=None, max_length=255)


class LinkSource(BaseModel):
    """A Link source. The URL is held in memory until the document row is written: never
    logged, never on the session row, never in model context."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["web_url"]
    url: str = Field(min_length=1, max_length=MAX_URL_CHARS)


class CreateSession(BaseModel):
    """`{source}` (spec/sources.md -> Session creation). The flat repo shape
    `{repo_id, ref?}` is still accepted, as `{source: {kind: "github_repo", ...}}`."""

    model_config = ConfigDict(extra="forbid")

    source: Annotated[RepoSource | LinkSource, Field(discriminator="kind")] | None = None
    repo_id: int | None = Field(default=None, gt=0)
    ref: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _one_shape(self) -> Self:
        if self.source is None:
            if self.repo_id is None:
                raise ValueError("source is required")
            self.source = RepoSource(kind="github_repo", repo_id=self.repo_id, ref=self.ref)
        elif self.repo_id is not None or self.ref is not None:
            raise ValueError("send either source or repo_id/ref, not both")
        return self


class SessionOut(BaseModel):
    id: UUID
    source_kind: SourceKind
    # Repo fields: set for github_repo sessions, null for documents.
    repo_id: int | None
    repo_full_name: str | None
    ref: str | None
    commit_sha: str | None
    private: bool
    status: SessionStatus
    status_reason: str | None
    shared: bool
    created_at: datetime
    owner: str  # the owner's GitHub login, or "You" for a document session
    is_owner: bool
    # Document fields: set once a document session is ready, null for repos. The host is
    # the final URL's hostname only; neither URL is ever sent.
    doc_title: str | None
    doc_host: str | None
    doc_file_name: str | None


class StepOut(BaseModel):
    id: UUID
    status: StepStatus
    parent_node_id: UUID | None  # None for the Intake step
    wedge: str
    error: str | None  # the text of the step's error node ("interrupted" included), else None
    dismissed: bool  # a failed step whose failure notice was dismissed (or retried)


class SessionDetail(SessionOut):
    """GET /api/sessions/{id}: the session plus its whole graph."""

    nodes: list[GraphNode]  # ordered by created_at, id
    steps: list[StepOut]  # ordered by created_at, id


def document_label(document: Document | None) -> repo.DocumentLabel | None:
    if document is None:
        return None
    return repo.DocumentLabel(document.title, document.final_url, document.file_name)


def session_out(
    session: Session,
    owner_login: str | None,
    is_owner: bool,
    label: repo.DocumentLabel | None = None,
) -> SessionOut:
    host = urlsplit(label.final_url).hostname if label and label.final_url else None
    return SessionOut(
        id=session.id,
        source_kind=session.source_kind,
        repo_id=session.repo_id,
        repo_full_name=session.repo_full_name,
        ref=session.ref,
        commit_sha=session.commit_sha,
        private=session.private,
        status=session.status,
        status_reason=session.status_reason,
        shared=session.shared,
        created_at=session.created_at,
        owner="You" if session.source_kind != "github_repo" else owner_login or "",
        is_owner=is_owner,
        doc_title=label.title if label else None,
        doc_host=host,
        doc_file_name=label.file_name if label else None,
    )


# --- tree size check (step 5) ---------------------------------------------------------


def is_source_file(path: str) -> bool:
    """SPEC's source-file rule: not under a vendored directory, not binary or minified."""
    parts = PurePosixPath(path).parts
    if any(part in VENDORED_DIRS for part in parts[:-1]):
        return False
    name = parts[-1].lower() if parts else ""
    if name.endswith(MINIFIED_SUFFIXES):
        return False
    return PurePosixPath(name).suffix not in BINARY_EXTENSIONS


def tree_refusal(tree: Tree) -> dict[str, Any] | None:
    """The 422 detail when the tree is over a limit, else None."""
    if tree.truncated:
        return {"reason": "tree_truncated"}
    blobs = [e for e in tree.entries if e.type == "blob"]
    files = sum(1 for e in blobs if is_source_file(e.path))
    if files > MAX_SOURCE_FILES:
        return {"reason": "too_many_files", "source_files": files, "limit": MAX_SOURCE_FILES}
    total = sum(e.size or 0 for e in blobs)
    if total > MAX_TREE_BYTES:
        return {"reason": "repo_too_large", "bytes": total, "limit": MAX_TREE_BYTES}
    return None


# --- background preparation (step 7) --------------------------------------------------


def safe_reason(exc: BaseException) -> str:
    """A fixed failure reason for the session row: never the exception's text."""
    if isinstance(exc, SnapshotError):
        return "snapshot_fetch_failed"
    if isinstance(exc, GitHubRateLimitedError):
        return "github_rate_limited"
    if isinstance(exc, GitHubError):
        return "github_unavailable"
    return "internal_error"


class DocumentTooLarge(Exception):
    """The source is over the 20 MB cap (spec/sources.md -> Session creation, step 4)."""


class Preparer:
    """Runs session preparation in the background and keeps strong refs to its tasks."""

    def __init__(self, auth: AuthState, github: GitHubApp, cache: RepoCache, depth: int) -> None:
        self.auth = auth
        self.github = github
        self.cache = cache
        self.depth = depth
        self.tasks: set[asyncio.Task[None]] = set()
        self.runner: StepRunner | None = None  # set by the app; starts the Intake step
        # Document sessions (T45). The store root comes from DOC_STORE_DIR; the fetcher
        # (real, or the dev/test mock) and the extractor (the runner client) are set by
        # the app. Without them a Link or Upload preparation fails (fetch_failed /
        # extract_failed), never hangs.
        self.doc_store = DocStore(auth.settings.doc_store_dir)
        self.fetcher: Fetcher | None = None
        self.extractor: Extractor | None = None

    def start(self, session: Session) -> asyncio.Task[None]:
        return self._track(self.prepare(session))

    def _track(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    # --- document sessions ----------------------------------------------------------------

    def start_link(self, session: Session, url: str) -> asyncio.Task[None]:
        """Prepare a Link session; `url` lives only in this task until the document row."""
        return self._track(self.prepare_document(session, url=url))

    def start_upload(self, session: Session, upload: upload_mod.Received) -> asyncio.Task[None]:
        """Prepare an Upload session whose file is already in its store directory."""
        return self._track(self.prepare_document(session, upload=upload))

    async def prepare_document(
        self,
        session: Session,
        *,
        url: str | None = None,
        upload: upload_mod.Received | None = None,
    ) -> None:
        """Fetch (Link), size check, extract, extraction limits, then one transaction:
        the complete `documents` row and `ready`. Then the Intake step. Any failure sets
        `failed` with a fixed reason and removes the session's store directory."""
        kind: DocumentKind = "web_url" if url is not None else "upload_pdf"
        reason: str | None = None
        try:
            fields = await self._fetch_and_extract(session, kind, url, upload)
        except (FetchError, ExtractError) as exc:
            reason = exc.reason
        except DocumentTooLarge:
            reason = "too_large"
        except Exception as exc:
            reason = "internal_error"
            log.warning("session %s preparation failed (%s)", session.id, type(exc).__name__)
        if reason is not None:
            log.info("session %s: document refused kind=%s reason=%s", session.id, kind, reason)
            self._remove_dir(session.id)
            await self._set(session.id, "failed", reason)
            return
        if await self._complete(session, kind, fields):
            await self.start_intake(session.model_copy(update={"status": "ready"}))
        else:
            self._remove_dir(session.id)

    async def _fetch_and_extract(
        self,
        session: Session,
        kind: DocumentKind,
        url: str | None,
        upload: upload_mod.Received | None,
    ) -> dict[str, Any]:
        store = self.doc_store
        if url is not None:
            if self.fetcher is None:
                raise FetchError("fetch_failed")
            fetched = await self.fetcher(url)
            if len(fetched.body) > fetch_mod.MAX_BYTES:
                raise DocumentTooLarge
            data = fetched.body if fetched.kind == "pdf" else stored_html(fetched)
            original = await asyncio.to_thread(store.write_original, session.id, fetched.kind, data)
            fields: dict[str, Any] = {
                "source_url": url,
                "final_url": fetched.final_url,
                "file_name": None,
                "content_type": fetched.content_type,
                "sha256": fetched.sha256,
                "byte_size": len(fetched.body),
            }
            is_pdf = fetched.kind == "pdf"
        else:
            assert upload is not None  # noqa: S101 - one of the two is always given
            if upload.size > upload_mod.MAX_PDF_BYTES:
                raise DocumentTooLarge
            original = store.original_path(session.id, "pdf")
            fields = {
                "source_url": None,
                "final_url": None,
                "file_name": upload.file_name,
                "content_type": "application/pdf",
                "sha256": upload.sha256,
                "byte_size": upload.size,
            }
            is_pdf = True
        if self.extractor is None:
            raise ExtractError("extract_failed")
        doc = await extract_document(
            self.extractor, session.id, original, store.session_dir(session.id)
        )
        await asyncio.to_thread(store.make_read_only, session.id)
        return fields | {
            "kind": kind,
            "page_count": len(doc.sections) if is_pdf else None,
            "title": doc.title,
            "extractor": doc.extractor,
            "char_count": doc.char_count,
        }

    async def _complete(self, session: Session, kind: DocumentKind, fields: dict[str, Any]) -> bool:
        maker = self.auth.sessionmaker
        if maker is None:
            log.error("session %s: no database to record the document", session.id)
            return False
        try:
            async with maker() as db:
                document = await repo.complete_document(
                    db, session_id=session.id, owner_id=session.owner_id, **fields
                )
        except Exception as exc:
            # Type only: a database error's text carries the bound parameters (the URLs).
            log.warning(
                "session %s: could not record its document (%s)", session.id, type(exc).__name__
            )
            await self._set(session.id, "failed", "internal_error")
            return False
        if document is None:
            log.info("session %s no longer preparing; document not recorded", session.id)
            return False
        log.info("session %s: document ready kind=%s", session.id, kind)
        return True

    def _remove_dir(self, session_id: UUID) -> None:
        try:
            self.doc_store.remove(session_id)
        except OSError as exc:
            log.warning(
                "session %s: store directory not removed (%s)", session_id, type(exc).__name__
            )

    async def sweep_store(self) -> int:
        """The daily store sweep: directories with no `documents` row (and not preparing)
        and `.incoming` leftovers, each older than an hour."""
        maker = self.auth.sessionmaker
        if maker is None:
            return 0
        async with maker() as db:
            keep = await repo.document_store_keep_ids(db)
        return await asyncio.to_thread(self.doc_store.sweep, keep)

    async def sweep_forever(self, interval_s: float = SWEEP_INTERVAL_S) -> None:
        """Run `sweep_store` now and then every `interval_s`; errors are logged by type."""
        while True:
            try:
                await self.sweep_store()
            except Exception as exc:
                log.warning("document store sweep failed (%s)", type(exc).__name__)
            await asyncio.sleep(interval_s)

    def snapshot_fetch(self, session: Session) -> Fetch:
        """The `fetch` for `RepoCache.lease` of this session's snapshot."""
        pin = session.repo_pin()
        target = RepoTarget(id=pin.repo_id, installation_id=pin.installation_id)
        sha = pin.commit_sha

        async def fetch(dest: Path) -> None:
            # Mints a fresh installation token on every call, so a re-fetch after eviction
            # works long after the session was created.
            await self.github.fetch_snapshot(target, sha, dest, self.depth)

        return fetch

    async def prepare(self, session: Session) -> None:
        """Lease the snapshot (fetching it if needed), check its size, set ready/failed,
        and on ready start the Intake step. The lease is held only while preparing;
        steps take their own."""
        _, repo_id, sha = session.repo_pin()
        fetch = self.snapshot_fetch(session)

        status: SessionStatus
        reason: str | None = None
        try:
            async with self.cache.lease(repo_id, sha, fetch):
                size = self.cache.size_of(repo_id, sha)
            if size is None or size > MAX_SNAPSHOT_BYTES:
                status, reason = "failed", "snapshot_too_large"
            else:
                status = "ready"
        except Exception as exc:
            status, reason = "failed", safe_reason(exc)
            log.warning("session %s preparation failed (%s)", session.id, type(exc).__name__)
        # Only the preparation that moved the session out of `preparing` starts the
        # Intake step, so it starts at most once per session (the Overview follows `/intake`).
        if await self._set(session.id, status, reason) and status == "ready":
            await self.start_intake(session.model_copy(update={"status": "ready"}))

    async def _set(self, session_id: UUID, status: SessionStatus, reason: str | None) -> bool:
        maker = self.auth.sessionmaker
        if maker is None:
            log.error("session %s: no database to record %s", session_id, status)
            return False
        try:
            async with maker() as db:
                applied = await repo.finish_preparing(db, session_id, status, reason)
            if not applied:
                log.info("session %s no longer preparing; %s not recorded", session_id, status)
            return applied
        except Exception as exc:
            # The session may have been purged meanwhile. Type only, never the error text.
            log.warning(
                "session %s: could not record status %s (%s)",
                session_id,
                status,
                type(exc).__name__,
            )
            return False

    async def start_intake(self, session: Session) -> None:
        """Admit the session's Intake step (no parent node: it hangs off the root)."""
        maker = self.auth.sessionmaker
        if maker is None or self.runner is None:
            return
        try:
            async with maker() as db:
                owner = await auth_store.get_user(db, session.owner_id)
                if owner is None:
                    return
                await self.runner.start_intake(db, session, owner)
        except Exception as exc:
            log.warning("session %s: Intake not started (%s)", session.id, type(exc).__name__)

    async def recover(self) -> int:
        """Startup: sessions left `preparing` by a previous process become failed."""
        maker = self.auth.sessionmaker
        if maker is None:
            return 0
        async with maker() as db:
            count = await repo.fail_preparing_sessions(db, INTERRUPTED)
        if count:
            log.info("marked %d interrupted session preparation(s) as failed", count)
        return count

    async def shutdown(self, timeout: float) -> None:
        """Cancel running preparations and wait for them, bounded by `timeout` seconds."""
        pending = set(self.tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending, timeout=timeout)


def preparer(request: Request) -> Preparer:
    prep: Preparer = request.app.state.preparer
    return prep


# --- routes ---------------------------------------------------------------------------


def _refuse(reason: str, **extra: Any) -> HTTPException:
    return HTTPException(422, {"reason": reason, **extra})


def _unavailable() -> HTTPException:
    return HTTPException(503, "GitHub is unavailable, try again")


def _not_found_status(exc: GitHubError) -> bool:
    return (
        isinstance(exc, GitHubHTTPError)
        and not isinstance(exc, GitHubRateLimitedError)
        and exc.status in (404, 422)
    )


async def _resolve(github: GitHubApp, target: RepoTarget, default_branch: str, ref: str) -> str:
    """Step 4: `ref` -> full SHA. Anything but a branch or tag name of the repo must be
    reachable from the default branch."""
    try:
        sha = await github.resolve_ref(target, ref)
        if ref == default_branch or await github.ref_exists(target, ref):
            return sha
    except GitHubError as exc:
        if _not_found_status(exc):
            raise _refuse("ref_not_found") from None
        raise _unavailable() from None
    try:
        status = await github.compare_status(target, default_branch, sha)
    except GitHubError as exc:
        if _not_found_status(exc):  # e.g. a commit GitHub cannot compare with the branch
            raise _refuse("ref_not_on_default_branch") from None
        raise _unavailable() from None
    if status not in ("identical", "behind"):
        raise _refuse("ref_not_on_default_branch")
    return sha


@router.post("/sessions", status_code=201)
async def create_session(
    body: CreateSession, request: Request, user: CurrentUser, auth: Auth, db: DB
) -> SessionOut:
    runner: StepRunner = request.app.state.runner
    _refuse_if_deleting(runner, user)
    source = body.source
    if isinstance(source, LinkSource):
        return await _create_link(request, runner, user, db, source.url)
    assert isinstance(source, RepoSource)  # noqa: S101 - the validator fills it
    # 1. The repo must be in the user's listing (it gives the installation), then both
    #    parts of repo access.
    listed = await repo_list(request).repos(auth, db, user)
    if listed is None:
        raise HTTPException(409, {"reason": "github_not_linked"})
    found = next((r for r in listed if r.id == source.repo_id), None)
    if found is None or not await check_repo_access(
        auth, db, user, found.id, found.installation_id
    ):
        raise HTTPException(404, "repo_not_found")
    github: GitHubApp = request.app.state.github_app
    target = RepoTarget(id=found.id, installation_id=found.installation_id)
    try:
        info = await github.lookup(target)  # current visibility, name, default branch
    except GitHubError as exc:
        if _not_found_status(exc):
            raise HTTPException(404, "repo_not_found") from None
        raise _unavailable() from None
    # 2. Private repo: the notice must have been acknowledged. Nothing is created.
    if info.private and user.private_repo_notice_ack_at is None:
        raise HTTPException(409, "private_repo_notice_required")
    # 3. Session limit and daily quota (T28): an early answer here, and again under the
    #    user's lock with the insert (step 6), so concurrent creates cannot both pass.
    try:
        await limits.check_create_session(db, user.id, runner.limits)
    except limits.QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    # 4. Ref -> SHA.
    ref = (source.ref or "").strip() or info.default_branch
    try:
        check_ref(ref)
    except GitHubError:
        raise _refuse("bad_ref") from None
    sha = await _resolve(github, target, info.default_branch, ref)
    # 5. Tree size check.
    try:
        tree = await github.tree(target, sha)
    except GitHubError:
        raise _unavailable() from None
    refusal = tree_refusal(tree)
    if refusal is not None:
        raise HTTPException(422, refusal)
    # 6. The row, `preparing`; 7. preparation in the background.
    _refuse_if_deleting(runner, user)
    try:
        session, _root = await repo.create_session(
            db,
            owner_id=user.id,
            installation_id=found.installation_id,
            repo_id=found.id,
            repo_full_name=info.full_name,
            ref=ref,
            commit_sha=sha,
            private=info.private,
            model=user.settings.model,
            quota_check=limits.create_session_check(runner.limits, user.id),
        )
    except limits.QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    if runner.user_deleting(user.id):
        # The account delete began during the insert: take the row back ourselves, since
        # its purge passes may already have listed the user's sessions.
        await repo.purge(db, user.id, [session.id])
        raise HTTPException(409, {"reason": "account_deleting"})
    preparer(request).start(session)
    return session_out(session, user.github_login, True)


def _refuse_if_deleting(runner: StepRunner, user: User) -> None:
    if runner.user_deleting(user.id):
        raise HTTPException(409, {"reason": "account_deleting"})


# --- Link and Upload sessions (T45) ---------------------------------------------------------


async def _document_checks(runner: StepRunner, user: User, db: DB) -> None:
    """Steps 1 and 2 for Link and Upload, before anything is read or created: the document
    notice (409), then the session limit and "at least 2 steps left today" (429)."""
    _refuse_if_deleting(runner, user)
    if user.document_notice_ack_at is None:
        raise HTTPException(409, "document_notice_required")
    try:
        await limits.check_create_session(db, user.id, runner.limits)
    except limits.QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None


async def _insert_document_session(
    runner: StepRunner, user: User, db: DB, kind: DocumentKind
) -> Session:
    """Step 3: the `preparing` row (quota re-checked under the user's lock)."""
    _refuse_if_deleting(runner, user)
    try:
        session, _root = await repo.create_document_session(
            db,
            owner_id=user.id,
            source_kind=kind,
            model=user.settings.model,
            quota_check=limits.create_session_check(runner.limits, user.id),
        )
    except limits.QuotaError as exc:
        raise HTTPException(429, exc.detail()) from None
    if runner.user_deleting(user.id):
        await repo.purge(db, user.id, [session.id])
        raise HTTPException(409, {"reason": "account_deleting"})
    return session


def _link_refusal(url: str) -> HTTPException | None:
    """Only an obviously unusable URL is refused here (422 `bad_url`); the fetcher checks
    everything else in the background. Never echoes the URL."""
    try:
        scheme = urlsplit(url.strip()).scheme.lower()
    except ValueError:
        scheme = ""
    return None if scheme in ("http", "https") else _refuse("bad_url")


async def _create_link(
    request: Request, runner: StepRunner, user: User, db: DB, url: str
) -> SessionOut:
    await _document_checks(runner, user, db)
    refusal = _link_refusal(url)
    if refusal is not None:
        raise refusal
    session = await _insert_document_session(runner, user, db, "web_url")
    preparer(request).start_link(session, url.strip())
    return session_out(session, user.github_login, True)


@router.post("/sessions/upload", status_code=201)
async def create_upload_session(request: Request, user: CurrentUser, db: DB) -> SessionOut:
    """One multipart PDF `file`. The notice and the limits are checked before the body is
    read; the file streams into `.incoming/<random>/` within the 20 MB cap and becomes
    `<session_id>/` after the session row commits. On any failure it is deleted."""
    runner: StepRunner = request.app.state.runner
    await _document_checks(runner, user, db)
    prep = preparer(request)
    store = prep.doc_store
    incoming = await asyncio.to_thread(store.new_incoming)
    try:
        try:
            received = await upload_mod.receive_pdf(
                request.stream(), request.headers.get("content-type"), incoming
            )
        except upload_mod.UploadError as exc:
            raise _refuse(exc.reason) from None
        session = await _insert_document_session(runner, user, db, "upload_pdf")
        try:
            await asyncio.to_thread(store.adopt, incoming, session.id)
        except OSError:
            await repo.purge(db, user.id, [session.id])
            raise
    except BaseException:
        await asyncio.to_thread(store.discard, incoming)
        raise
    received = upload_mod.Received(
        path=store.original_path(session.id, "pdf"),
        file_name=received.file_name,
        size=received.size,
        sha256=received.sha256,
    )
    prep.start_upload(session, received)
    return session_out(session, user.github_login, True)


@router.get("/sessions")
async def list_sessions(user: CurrentUser, auth: Auth, db: DB) -> list[SessionOut]:
    """The user's own sessions that they can still access, newest first."""
    github = await get_github_status(auth, db, user)
    out: list[SessionOut] = []
    for session, label in await repo.list_owned_sessions_with_labels(db, user.id):
        if session.source_kind == "github_repo" and github != "linked":
            continue
        if await has_repo_access(auth, db, user, session):
            out.append(session_out(session, user.github_login, True, label))
    if (
        github == "linked"
        and any(item.source_kind == "github_repo" for item in out)
        and await get_github_status(auth, db, user) != "linked"
    ):
        return [item for item in out if item.source_kind != "github_repo"]
    return out


async def _owner_login(db: DB, user: User, session: Session) -> str | None:
    if session.owner_id == user.id:
        return user.github_login
    owner = await auth_store.get_user(db, session.owner_id)
    return owner.github_login if owner is not None else ""


# The session page polls this every 3 s; a matching If-None-Match gets a bodiless 304.
# `no-cache` makes any cache revalidate every time; `Vary: Cookie` keeps one user's copy
# from being served to another.
SESSION_CACHE_HEADERS = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}


def body_etag(body: bytes) -> str:
    """A strong ETag over the exact response bytes."""
    return '"' + hashlib.sha256(body).hexdigest()[:32] + '"'


# One entity-tag (`"..."` or `W/"..."`, RFC 9110 §8.8.3) and the comma after it.
_ENTITY_TAG = re.compile(r'[ \t]*(?:W/)?("[\x21\x23-\x7e\x80-\xff]*")[ \t]*(?:,|$)')


def if_none_match_hits(header: str | None, etag: str) -> bool:
    """True if `If-None-Match` matches `etag` (RFC 9110 §13.1.2: weak comparison).

    The header is `*` or a comma-separated list of entity-tags, each `"..."` or `W/"..."`.
    A malformed header is ignored (no match), never an error.
    """
    if header is None:
        return False
    if header.strip() == "*":
        return True
    opaque: list[str] = []
    pos = 0
    while pos < len(header):
        m = _ENTITY_TAG.match(header, pos)
        if m is None or m.end() == pos:
            return False  # malformed: ignore the whole header
        opaque.append(m.group(1))
        pos = m.end()
    return etag in opaque


@router.get(
    "/sessions/{id}",
    response_model=SessionDetail,
    responses={304: {"description": "Not modified: `If-None-Match` matched the ETag"}},
)
async def get_session(id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
    """The session, all its nodes (oldest first) and its steps, with a strong ETag.

    `load_session` (authorize) runs first, so a 304 never reaches anyone who would get 404.
    """
    session = await load_session(request, db, user, id, Action.VIEW)
    label = (
        None
        if session.source_kind == "github_repo"
        else document_label(await repo.get_document(db, session.id))
    )
    out = session_out(
        session,
        await _owner_login(db, user, session),
        session.owner_id == user.id,
        label,
    )
    nodes = await repo.load_nodes(db, session.id)
    errors = {n.step_id: n.error for n in nodes if n.kind == "error"}
    dismissed = await repo.dismissed_step_ids(db, session.id)
    steps = [
        StepOut(
            id=s.id,
            status=s.status,
            parent_node_id=s.parent_node_id,
            wedge=s.wedge,
            error=errors.get(s.id),
            dismissed=s.id in dismissed,
        )
        for s in await repo.session_steps(db, session.id)
    ]
    detail = SessionDetail(**out.model_dump(), nodes=nodes, steps=steps)
    # Serialize once; the ETag is the hash of exactly the bytes sent.
    response = JSONResponse(detail.model_dump(mode="json"))
    etag = body_etag(bytes(response.body))
    # Several If-None-Match lines are one list (RFC 9110 §5.3).
    if_none_match = ", ".join(request.headers.getlist("if-none-match")) or None
    if if_none_match_hits(if_none_match, etag):
        return Response(status_code=304, headers={"ETag": etag, **SESSION_CACHE_HEADERS})
    response.headers.update({"ETag": etag, **SESSION_CACHE_HEADERS})
    return response


# --- delete (T29) -----------------------------------------------------------------------


async def purge_owned(
    runner: StepRunner,
    db: AsyncSession,
    owner_id: UUID,
    ids: Sequence[UUID],
    store: DocStore | None = None,
) -> int:
    """Delete the owner's sessions `ids`: refuse new steps, cancel and await the running
    ones, end every stream (owner's and viewers'), purge, then remove the document store
    directories of the purged sessions (`store`). Returns how many were purged."""
    if not ids:
        return 0
    for sid in ids:
        runner.begin_delete(sid)
    try:
        for sid in ids:
            await runner.cancel_session(sid)
        purged = await repo.purge(db, owner_id, ids)
        for sid in ids:
            runner.bus.close_session_streams(sid)  # anyone who subscribed meanwhile
        if store is not None:
            await _remove_purged_dirs(db, store, ids)
        return purged
    finally:
        for sid in ids:
            runner.end_delete(sid)


async def _remove_purged_dirs(db: AsyncSession, store: DocStore, ids: Sequence[UUID]) -> None:
    """Remove the store directories of `ids` that are gone from the database (a session of
    another owner is never purged, so its directory stays). Failures are left to the sweep."""
    for sid in ids:
        if await repo.get_session(db, sid) is not None:
            continue
        try:
            await asyncio.to_thread(store.remove, sid)
        except OSError as exc:
            log.warning("session %s: store directory not removed (%s)", sid, type(exc).__name__)


@router.delete("/sessions/{id}", status_code=204)
async def delete_session(id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
    session = await load_session(request, db, user, id, Action.DELETE)
    runner: StepRunner = request.app.state.runner
    await purge_owned(runner, db, session.owner_id, [session.id], preparer(request).doc_store)
    return Response(status_code=204)
