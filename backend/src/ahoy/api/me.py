import logging
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.api.repos import repo_list
from ahoy.api.sessions import preparer, purge_owned
from ahoy.auth.deps import CurrentUser, get_github_status, github_token
from ahoy.auth.sessions import DB, Auth, AuthState, clear_session_cookie
from ahoy.authz import has_repo_access
from ahoy.harness.limits import Quota, quota
from ahoy.harness.runner import StepRunner
from ahoy.harness.schemas import DEFAULT_SAFE_ALLOWLIST, CommandMode, User, UserSettings
from ahoy.store import auth as auth_store
from ahoy.store import repo

log = logging.getLogger("ahoy.me")

PURGE_PASSES = 3

router = APIRouter(prefix="/api")


class Me(BaseModel):
    id: UUID
    login: str
    avatar_url: str | None
    google_email: str | None
    github: Literal["linked", "reconnect", "none"]
    google: bool
    private_repo_notice_ack: bool
    quota: Quota


@router.get("/me")
async def get_me(request: Request, user: CurrentUser, auth: Auth, db: DB) -> Me:
    runner: StepRunner = request.app.state.runner
    return Me(
        id=user.id,
        login=user.handle or "",
        avatar_url=user.avatar_url,
        google_email=user.google_email,
        github=await get_github_status(auth, db, user),
        google=user.google_sub is not None,
        private_repo_notice_ack=user.private_repo_notice_ack_at is not None,
        quota=await quota(db, user.id, runner.limits),
    )


@router.post("/me/private-repo-notice", status_code=204)
async def ack_private_repo_notice(user: CurrentUser, db: DB) -> Response:
    """The user has read the private-repo notice (SPEC -> Creating a session, step 2)."""
    await auth_store.ack_private_repo_notice(db, user.id)
    return Response(status_code=204)


@router.post("/me/document-notice", status_code=204)
async def ack_document_notice(user: CurrentUser, db: DB) -> Response:
    """The user has read the one-time document notice (US20): a Link or Upload session
    sends the document's text to Google. Until then those routes answer 409."""
    await repo.ack_document_notice(db, user.id)
    return Response(status_code=204)


class SettingsView(UserSettings):
    """The caller's settings plus the choices the settings page offers (never a key)."""

    mode: CommandMode
    allowlist: list[str]
    allowed_models: list[str]
    default_allowlist: list[str]


def allowed_models(auth: AuthState) -> list[str]:
    listed = [m.strip() for m in (auth.settings.allowed_models or "").split(",") if m.strip()]
    return listed if auth.default_model in listed else [auth.default_model, *listed]


def _view(auth: AuthState, s: UserSettings) -> SettingsView:
    return SettingsView(
        **s.model_dump(),
        allowed_models=allowed_models(auth),
        default_allowlist=list(DEFAULT_SAFE_ALLOWLIST),
    )


@router.get("/me/settings")
async def get_settings(request: Request, user: CurrentUser) -> SettingsView:
    return _view(request.app.state.auth, user.settings)


@router.put("/me/settings")
async def put_settings(
    request: Request, user: CurrentUser, db: DB, body: UserSettings
) -> SettingsView:
    """Only the caller's future steps change (steps copy the settings at admission)."""
    auth: AuthState = request.app.state.auth
    if body.model != user.settings.model and body.model not in allowed_models(auth):
        raise HTTPException(status_code=422, detail={"reason": "bad_model"})
    if body.allowlist != user.settings.allowlist and (
        len(set(body.allowlist)) != len(body.allowlist)
        or not set(body.allowlist) <= set(DEFAULT_SAFE_ALLOWLIST)
    ):
        raise HTTPException(status_code=422, detail={"reason": "bad_allowlist"})
    await auth_store.set_user_settings(db, user.id, body)
    return _view(auth, body)


class InaccessibleSession(BaseModel):
    id: UUID
    repo_full_name: str
    created_at: datetime


@router.get("/me/inaccessible-sessions")
async def inaccessible_sessions(user: CurrentUser, auth: Auth, db: DB) -> list[InaccessibleSession]:
    """The user's own sessions hidden by lost repo access, newest first (for deletion
    only). GitHub being unavailable is 503, never read as "no access"."""
    if await get_github_status(auth, db, user) != "linked":
        return []
    inaccessible = [
        InaccessibleSession(id=s.id, repo_full_name=s.repo_full_name, created_at=s.created_at)
        for s in await repo.list_owned_sessions(db, user.id)
        if not await has_repo_access(auth, db, user, s)
    ]
    if inaccessible and await get_github_status(auth, db, user) == "reconnect":
        return []
    return inaccessible


class DeleteAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_login: str


async def _revoke_grant(auth: AuthState, db: AsyncSession, user: User) -> None:
    try:
        token = await github_token(auth, db, user)
        if token is None:
            return
        await auth.github.revoke_grant(token)
    except Exception as exc:
        log.warning("user %s: revoking the GitHub grant failed (%s)", user.id, type(exc).__name__)


@router.delete("/me", status_code=204)
async def delete_account(
    body: DeleteAccount, request: Request, user: CurrentUser, auth: Auth, db: DB
) -> Response:
    handle = user.handle
    if not handle or body.confirm_login.casefold() != handle.casefold():
        raise HTTPException(400, {"reason": "confirm_login_mismatch"})
    runner: StepRunner = request.app.state.runner
    runner.begin_user_delete(user.id)
    try:
        for _ in range(PURGE_PASSES):
            owned = [s.id for s in await repo.list_owned_sessions(db, user.id)]
            if not owned:
                break
            await purge_owned(runner, db, user.id, owned, preparer(request).doc_store)
        try:
            if await get_github_status(auth, db, user) == "linked":
                await _revoke_grant(auth, db, user)
        except Exception as exc:
            log.warning(
                "user %s: revoking the GitHub grant failed (%s)", user.id, type(exc).__name__
            )
        await auth_store.delete_user(db, user.id)
    finally:
        runner.end_user_delete(user.id)
    if auth.access is not None:
        auth.access.invalidate_user(user.id)
    repo_list(request).invalidate_user(user.id)
    response = Response(status_code=204)
    clear_session_cookie(response, auth.settings)
    return response
