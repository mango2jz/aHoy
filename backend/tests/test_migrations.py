"""The 0003 step-dismissal migration round trip on a disposable database."""

import asyncio
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from conftest import BACKEND_DIR, _drop, _recreate, _run_db_name, _test_urls

pytestmark = pytest.mark.db


@pytest.fixture
def scratch_db(test_database: URL) -> Iterator[URL]:
    owner, _ = _test_urls()
    base = owner.database or ""
    owner = owner.set(database=f"{_run_db_name(base)}_migrations")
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


def _run(owner: URL, sql: str) -> list[tuple[object, ...]]:
    async def go() -> list[tuple[object, ...]]:
        engine = create_async_engine(owner, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql))
                return list(result.all())
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _has_dismissals_table(owner: URL) -> bool:
    return bool(
        _run(
            owner,
            "SELECT 1 FROM pg_tables WHERE schemaname = 'public' AND tablename = 'step_dismissals'",
        )
    )


def _purge_definition(owner: URL) -> str:
    return str(
        _run(
            owner,
            "SELECT pg_get_functiondef('public.purge_sessions(uuid, uuid[])'::regprocedure)",
        )[0][0]
    )


def test_step_dismissals_migration_round_trip(scratch_db: URL) -> None:
    _alembic(scratch_db, "upgrade", "0002_v6_sources")
    assert not _has_dismissals_table(scratch_db)
    purge_v6 = _purge_definition(scratch_db)

    _alembic(scratch_db, "upgrade", "0003_step_dismissals")
    assert _has_dismissals_table(scratch_db)

    _alembic(scratch_db, "downgrade", "0002_v6_sources")
    assert not _has_dismissals_table(scratch_db)
    assert _purge_definition(scratch_db) == purge_v6

    _alembic(scratch_db, "upgrade", "0003_step_dismissals")
    assert _has_dismissals_table(scratch_db)
