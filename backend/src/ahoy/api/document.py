"""Read bounded ranges from a document session's extracted text."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.sources import doc_tools
from ahoy.sources.models import Paragraph
from ahoy.store import repo

router = APIRouter(prefix="/api")
MAX_PARAGRAPHS = 200
MAX_CHARS = doc_tools.READ_SECTION_MAX_CHARS


class DocumentOut(BaseModel):
    section: str
    title: str
    start_par: int
    end_par: int
    total_paragraphs: int
    paragraphs: list[Paragraph]
    truncated: bool
    final_url: str | None = None


@router.get("/sessions/{id}/document", response_model=DocumentOut, response_model_exclude_none=True)
async def get_document_text(
    id: UUID,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DB,
    section: str,
    start: int = 1,
    end: int | None = None,
) -> DocumentOut:
    session = await load_session(request, db, user, id, Action.READ_FILES)
    if session.source_kind == "github_repo":
        raise HTTPException(422, {"reason": "not_supported_for_repos"})
    if session.status != "ready":
        raise HTTPException(409, {"reason": "session_not_ready"})
    if start < 1 or (end is not None and (end < start or end - start >= MAX_PARAGRAPHS)):
        raise HTTPException(422, {"reason": "bad_range"})

    document = await repo.get_document(db, session.id)
    if document is None:
        raise HTTPException(503, {"reason": "document_unavailable"})
    try:
        extracted = await asyncio.to_thread(
            doc_tools.load_extracted, request.app.state.auth.settings.doc_store_dir, session.id
        )
    except (OSError, ValueError):
        raise HTTPException(503, {"reason": "document_unavailable"}) from None
    sec = next((item for item in extracted.sections if item.id == section), None)
    if sec is None:
        raise HTTPException(404, {"reason": "section_not_found"})
    total = len(sec.paragraphs)
    if start > max(total, 1) or (end is not None and end > total):
        raise HTTPException(422, {"reason": "bad_range"})

    selected: list[Paragraph] = []
    used = 0
    truncated = False
    for paragraph in sec.paragraphs[start - 1 : end]:
        if len(selected) == MAX_PARAGRAPHS:
            truncated = True
            break
        text = paragraph.text
        available = MAX_CHARS - used - (1 if selected else 0)
        if len(text) > available:
            if not selected:
                selected.append(paragraph.model_copy(update={"text": text[:MAX_CHARS]}))
            truncated = True
            break
        selected.append(paragraph)
        used += len(text) + (1 if len(selected) > 1 else 0)
    response.headers["Cache-Control"] = "private, no-store"
    return DocumentOut(
        section=section,
        title=sec.title,
        start_par=start,
        end_par=selected[-1].n if selected else start - 1,
        total_paragraphs=total,
        paragraphs=selected,
        truncated=truncated,
        final_url=document.final_url if document.kind == "web_url" else None,
    )
