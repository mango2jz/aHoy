"""T22: the route sweep (SPEC -> Authorization). Every route of the real app is enumerated:

- every `/api/*` route except `/api/health` answers 401 when signed out (CSRF headers sent,
  so the 401 comes from auth, not from the CSRF check);
- every state-changing route except `/webhooks/github` answers 403 without the CSRF headers;
- every `/api/*` route with a path parameter (any name, any converter, any method incl.
  HEAD) must have a SWEEP_TABLE entry, and each entry is exercised for four callers:
    owner              alice, on her own shared session
    shared_viewer      bob (can read the repo), on alice's shared session
    not_shared_viewer  bob, on alice's unshared session
    stranger           mallory (cannot read the private repo), on alice's unshared session

Document sessions (T46): every SWEEP_TABLE entry answers 404 to bob and to mallory on
alice's document session, with zero mock-GitHub calls during those requests.

Path parameters are filled by name (FILL_RULES): `id`/`session_id` -> the session,
`step_id` -> a failed (interrupted) step of it, steered from a waypoint, `node_id` -> its
root node, `parent_id` (JSON bodies) -> that waypoint, which can be steered. A parameter
without a rule fails with "add a fill rule". A route added without an entry fails
`test_every_id_route_has_a_sweep_entry`. Test-only apps
with dummy routes prove that mechanism and that entries are really exercised.
"""

import re
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy import authz
from ahoy.app import create_app
from ahoy.auth import crypto, sessions
from ahoy.auth.deps import CurrentUser
from ahoy.auth.sessions import DB, AuthState
from ahoy.authz import Action
from ahoy.config import Settings
from ahoy.github.repo_cache import RepoCache
from ahoy.harness.schemas import GraphNode, KeyPoint, Session, Waypoint
from ahoy.store import auth as auth_store
from ahoy.store import repo
from ahoy.store.models import GraphNodeRow, StepRow
from conftest import GitHubCalls, MakeDocSession, MakeSession, SameSession, SignUp

ORIGIN = "http://127.0.0.1:5173"
CSRF = {"Origin": ORIGIN, "X-Ahoy-CSRF": "1"}
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
PUBLIC_API = frozenset({"/api/health"})
CSRF_EXEMPT = frozenset({"/webhooks/github"})
PATH_PARAM = re.compile(r"\{(\w+)(?::\w+)?\}")  # {name} or {name:converter}
# Path parameter name -> which object of the session under test fills it.
FILL_RULES = {
    "id": "session",
    "session_id": "session",
    "step_id": "step",
    "node_id": "node",
    "parent_id": "parent",  # a steerable node: the waypoint the failed step steered from
}
ANY_ID = "00000000-0000-4000-8000-000000000000"
SWEEP_FILE = "README.md"  # in the snapshot seeded for every sweep session (seed_snapshot)


@dataclass(frozen=True)
class Expect:
    owner: int
    shared_viewer: int
    stranger: int
    not_shared_viewer: int
    google_only: int = 404
    query: Mapping[str, str] | None = None  # query parameters the route needs
    # JSON body the route needs; a "{name}" string value is filled like a path parameter.
    json: Mapping[str, Any] | None = None


# (path, METHOD) -> expected status per caller. Every id route of the app must be here.
# T23b adds /api/sessions/{id}; later tasks add theirs with the route.
SWEEP_TABLE: dict[tuple[str, str], Expect] = {
    ("/api/sessions/{id}", "GET"): Expect(
        owner=200, shared_viewer=200, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/files", "GET"): Expect(
        owner=200,
        shared_viewer=200,
        stranger=404,
        not_shared_viewer=404,
        query={"path": SWEEP_FILE},
    ),
    ("/api/sessions/{id}/document", "GET"): Expect(
        owner=422,
        shared_viewer=422,
        stranger=404,
        not_shared_viewer=404,
        query={"section": "s1"},
    ),
    ("/api/sessions/{id}/claims", "GET"): Expect(
        owner=200,
        shared_viewer=200,
        stranger=404,
        not_shared_viewer=404,
        query={"node_id": "{node_id}"},
    ),
    ("/api/sessions/{id}/coverage", "GET"): Expect(
        owner=200,
        shared_viewer=200,
        stranger=404,
        not_shared_viewer=404,
        query={"node_id": "{node_id}"},
    ),
    ("/api/sessions/{id}/intake", "POST"): Expect(
        owner=409, shared_viewer=403, stranger=404, not_shared_viewer=404, json={}
    ),
    ("/api/sessions/{id}/intake/retry", "POST"): Expect(
        owner=409, shared_viewer=403, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/overview/retry", "POST"): Expect(
        owner=409, shared_viewer=403, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/steer", "POST"): Expect(
        owner=201,
        shared_viewer=403,
        stranger=404,
        not_shared_viewer=404,
        json={"parent_id": "{parent_id}", "wedge": "deeper", "instruction": "sweep"},
    ),
    ("/api/steps/{step_id}/events", "GET"): Expect(
        owner=200, shared_viewer=200, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/steps/{step_id}/dismiss", "POST"): Expect(
        owner=204, shared_viewer=403, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/steps/{step_id}/retry", "POST"): Expect(
        owner=201, shared_viewer=403, stranger=404, not_shared_viewer=404
    ),
    ("/api/sessions/{id}/sharing", "PUT"): Expect(
        owner=200,
        shared_viewer=403,
        stranger=404,
        not_shared_viewer=404,
        json={"shared": False},
    ),
    ("/api/sessions/{id}", "DELETE"): Expect(
        owner=204, shared_viewer=403, stranger=404, not_shared_viewer=404
    ),
}


# --- route enumeration ----------------------------------------------------------------


@dataclass(frozen=True)
class RouteInfo:
    path: str  # as declared, converters included
    path_format: str  # as OpenAPI shows it
    methods: frozenset[str]
    in_schema: bool

    @property
    def params(self) -> list[str]:
        return PATH_PARAM.findall(self.path)


def iter_routes(routes: Any, prefix: str = "") -> Iterator[RouteInfo]:
    """Every route, looking inside included routers (FastAPI 0.165 wraps them)."""
    for route in routes:
        sub = getattr(route, "original_router", None)
        if sub is not None:
            context = getattr(route, "include_context", None)
            yield from iter_routes(sub.routes, prefix + getattr(context, "prefix", ""))
        elif isinstance(getattr(route, "path", None), str):
            yield RouteInfo(
                prefix + route.path,
                prefix + getattr(route, "path_format", route.path),
                frozenset(getattr(route, "methods", None) or ()),
                bool(getattr(route, "include_in_schema", True)),
            )


def app_routes(app: FastAPI) -> list[RouteInfo]:
    """The app's routes, cross-checked against its OpenAPI paths and methods."""
    found = list(iter_routes(app.routes))
    schema: dict[str, set[str]] = {}
    for info in found:
        if info.in_schema:
            schema.setdefault(info.path_format, set()).update(m.lower() for m in info.methods)
    openapi = {path: set(ops) for path, ops in app.openapi()["paths"].items()}
    assert schema == openapi, "route walk and OpenAPI disagree"
    return found


def missing_sweep_entries(
    app: FastAPI, table: Mapping[tuple[str, str], Expect]
) -> list[tuple[str, str]]:
    return sorted(
        (info.path, method)
        for info in app_routes(app)
        if info.path.startswith("/api/") and info.params
        for method in info.methods
        if (info.path, method) not in table
    )


def check_sweep_table(app: FastAPI, table: Mapping[tuple[str, str], Expect]) -> None:
    unfillable = sorted(
        f"{{{name}}} in {info.path}"
        for info in app_routes(app)
        if info.path.startswith("/api/")
        for name in info.params
        if name not in FILL_RULES
    )
    if unfillable:
        pytest.fail(
            f"no fill rule for {', '.join(unfillable)}: add a fill rule to FILL_RULES "
            "(and to _fill) so the sweep can build a real URL",
            pytrace=False,
        )
    missing = missing_sweep_entries(app, table)
    if missing:
        listed = ", ".join(f"{method} {path}" for path, method in missing)
        pytest.fail(
            f"/api routes with a path parameter but no SWEEP_TABLE entry: {listed}. "
            "Add an Expect(owner, shared_viewer, stranger, not_shared_viewer) for each.",
            pytrace=False,
        )
    present = {(i.path, m) for i in app_routes(app) for m in i.methods}
    stale = sorted(set(table) - present)
    assert not stale, f"SWEEP_TABLE entries for routes that do not exist: {stale}"


# --- app + callers --------------------------------------------------------------------


def _settings(cache_dir: Path) -> Settings:
    return Settings(
        _env_file=None,
        ahoy_env="test",
        database_url=None,
        app_origin=ORIGIN,
        token_encryption_key=crypto.generate_key(),
        repo_cache_dir=str(cache_dir),
        google_client_id="mock-google-client",
        google_client_secret="mock-google-secret",
        doc_store_dir=str(cache_dir / "docs"),
    )


def make_app(db: AsyncSession, cache_dir: Path) -> FastAPI:
    """The real app (mock provider + mock GitHub), bound to the test's DB session."""
    app = create_app(_settings(cache_dir), "mock", "mock", "mock")

    async def override() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[sessions.get_db] = override
    auth: AuthState = app.state.auth
    auth.sessionmaker = SameSession(db).maker()
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def _signed_in(
    stack: AsyncExitStack, app: FastAPI, name: str, provider: str = "github"
) -> httpx.AsyncClient:
    client = await stack.enter_async_context(_client(app))
    resp = await client.get("/auth/mock/login", params={"user": name, "provider": provider})
    assert resp.status_code == 303, resp.text
    return client


async def _fill(
    db: AsyncSession, path: str, session: Session, made: dict[UUID, dict[str, str]]
) -> str:
    """`path` with every parameter replaced by the matching id of `session` (FILL_RULES).
    `made` remembers the step and node per session across calls."""
    ids = made.setdefault(session.id, {"session": str(session.id)})
    for name in PATH_PARAM.findall(path):
        kind = FILL_RULES.get(name)
        if kind is None:
            pytest.fail(f"no fill rule for {{{name}}} in {path}: add a fill rule", pytrace=False)
        if kind == "node" and kind not in ids:
            root = (await repo.load_nodes(db, session.id))[0]
            ids["node"] = str(root.id)
        if kind in ("step", "parent") and "step" not in ids:
            waypoint = await _waypoint(db, session)
            step = await repo.create_step(
                db,
                session_id=session.id,
                parent_node_id=waypoint.id,
                steered_by=session.owner_id,
                wedge="deeper",
                instruction="sweep",
                mode="safe",
                provider="mock",
                model="mock",
            )
            # Closed (failed), so its event stream ends after the replay and it can be
            # dismissed or retried.
            await repo.mark_interrupted(db, step.id)
            ids["step"], ids["parent"] = str(step.id), str(waypoint.id)
    return PATH_PARAM.sub(lambda m: ids[FILL_RULES[m.group(1)]], path)


async def _waypoint(db: AsyncSession, session: Session) -> GraphNode:
    """An Overview step closed with a waypoint off the root (not run)."""
    root = (await repo.load_nodes(db, session.id))[0]
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=None,
        steered_by=session.owner_id,
        wedge="overview",
        instruction="sweep",
        mode="safe",
        provider="mock",
        model="mock",
    )
    waypoint = Waypoint(
        title="t",
        summary="s",
        key_points=[KeyPoint(text="a."), KeyPoint(text="b.")],
        refs=[],
        next_moves=[],
        confidence="low",
    )
    node = GraphNode(
        id=uuid4(),
        session_id=session.id,
        step_id=step.id,
        parent_id=root.id,
        kind="waypoint",
        mode="safe",
        waypoint=waypoint,
        model="mock",
        created_at=datetime.now(UTC),
    )
    _step, stored = await repo.close_step(db, step.id, "done", node)
    return stored


async def seed_snapshot(app: FastAPI, session: Session) -> None:
    """Cache a tiny snapshot under the key every `make_session` session uses (same repo
    and SHA), so file routes have a file to serve."""

    async def fetch(dest: Path) -> None:
        (dest / SWEEP_FILE).write_text("sweep\n")

    cache: RepoCache = app.state.repo_cache
    async with cache.lease(session.repo_id, session.commit_sha, fetch):
        pass


async def _fill_json(
    db: AsyncSession, body: Mapping[str, Any], session: Session, made: dict[UUID, dict[str, str]]
) -> dict[str, Any]:
    return {
        k: await _fill(db, v, session, made) if isinstance(v, str) else v for k, v in body.items()
    }


async def _send(client: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    if method not in SAFE_METHODS:
        kw.setdefault("json", {})
    return await client.request(method, url, **kw)


async def run_sweep(
    app: FastAPI,
    db: AsyncSession,
    make_session: MakeSession,
    table: Mapping[tuple[str, str], Expect],
) -> int:
    """Exercise every entry for repo viewers and a Google-only caller."""
    sent = 0
    made: dict[UUID, dict[str, str]] = {}
    async with AsyncExitStack() as stack:
        alice, bob, mallory = [
            await _signed_in(stack, app, name) for name in ("alice", "bob", "mallory")
        ]
        carol = await _signed_in(stack, app, "carol", "google")
        me = (await alice.get("/api/me")).json()
        owner = await auth_store.get_user(db, UUID(me["id"]))
        assert owner is not None
        for (path, method), expect in table.items():
            # Fresh sessions per entry: an entry may change or delete its session.
            shared = await make_session(owner, shared=True)
            unshared = await make_session(owner)
            public_shared = await make_session(owner, repo_id=7002, shared=True)
            public_unshared = await make_session(owner, repo_id=7002)
            # The owner goes last, so an owner-only effect cannot hide the others' answers.
            cases = (
                ("shared_viewer", bob, shared, expect.shared_viewer),
                ("not_shared_viewer", bob, unshared, expect.not_shared_viewer),
                ("stranger", mallory, unshared, expect.stranger),
                ("google_only_shared_private", carol, shared, expect.google_only),
                ("google_only_unshared_private", carol, unshared, expect.google_only),
                ("google_only_shared_public", carol, public_shared, expect.google_only),
                ("google_only_unshared_public", carol, public_unshared, expect.google_only),
                ("owner", alice, shared, expect.owner),
            )
            await seed_snapshot(app, shared)
            await seed_snapshot(app, public_shared)
            for role, client, session, want in cases:
                url = await _fill(db, path, session, made)
                extra: dict[str, Any] = {}
                if expect.json is not None:
                    extra["json"] = await _fill_json(db, expect.json, session, made)
                params = (
                    {
                        key: await _fill(db, value, session, made)
                        for key, value in expect.query.items()
                    }
                    if expect.query is not None
                    else None
                )
                resp = await _send(client, method, url, headers=CSRF, params=params, **extra)
                # A started step must not share the test's DB session with the next call.
                runner = getattr(app.state, "runner", None)
                if runner is not None:
                    await runner.drain()
                sent += 1
                assert resp.status_code == want, (
                    f"{method} {path} as {role}: got {resp.status_code}, want {want}"
                )
    return sent


@pytest.fixture
def app(db: AsyncSession, tmp_path: Path) -> FastAPI:
    return make_app(db, tmp_path / "cache")


# --- the real app ---------------------------------------------------------------------


def test_route_walk_matches_openapi(app: FastAPI) -> None:
    paths = {info.path for info in app_routes(app)}
    assert {"/api/health", "/api/me", "/auth/logout"} <= paths


def test_every_id_route_has_a_sweep_entry(app: FastAPI) -> None:
    check_sweep_table(app, SWEEP_TABLE)


@pytest.mark.db
async def test_api_routes_401_signed_out(app: FastAPI) -> None:
    checked = []
    async with _client(app) as client:
        for info in app_routes(app):
            if not info.path.startswith("/api/") or info.path in PUBLIC_API:
                continue
            for method in info.methods:
                url = PATH_PARAM.sub(ANY_ID, info.path)  # any id: auth comes first
                resp = await _send(client, method, url, headers=CSRF)
                assert resp.status_code == 401, f"{method} {info.path}: {resp.status_code}"
                checked.append((method, info.path))
    assert ("GET", "/api/me") in checked


@pytest.mark.db
async def test_state_changing_routes_need_csrf(app: FastAPI) -> None:
    checked = []
    async with _client(app) as client:
        for info in app_routes(app):
            if info.path in CSRF_EXEMPT:
                continue
            for method in info.methods - SAFE_METHODS:
                for headers in ({}, {"Origin": ORIGIN}, {"X-Ahoy-CSRF": "1"}):
                    resp = await _send(client, method, info.path, headers=headers)
                    assert resp.status_code == 403, f"{method} {info.path} with {headers}"
                checked.append((method, info.path))
    assert ("POST", "/auth/logout") in checked


@pytest.mark.db
async def test_sweep_table_entries_hold(
    app: FastAPI, db: AsyncSession, make_session: MakeSession
) -> None:
    sent = await run_sweep(app, db, make_session, SWEEP_TABLE)
    assert sent == 8 * len(SWEEP_TABLE)


@pytest.mark.db
async def test_repo_stranger_cannot_read_shared_claims_or_coverage(
    app: FastAPI, db: AsyncSession, make_session: MakeSession
) -> None:
    async with AsyncExitStack() as stack:
        alice, mallory = [await _signed_in(stack, app, name) for name in ("alice", "mallory")]
        me = (await alice.get("/api/me")).json()
        owner = await auth_store.get_user(db, UUID(me["id"]))
        assert owner is not None
        session = await make_session(owner, shared=True)
        await seed_snapshot(app, session)
        root = (await repo.load_nodes(db, session.id))[0]
        for resource in ("claims", "coverage"):
            response = await mallory.get(
                f"/api/sessions/{session.id}/{resource}", params={"node_id": str(root.id)}
            )
            assert response.status_code == 404


@pytest.mark.db
async def test_failed_step_actions_refused_without_mutation(
    app: FastAPI, db: AsyncSession, make_session: MakeSession
) -> None:
    """Dismiss and Retry: 403 for a viewer, 404 for a stranger and for a step of another
    session (even the owner's); nothing is written on any refusal."""
    made: dict[UUID, dict[str, str]] = {}
    async with AsyncExitStack() as stack:
        alice, bob, mallory = [
            await _signed_in(stack, app, name) for name in ("alice", "bob", "mallory")
        ]
        owner = await auth_store.get_user(db, UUID((await alice.get("/api/me")).json()["id"]))
        assert owner is not None
        shared = await make_session(owner, shared=True)
        other = await make_session(owner, shared=True)
        await _fill(db, "/{step_id}", shared, made)
        foreign = (await _fill(db, "/{step_id}", other, made)).lstrip("/")
        step = made[shared.id]["step"]
        before = {s: await repo.session_steps(db, s) for s in (shared.id, other.id)}
        for action in ("dismiss", "retry"):
            cases = (
                (bob, step, 403),
                (mallory, step, 404),
                (alice, foreign, 404),  # another session's step: mismatched
                (alice, ANY_ID, 404),  # no such step
            )
            for client, step_id, want in cases:
                url = f"/api/sessions/{shared.id}/steps/{step_id}/{action}"
                resp = await _send(client, "POST", url, headers=CSRF)
                assert resp.status_code == want, f"{action} {step_id}: {resp.status_code}"
        for sid in (shared.id, other.id):
            assert await repo.session_steps(db, sid) == before[sid]
            assert await repo.dismissed_step_ids(db, sid) == set()


# --- document sessions (T46) ---------------------------------------------------------


@pytest.mark.db
async def test_document_session_404_on_every_route_without_github(
    app: FastAPI, db: AsyncSession, make_doc_session: MakeDocSession
) -> None:
    made: dict[UUID, dict[str, str]] = {}
    sent = owner_gets = 0
    async with AsyncExitStack() as stack:
        alice, bob, mallory = [
            await _signed_in(stack, app, name) for name in ("alice", "bob", "mallory")
        ]
        carol = await _signed_in(stack, app, "carol", "google")
        owner = await auth_store.get_user(db, UUID((await alice.get("/api/me")).json()["id"]))
        assert owner is not None
        calls = GitHubCalls(app)
        for (path, method), expect in SWEEP_TABLE.items():
            session = await make_doc_session(owner)
            url = await _fill(db, path, session, made)
            params = (
                {key: await _fill(db, value, session, made) for key, value in expect.query.items()}
                if expect.query is not None
                else None
            )
            extra: dict[str, Any] = {}
            if expect.json is not None:
                extra["json"] = await _fill_json(db, expect.json, session, made)
            for role, client in (("bob", bob), ("mallory", mallory), ("carol", carol)):
                resp = await _send(client, method, url, headers=CSRF, params=params, **extra)
                sent += 1
                assert resp.status_code == 404, f"{method} {path} as {role}: {resp.status_code}"
            if method == "GET":  # the 404s above are not just "every document is hidden"
                owner_gets += 1
                resp = await _send(alice, method, url, headers=CSRF, params=params)
                assert resp.status_code != 404, f"{method} {path} as owner: 404"
        assert calls.names == []
    assert sent == 3 * len(SWEEP_TABLE)
    assert owner_gets == sum(method == "GET" for _path, method in SWEEP_TABLE)


@pytest.mark.db
async def test_document_files_422_for_owner(
    app: FastAPI, db: AsyncSession, make_doc_session: MakeDocSession
) -> None:
    async with AsyncExitStack() as stack:
        alice = await _signed_in(stack, app, "alice")
        owner = await auth_store.get_user(db, UUID((await alice.get("/api/me")).json()["id"]))
        assert owner is not None
        session = await make_doc_session(owner)
        calls = GitHubCalls(app)
        resp = await alice.get(f"/api/sessions/{session.id}/files", params={"path": SWEEP_FILE})
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"] == {"reason": "not_supported_for_documents"}
        assert calls.names == []


@pytest.mark.db
@pytest.mark.parametrize("shared", [True, False])
async def test_document_sharing_422_for_owner_nothing_written(
    app: FastAPI, db: AsyncSession, make_doc_session: MakeDocSession, shared: bool
) -> None:
    async with AsyncExitStack() as stack:
        alice, bob = [await _signed_in(stack, app, name) for name in ("alice", "bob")]
        owner = await auth_store.get_user(db, UUID((await alice.get("/api/me")).json()["id"]))
        assert owner is not None
        session = await make_doc_session(owner)
        url = f"/api/sessions/{session.id}/sharing"
        calls = GitHubCalls(app)
        resp = await alice.put(url, headers=CSRF, json={"shared": shared})
        assert resp.status_code == 422, resp.text
        assert resp.json()["detail"] == {"reason": "sharing_not_supported"}
        resp = await bob.put(url, headers=CSRF, json={"shared": shared})
        assert resp.status_code == 404
        assert calls.names == []
    stored = await repo.get_session(db, session.id)
    assert stored is not None and stored.shared is False


# --- the mechanism, proved on test-only routes ----------------------------------------


def _add_dummy_routes(app: FastAPI) -> None:
    async def run(request: Request, user: CurrentUser, db: DB, sid: UUID, action: Action) -> None:
        await authz.load_session(request, db, user, sid, action)

    @app.get("/api/_sweep/sessions/{session_id}")
    async def view(session_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        await run(request, user, db, session_id, Action.VIEW)
        return Response(status_code=200)

    @app.post("/api/_sweep/sessions/{session_id}/steer")
    async def steer(session_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        await run(request, user, db, session_id, Action.STEER)
        return Response(status_code=200)

    @app.delete("/api/_sweep/sessions/{id}")
    async def delete(id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        await run(request, user, db, id, Action.DELETE)
        return Response(status_code=204)

    @app.get("/api/_sweep/conv/{session_id:uuid}")
    async def conv(session_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        await run(request, user, db, session_id, Action.VIEW)
        return Response(status_code=200)

    @app.api_route("/api/_sweep/head/{session_id}", methods=["HEAD"])
    async def head(session_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        await run(request, user, db, session_id, Action.VIEW)
        return Response(status_code=200)

    @app.get("/api/_sweep/nodes/{node_id}")
    async def node(node_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        stmt = select(GraphNodeRow.session_id).where(GraphNodeRow.id == node_id)
        sid = (await db.execute(stmt)).scalar_one()
        await run(request, user, db, sid, Action.VIEW)
        return Response(status_code=200)

    @app.get("/api/_sweep/steps/{step_id}")
    async def step(step_id: UUID, request: Request, user: CurrentUser, db: DB) -> Response:
        sid = (
            await db.execute(select(StepRow.session_id).where(StepRow.id == step_id))
        ).scalar_one()
        await run(request, user, db, sid, Action.SUBSCRIBE)
        return Response(status_code=200)


DUMMY_TABLE = {
    ("/api/_sweep/sessions/{session_id}", "GET"): Expect(200, 200, 404, 404),
    ("/api/_sweep/sessions/{session_id}/steer", "POST"): Expect(200, 403, 404, 404),
    ("/api/_sweep/sessions/{id}", "DELETE"): Expect(204, 403, 404, 404),
    ("/api/_sweep/conv/{session_id:uuid}", "GET"): Expect(200, 200, 404, 404),
    ("/api/_sweep/head/{session_id}", "HEAD"): Expect(200, 200, 404, 404),
    ("/api/_sweep/nodes/{node_id}", "GET"): Expect(200, 200, 404, 404),
    ("/api/_sweep/steps/{step_id}", "GET"): Expect(200, 200, 404, 404),
}


def test_missing_entry_fails(app: FastAPI) -> None:
    _add_dummy_routes(app)
    assert missing_sweep_entries(app, SWEEP_TABLE) == sorted(DUMMY_TABLE)
    with pytest.raises(pytest.fail.Exception, match=r"GET /api/_sweep/sessions/\{session_id\}"):
        check_sweep_table(app, SWEEP_TABLE)
    check_sweep_table(app, {**SWEEP_TABLE, **DUMMY_TABLE})


def test_converter_and_head_only_routes_need_entries(app: FastAPI) -> None:
    _add_dummy_routes(app)
    missing = missing_sweep_entries(app, SWEEP_TABLE)
    assert ("/api/_sweep/conv/{session_id:uuid}", "GET") in missing
    assert ("/api/_sweep/head/{session_id}", "HEAD") in missing


def test_unknown_param_name_fails_with_fill_hint(app: FastAPI) -> None:
    @app.get("/api/_sweep/other/{sid}")
    async def other(sid: UUID) -> Response:
        return Response(status_code=200)

    table = {("/api/_sweep/other/{sid}", "GET"): Expect(200, 200, 404, 404)}
    with pytest.raises(
        pytest.fail.Exception, match=r"\{sid\} in /api/_sweep/other.*add a fill rule"
    ):
        check_sweep_table(app, table)


@pytest.mark.db
async def test_fill_by_param_name(
    app: FastAPI, db: AsyncSession, make_session: MakeSession, sign_up: SignUp
) -> None:
    session = await make_session(await sign_up(app.state.auth, "alice"))
    made: dict[UUID, dict[str, str]] = {}
    with pytest.raises(pytest.fail.Exception, match="add a fill rule"):
        await _fill(db, "/api/x/{sid}", session, made)
    path = "/api/x/{session_id:uuid}/{step_id}/{node_id}/{id}"
    url = await _fill(db, path, session, made)
    assert url == await _fill(db, path, session, made)  # one step per session, reused
    _, _, _, sid, step_id, node_id, same = url.split("/")
    assert sid == same == str(session.id)
    root = (await repo.load_nodes(db, session.id))[0]
    assert node_id == str(root.id) and root.kind == "root"
    steps = {str(s.id): s for s in await repo.session_steps(db, session.id)}
    assert len(steps) == 2 and steps[step_id].status == "interrupted"
    parent = await repo.get_node(db, steps[step_id].parent_node_id or root.id)
    assert parent is not None and parent.kind == "waypoint"


def test_stale_entry_fails(app: FastAPI) -> None:
    with pytest.raises(AssertionError, match="do not exist"):
        check_sweep_table(
            app, {**SWEEP_TABLE, ("/api/gone/{id}", "GET"): Expect(200, 200, 404, 404)}
        )


@pytest.mark.db
async def test_dummy_entries_are_exercised(
    app: FastAPI, db: AsyncSession, make_session: MakeSession
) -> None:
    _add_dummy_routes(app)
    assert await run_sweep(app, db, make_session, DUMMY_TABLE) == 8 * len(DUMMY_TABLE)


@pytest.mark.db
async def test_wrong_expectation_is_caught(
    app: FastAPI, db: AsyncSession, make_session: MakeSession
) -> None:
    _add_dummy_routes(app)
    lying = {("/api/_sweep/sessions/{session_id}", "GET"): Expect(200, 200, 200, 404)}
    with pytest.raises(AssertionError, match="as stranger: got 404, want 200"):
        await run_sweep(app, db, make_session, lying)
