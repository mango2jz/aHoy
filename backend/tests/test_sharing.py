"""T27: `PUT /api/sessions/{id}/sharing` and closing the viewers' streams (P4).

Runs on committed rows with the real sessionmaker (the `env` fixture of test_api_steer),
because requests, the runner and SSE streams run concurrently. Mock provider and mock
GitHub throughout.
"""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import test_api_steer
from ahoy.api import events as events_api
from ahoy.harness.schemas import GraphNode, Session
from ahoy.store import repo
from test_api_steer import (
    CSRF,
    DEMO,
    ORIGIN,
    WAIT,
    Env,
    Gate,
    answer,
    done,
    events_url,
    kinds,
    list_dir,
    parse_sse,
    steer,
    subscribe,
    until,
)

pytestmark = pytest.mark.db

# test_api_steer's fixtures: committed rows, real sessionmaker, mock GitHub and provider.
sm = test_api_steer.sm
env = test_api_steer.env


def sharing_url(session_id: UUID | str) -> str:
    return f"/api/sessions/{session_id}/sharing"


async def put(
    client: httpx.AsyncClient, session_id: UUID, shared: bool, headers: dict[str, str] = CSRF
) -> httpx.Response:
    return await client.put(sharing_url(session_id), json={"shared": shared}, headers=headers)


async def test_owner_toggles_sharing_on_and_off(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)

    resp = await put(alice, session.id, True)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["id"], body["shared"], body["owner"], body["is_owner"]) == (
        str(session.id),
        True,
        "alice",
        True,
    )
    assert (await alice.get(f"/api/sessions/{session.id}")).json()["shared"] is True

    resp = await put(alice, session.id, False)
    assert resp.status_code == 200 and resp.json()["shared"] is False
    assert (await alice.get(f"/api/sessions/{session.id}")).json()["shared"] is False


async def test_viewer_with_access_gets_403_and_nothing_changes(env: Env) -> None:
    alice, bob = await env.client("alice"), await env.client("bob")
    session = await env.session(await env.user(alice), shared=True)
    for shared in (False, True):
        assert (await put(bob, session.id, shared)).status_code == 403
    assert (await bob.get(f"/api/sessions/{session.id}")).json()["shared"] is True


async def test_strangers_and_viewers_without_access_get_404(env: Env) -> None:
    alice, bob, mallory = [await env.client(n) for n in ("alice", "bob", "mallory")]
    owner = await env.user(alice)
    shared = await env.session(owner, shared=True)
    unshared = await env.session(owner)
    assert (await put(mallory, shared.id, False)).status_code == 404  # no repo access
    assert (await put(bob, unshared.id, True)).status_code == 404  # not shared
    env.gh.revoke_access("bob", DEMO)
    assert (await put(bob, shared.id, False)).status_code == 404  # shared, access lost
    assert (await put(alice, UUID(int=1), True)).status_code == 404  # no such session
    assert (await alice.get(f"/api/sessions/{shared.id}")).json()["shared"] is True
    assert (await alice.get(f"/api/sessions/{unshared.id}")).json()["shared"] is False


async def test_signed_out_401_and_csrf_403(env: Env) -> None:
    alice = await env.client("alice")
    session = await env.session(await env.user(alice))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://testserver"
    ) as anon:
        assert (await put(anon, session.id, True)).status_code == 401
    for headers in (
        {},
        {"Origin": ORIGIN},
        {"X-Ahoy-CSRF": "1"},
        {"Origin": "https://evil.example", "X-Ahoy-CSRF": "1"},
    ):
        assert (await put(alice, session.id, True, headers)).status_code == 403, headers
    assert (await alice.get(f"/api/sessions/{session.id}")).json()["shared"] is False


async def test_unshare_ends_viewer_stream_at_once_and_keeps_owners(env: Env) -> None:
    env.app.state.sse_recheck_s = WAIT * 10  # only the unshare can end bob's stream
    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("held", list_dir(), gate, answer("late"))
    step_id = UUID((await steer(alice, session.id, overview.id, "held")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    viewer = subscribe(env, bob, step_id)
    owner_stream = subscribe(env, alice, step_id)
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 2)

    assert (await put(alice, session.id, False)).status_code == 200
    resp = await done(viewer)  # ends while the step is still running
    assert resp.status_code == 200
    assert kinds(parse_sse(resp.text))[0] == ("status", "0")
    assert not owner_stream.done()
    assert env.app.state.bus.subscriber_count(step_id) == 1

    # The viewer's next requests are 404.
    assert (await bob.get(f"/api/sessions/{session.id}")).status_code == 404
    assert (await bob.get(events_url(step_id))).status_code == 404

    gate.release.set()
    owner_events = parse_sse((await done(owner_stream)).text)
    assert owner_events[-1].event == "waypoint"


async def test_sharing_on_closes_no_stream(env: Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("held", gate, answer("late"))
    step_id = UUID((await steer(alice, session.id, overview.id, "held")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)
    stream = subscribe(env, alice, step_id)
    await until(lambda: env.app.state.bus.subscriber_count(step_id) == 1)
    assert (await put(alice, session.id, True)).status_code == 200
    assert (await put(alice, session.id, False)).status_code == 200
    assert not stream.done()
    gate.release.set()
    assert parse_sse((await done(stream)).text)[-1].event == "waypoint"


async def test_viewer_subscribing_just_after_unshare_ends_at_once(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The viewer's access check passed before the unshare; the subscribe lands after it
    (so the unshare's close missed it). The stream still ends at once."""
    env.app.state.sse_recheck_s = WAIT * 10  # only the post-subscribe check can end it
    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    gate = Gate()
    env.providers.add("held", list_dir(), gate, answer("late"))
    step_id = UUID((await steer(alice, session.id, overview.id, "held")).json()["step_id"])
    await asyncio.wait_for(gate.reached.wait(), WAIT)

    checked, release = asyncio.Event(), asyncio.Event()
    real = events_api.load_session

    async def held_check(*args: Any, **kw: Any) -> Session:
        result = await real(*args, **kw)
        if not checked.is_set():
            checked.set()  # bob's connect-time check passed: hold before the subscribe
            await release.wait()
        return result

    monkeypatch.setattr(events_api, "load_session", held_check)
    viewer = subscribe(env, bob, step_id)
    await asyncio.wait_for(checked.wait(), WAIT)
    assert (await put(alice, session.id, False)).status_code == 200
    assert env.app.state.bus.subscriber_count(step_id) == 0
    release.set()
    resp = await done(viewer)
    assert resp.status_code == 200
    assert parse_sse(resp.text) == []
    assert env.app.state.bus.subscriber_count(step_id) == 0

    gate.release.set()
    await env.runner.drain()


async def test_unshare_during_replay_sends_the_viewer_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Subscribed and still visible, then the unshare lands while the replay is read: the
    viewer gets no status and no node event."""
    env.app.state.sse_recheck_s = WAIT * 10
    alice, bob = await env.client("alice"), await env.client("bob")
    owner = await env.user(alice)
    session = await env.session(owner, shared=True)
    overview = await env.overview(session, owner)
    assert overview.step_id is not None

    reading, release = asyncio.Event(), asyncio.Event()
    real = repo.step_nodes

    async def held_nodes(db: AsyncSession, step_id: UUID) -> list[GraphNode]:
        nodes = await real(db, step_id)
        reading.set()
        await release.wait()
        return nodes

    monkeypatch.setattr(repo, "step_nodes", held_nodes)
    viewer = subscribe(env, bob, overview.step_id)
    await asyncio.wait_for(reading.wait(), WAIT)
    assert (await put(alice, session.id, False)).status_code == 200
    release.set()
    resp = await done(viewer)
    assert resp.status_code == 200
    assert parse_sse(resp.text) == []


async def test_non_boolean_shared_is_422(env: Env) -> None:
    alice = await env.client("alice")
    session = await env.session(await env.user(alice))
    for value in ("yes", 1, "true", None):
        resp = await alice.put(sharing_url(session.id), json={"shared": value}, headers=CSRF)
        assert resp.status_code == 422, value
    resp = await alice.put(sharing_url(session.id), json={"shared": True, "extra": 1}, headers=CSRF)
    assert resp.status_code == 422
    assert (await alice.get(f"/api/sessions/{session.id}")).json()["shared"] is False
