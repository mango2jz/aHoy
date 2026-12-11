from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from ahoy.api.sessions import SessionOut, session_out
from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.harness.events import EventBus
from ahoy.store import repo
from ahoy.store.repo import NotFoundError

router = APIRouter(prefix="/api")


class SharingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shared: StrictBool


@router.put("/sessions/{id}/sharing")
async def put_sharing(
    id: UUID, body: SharingRequest, request: Request, user: CurrentUser, db: DB
) -> SessionOut:
    session = await load_session(request, db, user, id, Action.TOGGLE_SHARE)
    if session.source_kind != "github_repo":
        raise HTTPException(422, {"reason": "sharing_not_supported"})
    try:
        updated = await repo.set_session_shared(db, session.id, body.shared)
    except NotFoundError:
        raise HTTPException(404, "not found") from None
    if not body.shared:
        bus: EventBus = request.app.state.bus
        bus.close_session_streams(session.id, keep_user=session.owner_id)
    return session_out(updated, user.github_login, True)
