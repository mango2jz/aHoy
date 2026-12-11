import asyncio
import logging
import stat
from contextlib import AsyncExitStack
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ahoy.api.sessions import preparer
from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.github.repo_cache import RepoCache
from ahoy.sandbox.paths import PathError, Snapshot, resolve
from ahoy.tools import ToolError
from ahoy.tools.fs import (
    MAX_LINE_CHARS,
    MAX_READ_LINES,
    BinaryFileError,
    RangeError,
    ReadFileResult,
    read_file,
)

log = logging.getLogger("ahoy.files")

router = APIRouter(prefix="/api")


class FileOut(BaseModel):
    path: str
    start_line: int
    end_line: int
    total_lines: int | None
    lines: list[str]
    clipped_lines: int
    truncated: bool
    github_url: str


def _fail(status: int, reason: str) -> HTTPException:
    return HTTPException(status, {"reason": reason})


def _not_found() -> HTTPException:
    return _fail(404, "file_not_found")


def _split(content: str) -> list[str]:
    if not content:
        return []
    lines = content.split("\n")
    if content.endswith("\n"):
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def _read(root: Path, path: str, start: int) -> tuple[ReadFileResult, list[str]]:
    snapshot = Snapshot(root=root)
    try:
        target = resolve(snapshot, path)
    except PathError as exc:
        if exc.reason == "denylisted":
            raise _fail(403, "denylisted") from None
        raise _not_found() from None
    try:
        st = target.lstat()
    except OSError:
        raise _not_found() from None
    if not stat.S_ISREG(st.st_mode):
        raise _fail(422, "not_a_file")
    try:
        result = read_file(snapshot, path, start)
    except PathError:
        raise _not_found() from None
    except BinaryFileError:
        raise _fail(422, "binary_file") from None
    except RangeError:
        raise _fail(422, "bad_range") from None
    except ToolError:
        raise _not_found() from None
    return result, _split(result.content)


async def _read_to_end(root: Path, path: str, start: int) -> tuple[ReadFileResult, list[str]]:
    task = asyncio.ensure_future(asyncio.to_thread(_read, root, path, start))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.wait({task})
            except asyncio.CancelledError:
                continue
        if not task.cancelled():
            task.exception()
        raise


@router.get("/sessions/{id}/files")
async def get_file(
    id: UUID,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DB,
    path: str,
    start: int = 1,
    end: int | None = None,
) -> FileOut:
    session = await load_session(request, db, user, id, Action.READ_FILES)
    if session.source_kind != "github_repo":
        raise _fail(422, "not_supported_for_documents")
    if session.status != "ready":
        raise HTTPException(409, {"reason": "session_not_ready"})
    if end is None:
        end = start + MAX_READ_LINES - 1
    if not 1 <= start <= end or end - start >= MAX_READ_LINES:
        raise _fail(422, "bad_range")

    cache: RepoCache = request.app.state.repo_cache
    fetch = preparer(request).snapshot_fetch(session)
    pin = session.repo_pin()
    async with AsyncExitStack() as stack:
        try:
            lease = cache.lease(pin.repo_id, pin.commit_sha, fetch)
            root = await stack.enter_async_context(lease)
        except Exception as exc:
            log.warning("session %s snapshot unavailable (%s)", session.id, type(exc).__name__)
            raise HTTPException(503, {"reason": "snapshot_unavailable"}) from None
        result, lines = await _read_to_end(root, path, start)

    lines = lines[: end - start + 1]
    end_line = start + len(lines) - 1
    response.headers["Cache-Control"] = "private, no-store"
    return FileOut(
        path=result.path,
        start_line=start,
        end_line=end_line,
        total_lines=result.total_lines,
        lines=lines,
        clipped_lines=sum(len(line) > MAX_LINE_CHARS for line in lines),
        truncated=end_line < min(end, result.total_lines),
        github_url=(
            f"https://github.com/{session.repo_full_name}/blob/{session.commit_sha}/"
            f"{quote(result.path)}#L{start}-L{max(end_line, start)}"
        ),
    )
