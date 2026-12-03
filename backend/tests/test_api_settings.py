"""T14: GET/PUT /api/me/settings (spec/sandbox.md -> API, Command modes)."""

from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.harness.schemas import DEFAULT_SAFE_ALLOWLIST, UserSettings
from ahoy.store import auth as auth_store
from test_api_repos import CSRF, make_api_app, signed_in

pytestmark = pytest.mark.db


@pytest.fixture
def app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    return make_api_app(db, tmp_path / "cache")


def body(**over: object) -> dict[str, object]:
    return {"mode": "safe", "allowlist": list(DEFAULT_SAFE_ALLOWLIST), "model": "mock", **over}


async def test_default_is_safe_and_lists_choices(app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        s = (await alice.get("/api/me/settings")).json()
        assert s["mode"] == "safe"
        assert s["allowlist"] == list(DEFAULT_SAFE_ALLOWLIST)
        assert s["model"] == "mock" and s["allowed_models"] == ["mock"]
        assert s["default_allowlist"] == list(DEFAULT_SAFE_ALLOWLIST)
        assert set(s) == {"mode", "allowlist", "model", "allowed_models", "default_allowlist"}


async def test_round_trip_and_subset_allowlist(app: FastAPI, db: AsyncSession) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        new = body(mode="auto", allowlist=["ls", "git log"])
        resp = await alice.put("/api/me/settings", json=new, headers=CSRF)
        assert resp.status_code == 200, resp.text
        got = (await alice.get("/api/me/settings")).json()
        assert got["mode"] == "auto" and got["allowlist"] == ["ls", "git log"]
        uid = UUID((await alice.get("/api/me")).json()["id"])
        user = await auth_store.get_user(db, uid)
        assert user is not None and user.settings.mode == "auto"
        # re-adding a default after removing it is fine; an empty list is a subset too
        resp = await alice.put("/api/me/settings", json=body(allowlist=[]), headers=CSRF)
        assert resp.status_code == 200
        resp = await alice.put("/api/me/settings", json=body(allowlist=["ls", "cat"]), headers=CSRF)
        assert resp.status_code == 200


@pytest.mark.parametrize(
    "bad",
    [
        {"mode": "yolo"},
        {"model": "gemini-evil"},
        {"allowlist": ["ls", "sh"]},
        {"allowlist": ["ls", "ls"]},
        {"allowlist": "ls"},
        {"extra": 1},
    ],
)
async def test_invalid_is_422_and_nothing_changes(app: FastAPI, bad: dict[str, object]) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        resp = await alice.put("/api/me/settings", json=body(**bad), headers=CSRF)
        assert resp.status_code == 422
        assert (await alice.get("/api/me/settings")).json()["mode"] == "safe"


async def test_other_users_untouched(app: FastAPI) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        bob = await signed_in(stack, app, "bob")
        await alice.put("/api/me/settings", json=body(mode="read_only"), headers=CSRF)
        assert (await bob.get("/api/me/settings")).json()["mode"] == "safe"
        assert (await alice.get("/api/me/settings")).json()["mode"] == "read_only"


async def test_signed_out_is_401_and_csrf_applies(app: FastAPI) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/me/settings")).status_code == 401
        assert (await client.put("/api/me/settings", json=body(), headers=CSRF)).status_code == 401
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        for headers in ({}, {"Origin": CSRF["Origin"]}, {"X-Ahoy-CSRF": "1"}):
            resp = await alice.put("/api/me/settings", json=body(mode="auto"), headers=headers)
            assert resp.status_code == 403
        assert (await alice.get("/api/me/settings")).json()["mode"] == "safe"


async def test_stale_stored_values_may_be_sent_back_unchanged(
    app: FastAPI, db: AsyncSession
) -> None:
    async with AsyncExitStack() as stack:
        alice = await signed_in(stack, app, "alice")
        uid = UUID((await alice.get("/api/me")).json()["id"])
        stale = UserSettings(model="retired", allowlist=["ls", "sh"])
        await auth_store.set_user_settings(db, uid, stale)
        # a plain mode switch sends the whole object, stale values included
        resp = await alice.put(
            "/api/me/settings",
            json={"mode": "auto", "allowlist": ["ls", "sh"], "model": "retired"},
            headers=CSRF,
        )
        assert resp.status_code == 200, resp.text
        # a different disallowed model, or a different non-subset allowlist, is still refused
        resp = await alice.put(
            "/api/me/settings",
            json={"mode": "auto", "allowlist": ["ls", "sh"], "model": "other"},
            headers=CSRF,
        )
        assert resp.status_code == 422
        resp = await alice.put(
            "/api/me/settings",
            json={"mode": "auto", "allowlist": ["ls", "sh", "bash"], "model": "retired"},
            headers=CSRF,
        )
        assert resp.status_code == 422
