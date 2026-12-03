"""`/api/me`: the signed-in user's profile, the private-repo notice and settings (T14)."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB, AuthState
from ahoy.harness.schemas import DEFAULT_SAFE_ALLOWLIST, CommandMode, UserSettings
from ahoy.store import auth as auth_store

router = APIRouter(prefix="/api")


class Me(BaseModel):
    id: UUID
    login: str
    avatar_url: str
    private_repo_notice_ack: bool


@router.get("/me")
async def get_me(user: CurrentUser) -> Me:
    return Me(
        id=user.id,
        login=user.github_login,
        avatar_url=user.avatar_url,
        private_repo_notice_ack=user.private_repo_notice_ack_at is not None,
    )


@router.post("/me/private-repo-notice", status_code=204)
async def ack_private_repo_notice(user: CurrentUser, db: DB) -> Response:
    """The user has read the private-repo notice (SPEC -> Creating a session, step 2)."""
    await auth_store.ack_private_repo_notice(db, user.id)
    return Response(status_code=204)


class SettingsView(UserSettings):
    """The caller's settings plus the choices the settings page offers (never a key)."""

    # Always present in a response (UserSettings defaults them on input).
    mode: CommandMode
    allowlist: list[str]
    allowed_models: list[str]
    default_allowlist: list[str]


def allowed_models(auth: AuthState) -> list[str]:
    """Operator-allowed model ids; only the configured default when ALLOWED_MODELS is unset."""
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
    # A stored value that is no longer allowed may be sent back unchanged (the client sends
    # the whole object); any new value is validated.
    if body.model != user.settings.model and body.model not in allowed_models(auth):
        raise HTTPException(status_code=422, detail={"reason": "bad_model"})
    # D1: any subset of the default Safe allowlist; anything else (e.g. `sh`) is refused.
    if body.allowlist != user.settings.allowlist and (
        len(set(body.allowlist)) != len(body.allowlist)
        or not set(body.allowlist) <= set(DEFAULT_SAFE_ALLOWLIST)
    ):
        raise HTTPException(status_code=422, detail={"reason": "bad_allowlist"})
    await auth_store.set_user_settings(db, user.id, body)
    return _view(auth, body)
