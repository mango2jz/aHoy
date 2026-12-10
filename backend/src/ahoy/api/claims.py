"""Read claims as they are seen from a node's root path."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response

from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB
from ahoy.authz import Action, load_session
from ahoy.epistemic.status import ClaimStatus
from ahoy.harness.schemas import Claim
from ahoy.store import repo
from ahoy.store.repo import NotFoundError

router = APIRouter(prefix="/api")


class ClaimOut(Claim):
    status: ClaimStatus
    event_ids: list[UUID]


@router.get("/sessions/{id}/claims", response_model=list[ClaimOut])
async def get_claims(
    id: UUID,
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DB,
    node_id: UUID,
) -> list[ClaimOut]:
    session = await load_session(request, db, user, id, Action.VIEW)
    try:
        claims = await repo.claims_on_path(db, session.id, node_id)
    except NotFoundError:
        raise HTTPException(404, {"reason": "node_not_found"}) from None
    response.headers["Cache-Control"] = "private, no-store"
    return [
        ClaimOut.model_validate(
            {
                **item.claim.model_dump(),
                "status": item.status,
                "event_ids": [event.id for event in item.events],
            }
        )
        for item in claims
    ]
