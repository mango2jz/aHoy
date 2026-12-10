"""`GET /api/sessions/{id}/coverage`: source sections or files read on a node's path."""

import asyncio
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ahoy.api.sessions import preparer
from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.github.repo_cache import RepoCache
from ahoy.harness.schemas import GraphNode
from ahoy.sandbox.paths import PathError, Snapshot, relative, resolve
from ahoy.sources import doc_tools
from ahoy.sources.models import Section
from ahoy.store import repo
from ahoy.tools.fs import MAX_ENTRIES, WalkEntry, walk

router = APIRouter(prefix="/api")


class CoverageItem(BaseModel):
    id: str
    title: str
    node_id: UUID | None


class CoverageOut(BaseModel):
    read: list[CoverageItem]
    unread: list[CoverageItem]
    truncated: bool


def _read_document(path: list[GraphNode], sections: list[Section]) -> CoverageOut:
    anchors: dict[str, UUID] = {}
    section_ids = {section.id for section in sections}
    for node in path:
        tool = node.tool
        if tool is None or tool.name != "read_section" or tool.output.startswith("error:"):
            continue
        section_id = tool.args.get("section_id")
        if isinstance(section_id, str) and section_id in section_ids:
            anchors.setdefault(section_id, node.id)
    items = [CoverageItem(id=s.id, title=s.title, node_id=anchors.get(s.id)) for s in sections]
    return CoverageOut(
        read=[i for i in items if i.node_id],
        unread=[i for i in items if not i.node_id],
        truncated=False,
    )


def _read_repo(path: list[GraphNode], snapshot_root: Path) -> CoverageOut:
    snapshot = Snapshot(snapshot_root)
    entries: list[WalkEntry] = []
    truncated = False
    for entry in walk(snapshot, snapshot.root, sys.maxsize):
        if len(entries) >= MAX_ENTRIES:
            truncated = True
            break
        entries.append(entry)
    files = [entry.rel for entry in entries if entry.kind == "file"]
    file_set = set(files)
    anchors: dict[str, UUID] = {}
    for node in path:
        tool = node.tool
        if tool is None or tool.name != "read_file":
            continue
        file_path = tool.args.get("path")
        if not isinstance(file_path, str):
            continue
        try:
            canonical = relative(snapshot, resolve(snapshot, file_path))
        except (PathError, ValueError):
            continue
        # Successful output starts with the path, which can itself look like an error.
        if tool.output.startswith("error:") and not tool.output.startswith(f"{canonical}: lines "):
            continue
        if canonical in file_set:
            anchors.setdefault(canonical, node.id)
    items = [CoverageItem(id=name, title=name, node_id=anchors.get(name)) for name in files]
    return CoverageOut(
        read=[i for i in items if i.node_id],
        unread=[i for i in items if not i.node_id],
        truncated=truncated,
    )


@router.get("/sessions/{id}/coverage", response_model=CoverageOut)
async def get_coverage(
    id: UUID,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DB,
    node_id: UUID,
) -> CoverageOut:
    """Count only successful `read_file` and `read_section` calls, including partial reads."""
    session = await load_session(request, db, user, id, Action.VIEW)
    if not await repo.node_belongs_to_session(db, session.id, node_id):
        raise HTTPException(404, {"reason": "node_not_found"})
    path = await repo.root_path(db, node_id)
    if not path:
        raise HTTPException(404, {"reason": "node_not_found"})
    if session.status != "ready":
        raise HTTPException(409, {"reason": "session_not_ready"})
    if session.source_kind != "github_repo":
        if await repo.get_document(db, session.id) is None:
            raise HTTPException(503, {"reason": "document_unavailable"})
        try:
            extracted = await asyncio.to_thread(
                doc_tools.load_extracted,
                Path(request.app.state.auth.settings.doc_store_dir),
                session.id,
            )
            result = _read_document(path, extracted.sections)
        except (OSError, ValueError):
            raise HTTPException(503, {"reason": "document_unavailable"}) from None
    else:
        cache: RepoCache = request.app.state.repo_cache
        try:
            async with AsyncExitStack() as stack:
                pin = session.repo_pin()
                root = await stack.enter_async_context(
                    cache.lease(
                        pin.repo_id,
                        pin.commit_sha,
                        preparer(request).snapshot_fetch(session),
                    )
                )
                task = asyncio.ensure_future(asyncio.to_thread(_read_repo, path, root))
                try:
                    result = await asyncio.shield(task)
                except asyncio.CancelledError:
                    while not task.done():
                        try:
                            await asyncio.wait({task})
                        except asyncio.CancelledError:
                            continue
                    if not task.cancelled():
                        task.exception()
                    raise
        except Exception as exc:
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(503, {"reason": "snapshot_unavailable"}) from None
    response.headers["Cache-Control"] = "private, no-store"
    return result
