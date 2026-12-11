"""Migration 0004 downgrade refusal and round trip on a disposable database."""

import asyncio
from collections.abc import Iterator
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from conftest import BACKEND_DIR, _drop, _recreate, _run_db_name, _test_urls

pytestmark = pytest.mark.db


@pytest.fixture
def scratch_db(test_database: URL) -> Iterator[URL]:
    owner, _ = _test_urls()
    base = owner.database or ""
    owner = owner.set(database=f"{_run_db_name(base)}_google")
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


def _run(owner: URL, sql: str, **params: object) -> list[tuple[object, ...]]:
    async def go() -> list[tuple[object, ...]]:
        engine = create_async_engine(owner, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql), params)
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_google_identity_downgrade_refuses_and_round_trips(scratch_db: URL) -> None:
    _alembic(scratch_db, "upgrade", "0003_step_dismissals")
    users = {name: str(uuid4()) for name in ("github", "linked", "google")}
    insert_user = (
        "INSERT INTO users (id, github_id, github_login, avatar_url, settings)"
        " VALUES (:id, :github_id, :login, '', '{}'::jsonb)"
    )
    for key, github_id in (("github", 1), ("linked", 2)):
        _run(
            scratch_db,
            insert_user,
            id=users[key],
            github_id=github_id,
            login=key,
        )

    _alembic(scratch_db, "upgrade", "head")
    _run(
        scratch_db,
        "UPDATE users SET google_sub = 'linked-sub', google_email = 'linked@example.test',"
        " avatar_url = NULL"
        " WHERE id = :id",
        id=users["linked"],
    )
    _run(
        scratch_db,
        "INSERT INTO users (id, github_id, github_login, avatar_url, google_sub, google_email,"
        " settings) VALUES (:id, NULL, NULL, NULL, 'google-sub', 'google@example.test',"
        " '{}'::jsonb)",
        id=users["google"],
    )

    with pytest.raises(DBAPIError, match="users lack github_id"):
        _alembic(scratch_db, "downgrade", "0003_step_dismissals")
    assert _run(scratch_db, "SELECT version_num FROM alembic_version") == [
        ("0004_google_identity",)
    ]
    assert _run(
        scratch_db,
        "SELECT github_id, github_login, avatar_url, google_sub, google_email FROM users"
        " ORDER BY github_id NULLS FIRST",
    ) == [
        (None, None, None, "google-sub", "google@example.test"),
        (1, "github", "", None, None),
        (2, "linked", None, "linked-sub", "linked@example.test"),
    ]

    _run(scratch_db, "DELETE FROM users WHERE id = :id", id=users["google"])
    _alembic(scratch_db, "downgrade", "0003_step_dismissals")
    assert _run(scratch_db, "SELECT version_num FROM alembic_version") == [
        ("0003_step_dismissals",)
    ]
    assert _run(
        scratch_db,
        "SELECT column_name, is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'users'"
        " AND column_name IN ('github_id', 'github_login', 'avatar_url') ORDER BY column_name",
    ) == [("avatar_url", "NO"), ("github_id", "NO"), ("github_login", "NO")]
    assert _run(
        scratch_db,
        "SELECT github_login, avatar_url FROM users WHERE id = :id",
        id=users["linked"],
    ) == [("linked", "")]
    assert _run(
        scratch_db,
        "SELECT has_column_privilege('ahoy_app', 'users', 'github_id', 'UPDATE'),"
        " has_column_privilege('ahoy_app', 'users', 'github_login', 'UPDATE'),"
        " has_column_privilege('ahoy_app', 'users', 'settings', 'UPDATE'),"
        " (SELECT count(*) FROM information_schema.column_privileges"
        " WHERE table_name = 'users' AND column_name = 'google_sub' AND grantee = 'ahoy_app')",
    ) == [(False, True, True, 0)]

    _alembic(scratch_db, "upgrade", "head")
    assert _run(scratch_db, "SELECT version_num FROM alembic_version") == [
        ("0004_google_identity",)
    ]
