"""Migration 0002 (v6 sources, T40): up/down/up with a stored v5 waypoint, and the new
constraints, indexes and purge_sessions() as ahoy_app on the run's test database.

The migration tests use a scratch database of their own (`<run db>_v6`), because they move
it between revisions; it is dropped afterwards.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from ahoy.harness.schemas import Waypoint
from ahoy.store import repo
from conftest import BACKEND_DIR, _drop, _recreate, _run_db_name, _test_urls

pytestmark = pytest.mark.db

MakeUser = Callable[[], Awaitable[UUID]]

OLD_WAYPOINT: dict[str, Any] = {
    "title": "t",
    "summary": "s",
    "key_points": ["first", "second"],
    "code_refs": [
        {"path": "a.py", "start_line": 1, "end_line": 2, "note": "n", "valid": True},
        {"path": "b.py", "start_line": 3, "end_line": 4, "note": "m", "valid": False},
    ],
    "next_moves": [{"label": "l", "instruction": "i"}, {"label": "m", "instruction": "j"}],
    "confidence": "high",
}
NEW_WAYPOINT: dict[str, Any] = {
    "title": "t",
    "summary": "s",
    "key_points": [
        {"text": "first", "ref_ids": [], "basis": "inference"},
        {"text": "second", "ref_ids": [], "basis": "inference"},
    ],
    "refs": [
        {
            "kind": "code",
            "path": "a.py",
            "start_line": 1,
            "end_line": 2,
            "note": "n",
            "valid": True,
        },
        {
            "kind": "code",
            "path": "b.py",
            "start_line": 3,
            "end_line": 4,
            "note": "m",
            "valid": False,
        },
    ],
    "next_moves": [
        {"label": "l", "instruction": "i", "target": "tangent"},
        {"label": "m", "instruction": "j", "target": "tangent"},
    ],
    "confidence": "high",
}
EMPTY_OLD = {**OLD_WAYPOINT, "key_points": [], "code_refs": []}
EMPTY_NEW = {**NEW_WAYPOINT, "key_points": [], "refs": []}


# --- migration up / down / up ----------------------------------------------------------


@pytest.fixture(scope="module")
def scratch_db(test_database: URL) -> Iterator[URL]:
    """An empty database of its own (ahoy_owner URL). `test_database` decides skip vs fail."""
    owner, _ = _test_urls()
    base = owner.database or ""
    owner = owner.set(database=f"{_run_db_name(base)}_v6")
    asyncio.run(_recreate(owner, base))
    try:
        yield owner
    finally:
        asyncio.run(_drop(owner))


def _alembic(owner: URL, action: str, revision: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.attributes["configure_logger"] = False
    cfg.set_main_option(
        "sqlalchemy.url", owner.render_as_string(hide_password=False).replace("%", "%%")
    )
    getattr(command, action)(cfg, revision)


def _run(owner: URL, sql: str, **params: Any) -> list[Any]:
    async def go() -> list[Any]:
        engine = create_async_engine(owner, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql), params)
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _waypoints(owner: URL) -> dict[str, Any]:
    rows = _run(owner, "SELECT id::text, waypoint FROM graph_nodes WHERE kind = 'waypoint'")
    return dict(rows)


def _purge_function(owner: URL) -> tuple[str, bool, list[str], bool, bool]:
    (row,) = _run(
        owner,
        "SELECT pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig,"
        " has_function_privilege('ahoy_app', p.oid, 'EXECUTE'),"
        " coalesce(array_to_string(p.proacl, ',') ~ '(^|,)=X', true)"
        " FROM pg_proc AS p WHERE p.proname = 'purge_sessions'",
    )
    return row[0], row[1], row[2], row[3], row[4]


def _purge_is_locked_down(owner: URL) -> None:
    who, definer, config, app_may, public_may = _purge_function(owner)
    assert (who, definer, app_may, public_may) == ("ahoy_purge", True, True, False)
    assert config == ["search_path=pg_catalog, public, pg_temp"]


def test_upgrade_downgrade_upgrade_reshapes_waypoints(scratch_db: URL) -> None:
    owner = scratch_db
    _alembic(owner, "upgrade", "0001_initial")
    ids = {name: str(uuid4()) for name in ("user", "session", "root", "step", "wp", "empty")}
    for sql in (
        "INSERT INTO users (id, github_id, github_login, avatar_url, settings)"
        " VALUES (:user, 1, 'u', '', '{}'::jsonb)",
        "INSERT INTO sessions (id, owner_id, installation_id, repo_id, repo_full_name, ref,"
        " commit_sha, private, status) VALUES (:session, :user, 1, 2, 'o/r', 'main', 'abc',"
        " true, 'ready')",
        "INSERT INTO graph_nodes (id, session_id, kind, model) VALUES (:root, :session,"
        " 'root', 'm')",
        "INSERT INTO steps (id, session_id, steered_by, wedge, instruction, mode, provider,"
        " model, status) VALUES (:step, :session, :user, 'overview', 'go', 'safe', 'mock',"
        " 'm', 'done')",
        "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, mode, waypoint,"
        " model) VALUES (:wp, :session, :step, :root, 'waypoint', 'safe',"
        " CAST(:old AS jsonb), 'm')",
        "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, mode, waypoint,"
        " model) VALUES (:empty, :session, :step, :wp, 'waypoint', 'safe',"
        " CAST(:empty_old AS jsonb), 'm')",
    ):
        params = ids | {"old": json.dumps(OLD_WAYPOINT), "empty_old": json.dumps(EMPTY_OLD)}
        _run(owner, sql, **{k: v for k, v in params.items() if f":{k}" in sql})

    _alembic(owner, "upgrade", "head")
    assert _waypoints(owner) == {ids["wp"]: NEW_WAYPOINT, ids["empty"]: EMPTY_NEW}
    Waypoint.model_validate(NEW_WAYPOINT)  # the reshaped row loads as a v6 waypoint
    kind_sql = "SELECT source_kind, goal, intake_submitted_at FROM sessions WHERE id = :id"
    assert [tuple(r) for r in _run(owner, kind_sql, id=ids["session"])] == [
        ("github_repo", None, None)
    ]
    step_sql = "SELECT answers, frame_claim_ids FROM steps WHERE id = :id"
    assert [tuple(r) for r in _run(owner, step_sql, id=ids["step"])] == [(None, [])]
    _purge_is_locked_down(owner)

    _alembic(owner, "downgrade", "0001_initial")
    assert _waypoints(owner) == {ids["wp"]: OLD_WAYPOINT, ids["empty"]: EMPTY_OLD}
    _purge_is_locked_down(owner)
    tables = {
        r[0] for r in _run(owner, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    assert not tables & {"documents", "claims", "claim_events"}

    _alembic(owner, "upgrade", "head")
    assert _waypoints(owner) == {ids["wp"]: NEW_WAYPOINT, ids["empty"]: EMPTY_NEW}
    _purge_is_locked_down(owner)


# --- constraints and indexes at head, as ahoy_app --------------------------------------


async def refused(db: AsyncSession, sql: str, match: str, **params: Any) -> None:
    with pytest.raises((IntegrityError, DBAPIError), match=match):
        async with db.begin_nested():
            await db.execute(text(sql), params)


async def repo_session(db: AsyncSession, owner: UUID) -> tuple[UUID, UUID]:
    session, root = await repo.create_session(
        db,
        owner_id=owner,
        installation_id=1,
        repo_id=2,
        repo_full_name="o/r",
        ref="main",
        commit_sha="c" * 40,
        private=False,
        model="m",
    )
    return session.id, root.id


async def new_step(
    db: AsyncSession, session_id: UUID, owner: UUID, parent: UUID | None, wedge: str
) -> UUID:
    step = await repo.create_step(
        db,
        session_id=session_id,
        parent_node_id=parent,
        steered_by=owner,
        wedge=wedge,
        instruction="i",
        mode="read_only",
        provider="mock",
        model="m",
    )
    return step.id


async def test_document_session_has_no_repo_fields(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session, _ = await repo.create_session(
        db,
        owner_id=owner,
        source_kind="web_url",
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        model="m",
    )
    assert (session.source_kind, session.repo_id, session.private) == ("web_url", None, True)
    await refused(
        db, "UPDATE sessions SET shared = true WHERE id = :id", "source_fields", id=session.id
    )
    insert = (
        "INSERT INTO sessions (owner_id, source_kind, installation_id, repo_id, repo_full_name,"
        " ref, commit_sha, private, status) VALUES (:o, :k, :i, :r, :n, :ref, :sha, :p, 'ready')"
    )
    repo_fields = {"i": 1, "r": 2, "n": "o/r", "ref": "main", "sha": "abc"}
    none_fields = dict.fromkeys(repo_fields)
    await refused(db, insert, "source_fields", o=owner, k="upload_pdf", p=True, **repo_fields)
    await refused(db, insert, "source_fields", o=owner, k="web_url", p=False, **none_fields)
    await refused(db, insert, "source_fields", o=owner, k="github_repo", p=True, **none_fields)
    await refused(db, insert, "source_kind", o=owner, k="ftp", p=True, **none_fields)


async def test_one_live_intake_and_overview_step(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, root = await repo_session(db, owner)
    intake = await new_step(db, session_id, owner, root, "intake")
    with pytest.raises(repo.StoreError, match="already has a live Intake step"):
        await new_step(db, session_id, owner, root, "intake")
    await new_step(db, session_id, owner, None, "overview")
    with pytest.raises(repo.StoreError, match="already has an Overview step"):
        await new_step(db, session_id, owner, None, "overview")
    # An interrupted Intake frees the slot.
    await repo.mark_interrupted(db, intake)
    await new_step(db, session_id, owner, root, "intake")


async def test_intake_node_checks(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, root = await repo_session(db, owner)
    step = await new_step(db, session_id, owner, root, "intake")
    insert = (
        "INSERT INTO graph_nodes (session_id, step_id, parent_id, kind, intake, waypoint, model)"
        " VALUES (:s, :st, :r, :k, CAST(:i AS jsonb), CAST(:w AS jsonb), 'm')"
    )
    p = {"s": session_id, "st": step, "r": root}
    obj = '{"title": "t"}'
    await refused(db, insert, "intake_iff_intake", **p, k="intake", i=None, w=None)
    await refused(db, insert, "intake_iff_intake", **p, k="waypoint", i=obj, w=obj)
    await refused(db, insert, "waypoint_iff_waypoint", **p, k="intake", i=obj, w=obj)
    await refused(db, insert, "intake_is_object", **p, k="intake", i="[]", w=None)
    await db.execute(text(insert), {**p, "k": "intake", "i": obj, "w": None})


async def test_claim_keys_and_indexes(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, root = await repo_session(db, owner)
    other_id, other_root = await repo_session(db, owner)
    claim = (
        "INSERT INTO claims (id, session_id, origin, origin_node_id, key_point_index, alias_no,"
        " text, kind, load_bearing) VALUES (:id, :s, :origin, :n, :kp, :a, 't', :k, false)"
    )
    kp = {"s": session_id, "n": root, "origin": "key_point", "k": "key_point"}
    first = uuid4()
    await db.execute(text(claim), {**kp, "id": first, "kp": 0, "a": 1})
    await refused(db, claim, "uq_claims_session_id_alias_no", **kp, id=uuid4(), kp=1, a=1)
    await refused(
        db, claim, "uq_claims_origin_node_id_key_point_index", **kp, id=uuid4(), kp=0, a=2
    )
    await refused(db, claim, "key_point_index_iff_key_point", **kp, id=uuid4(), kp=None, a=2)
    # The origin node must be in the claim's session.
    await refused(
        db, claim, "fk_claims_session_id_origin_node_id", **kp | {"n": other_root},
        id=uuid4(), kp=1, a=2,
    )  # fmt: skip
    # Same alias number in another session is fine.
    await db.execute(
        text(claim), {**kp, "s": other_id, "n": other_root, "id": uuid4(), "kp": 0, "a": 1}
    )

    event = (
        "INSERT INTO claim_events (session_id, claim_id, node_id, kind, method, actor)"
        " VALUES (:s, :c, :n, 'declared_known', 'intake', 'captain')"
    )
    await db.execute(text(event), {"s": session_id, "c": first, "n": root})
    await refused(
        db, event, "fk_claim_events_session_id_node_id", s=session_id, c=first, n=other_root
    )
    await refused(
        db, event, "fk_claim_events_session_id_claim_id", s=other_id, c=first, n=other_root
    )


async def test_v6_cross_field_checks(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, root = await repo_session(db, owner)
    step = await new_step(db, session_id, owner, root, "quiz_answer")

    document = (
        "INSERT INTO documents (session_id, owner_id, kind, source_url, final_url, file_name,"
        " content_type, sha256, byte_size, title, extractor, char_count)"
        " VALUES (:s, :o, :k, :src, :fin, :fn, 'text/html', 'ab', 1, 't', 'x', 1)"
    )
    d = {"s": session_id, "o": owner}
    web = {"k": "web_url", "src": "https://e.x/a", "fin": "https://e.x/b", "fn": None}
    upload = {"k": "upload_pdf", "src": None, "fin": None, "fn": "a.pdf"}
    for bad in (
        web | {"fin": None},
        web | {"fn": "a.pdf"},
        upload | {"fn": None},
        upload | {"src": "https://e.x/a"},
        web | {"k": "upload_pdf"},
    ):
        await refused(db, document, "ck_documents_kind_fields", **d, **bad)
    await db.execute(text(document), d | upload)

    claim = (
        "INSERT INTO claims (id, session_id, origin, origin_node_id, key_point_index, alias_no,"
        " text, kind, load_bearing) VALUES (:id, :s, :origin, :n, :kp, :a, 't', :k, false)"
    )
    c = {"s": session_id, "n": root, "a": 1}
    for origin, kind, kp in (
        ("intake_candidate", "captain", None),
        ("intake_candidate", "key_point", None),
        ("captain_added", "core", None),
        ("key_point", "prerequisite", 0),
    ):
        await refused(
            db, claim, "ck_claims_origin_kind", **c, id=uuid4(), origin=origin, k=kind, kp=kp
        )
    claim_id = uuid4()
    await db.execute(
        text(claim), c | {"id": claim_id, "origin": "intake_candidate", "k": "core", "kp": None}
    )

    event = (
        "INSERT INTO claim_events (session_id, claim_id, node_id, step_id, kind, method, actor)"
        " VALUES (:s, :c, :n, :st, :k, :m, :a)"
    )
    e = {"s": session_id, "c": claim_id, "n": root}
    declared = {"st": None, "k": "declared_unsure", "m": "intake", "a": "captain"}
    checked = {"st": step, "k": "check_failed", "m": "quiz_answer", "a": "model_grader"}
    for bad in (
        declared | {"st": step},  # an intake declaration inside a step
        declared | {"a": "model_grader"},
        declared | {"k": "check_passed"},
        checked | {"st": None},  # a check outside any step
        checked | {"a": "captain"},
        checked | {"k": "declared_known"},
    ):
        await refused(db, event, "ck_claim_events_intake_declaration", **e, **bad)
    await db.execute(text(event), e | declared)
    await db.execute(text(event), e | checked)
