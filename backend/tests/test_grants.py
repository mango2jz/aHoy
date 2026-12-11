"""Role grants from the 0001 and 0002 migrations, checked as ahoy_app against the test database."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ahoy.store import repo

pytestmark = pytest.mark.db

MakeUser = Callable[[], Awaitable[UUID]]


async def scalar(db: AsyncSession, sql: str, **params: Any) -> Any:
    return (await db.execute(text(sql), params)).scalar_one()


async def denied(db: AsyncSession, sql: str, **params: Any) -> None:
    """`sql` fails with permission denied; the savepoint keeps the test transaction usable."""
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db.begin_nested():
            await db.execute(text(sql), params)


async def refused(db: AsyncSession, sql: str, **params: Any) -> None:
    """`sql` fails a constraint or trigger; the savepoint keeps the test usable."""
    with pytest.raises(DBAPIError):
        async with db.begin_nested():
            await db.execute(text(sql), params)


async def identity_update_refused(db: AsyncSession, sql: str, identity: str, **params: Any) -> None:
    with pytest.raises(DBAPIError, match=f"{identity} is set once"):
        async with db.begin_nested():
            await db.execute(text(sql), params)


async def graph(db: AsyncSession, owner: UUID) -> tuple[UUID, UUID, UUID]:
    """A session with a root, one closed step and its waypoint. Returns (session, step, node)."""
    session, root = await repo.create_session(
        db,
        owner_id=owner,
        installation_id=1,
        repo_id=2,
        repo_full_name="o/r",
        ref="main",
        commit_sha="b" * 40,
        private=True,
        model="m",
    )
    root_id, node_id = root.id, uuid4()
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=root_id,
        steered_by=owner,
        wedge="w",
        instruction="i",
        mode="safe",
        provider="mock",
        model="m",
    )
    await db.execute(
        text(
            "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, error, model)"
            " VALUES (:id, :sid, :step, :root, 'error', 'boom', 'm')"
        ),
        {"id": node_id, "sid": session.id, "step": step.id, "root": root_id},
    )
    return session.id, step.id, node_id


async def counts(db: AsyncSession, session_id: UUID) -> tuple[int, int, int]:
    p = {"sid": session_id}
    return (
        await scalar(db, "SELECT count(*) FROM sessions WHERE id = :sid", **p),
        await scalar(db, "SELECT count(*) FROM steps WHERE session_id = :sid", **p),
        await scalar(db, "SELECT count(*) FROM graph_nodes WHERE session_id = :sid", **p),
    )


async def test_connected_as_ahoy_app(db: AsyncSession) -> None:
    assert await scalar(db, "SELECT current_user") == "ahoy_app"


async def test_graph_nodes_are_append_only(db: AsyncSession, make_user: MakeUser) -> None:
    _, _, node_id = await graph(db, await make_user())
    await denied(db, "UPDATE graph_nodes SET model = 'x' WHERE id = :id", id=node_id)
    await denied(db, "DELETE FROM graph_nodes WHERE id = :id", id=node_id)
    await denied(db, "TRUNCATE graph_nodes")
    assert await scalar(db, "SELECT model FROM graph_nodes WHERE id = :id", id=node_id) == "m"


async def test_steps_and_sessions_cannot_be_deleted(db: AsyncSession, make_user: MakeUser) -> None:
    session_id, step_id, _ = await graph(db, await make_user())
    await denied(db, "DELETE FROM steps WHERE id = :id", id=step_id)
    await denied(db, "DELETE FROM sessions WHERE id = :id", id=session_id)
    await denied(db, "TRUNCATE steps, sessions CASCADE")
    assert await counts(db, session_id) == (1, 1, 2)


async def test_keys_and_owners_cannot_be_updated(db: AsyncSession, make_user: MakeUser) -> None:
    other = await make_user()
    session_id, step_id, _ = await graph(db, await make_user())
    await denied(db, "UPDATE steps SET session_id = session_id WHERE id = :id", id=step_id)
    await denied(db, "UPDATE sessions SET owner_id = :o WHERE id = :id", o=other, id=session_id)
    await denied(db, "UPDATE sessions SET repo_id = 3 WHERE id = :id", id=session_id)
    await denied(db, "UPDATE sessions SET commit_sha = 'c' WHERE id = :id", id=session_id)
    await identity_update_refused(
        db, "UPDATE users SET github_id = 5 WHERE id = :id", "github_id", id=other
    )


async def test_allowed_column_updates(db: AsyncSession, make_user: MakeUser) -> None:
    user = await make_user()
    session_id, step_id, _ = await graph(db, user)
    await db.execute(
        text("UPDATE steps SET status = 'running', started_at = now() WHERE id = :id"),
        {"id": step_id},
    )
    await db.execute(
        text("UPDATE steps SET status = 'done', closed_at = now() WHERE id = :id"),
        {"id": step_id},
    )
    await db.execute(
        text(
            "UPDATE sessions SET status = 'failed', status_reason = 'r', shared = true"
            " WHERE id = :id"
        ),
        {"id": session_id},
    )
    await db.execute(
        text(
            "UPDATE users SET github_login = 'n', avatar_url = 'a', settings = '{}'::jsonb,"
            " private_repo_notice_ack_at = now(), google_sub = 'google-n',"
            " google_email = 'n@example.test' WHERE id = :id"
        ),
        {"id": user},
    )
    assert await scalar(db, "SELECT status FROM steps WHERE id = :id", id=step_id) == "done"
    assert await scalar(db, "SELECT shared FROM sessions WHERE id = :id", id=session_id) is True


async def test_identity_keys_are_set_once(db: AsyncSession, make_user: MakeUser) -> None:
    github_user = await make_user()
    await db.execute(
        text("UPDATE users SET google_sub = 'google-linked' WHERE id = :id"),
        {"id": github_user},
    )
    await identity_update_refused(
        db, "UPDATE users SET github_id = 9 WHERE id = :id", "github_id", id=github_user
    )
    await identity_update_refused(
        db,
        "UPDATE users SET google_sub = 'google-replaced' WHERE id = :id",
        "google_sub",
        id=github_user,
    )

    google_user = uuid4()
    await db.execute(
        text(
            "INSERT INTO users (id, github_id, github_login, avatar_url, google_sub, settings)"
            " VALUES (:id, NULL, NULL, NULL, 'google-only', '{}'::jsonb)"
        ),
        {"id": google_user},
    )
    await db.execute(
        text(
            "UPDATE users SET github_id = 2, github_login = 'linked', avatar_url = ''"
            " WHERE id = :id"
        ),
        {"id": google_user},
    )
    assert await scalar(db, "SELECT github_id FROM users WHERE id = :id", id=google_user) == 2

    await refused(
        db,
        "INSERT INTO users (github_id, github_login, avatar_url, settings)"
        " VALUES (NULL, NULL, NULL, '{}'::jsonb)",
    )
    with pytest.raises(DBAPIError, match="uq_users_google_sub"):
        async with db.begin_nested():
            await db.execute(
                text(
                    "INSERT INTO users (github_id, github_login, avatar_url, google_sub, settings)"
                    " VALUES (NULL, NULL, NULL, 'google-linked', '{}'::jsonb)"
                )
            )


async def test_purge_removes_whole_sessions(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    first, _, _ = await graph(db, owner)
    second, _, _ = await graph(db, owner)
    kept, _, _ = await graph(db, owner)

    assert await repo.purge(db, owner, [first, second]) == 2
    assert await counts(db, first) == (0, 0, 0)
    assert await counts(db, second) == (0, 0, 0)
    assert await counts(db, kept) == (1, 1, 2)


async def test_purge_refuses_another_owners_sessions(db: AsyncSession, make_user: MakeUser) -> None:
    owner, intruder = await make_user(), await make_user()
    session_id, _, _ = await graph(db, owner)
    assert await repo.purge(db, intruder, [session_id]) == 0
    assert await counts(db, session_id) == (1, 1, 2)


async def test_deleting_a_user_needs_purge_first(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, _, _ = await graph(db, owner)

    with pytest.raises(IntegrityError, match="fk_sessions_owner_id_users"):
        async with db.begin_nested():
            await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner})
    assert await counts(db, session_id) == (1, 1, 2)

    assert await repo.purge(db, owner, [session_id]) == 1
    await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner})
    assert await scalar(db, "SELECT count(*) FROM users WHERE id = :id", id=owner) == 0


# --- v6: documents, claims, claim events (0002) -------------------------------------------


async def v6_graph(db: AsyncSession, owner: UUID) -> tuple[UUID, UUID, UUID, UUID]:
    """A document session with its document, an intake node, a claim and a claim event.
    Returns (session, document, claim, claim event)."""
    session, root = await repo.create_session(
        db,
        owner_id=owner,
        source_kind="upload_pdf",
        installation_id=None,
        repo_id=None,
        repo_full_name=None,
        ref=None,
        commit_sha=None,
        private=True,
        model="m",
    )
    step = await repo.create_step(
        db,
        session_id=session.id,
        parent_node_id=root.id,
        steered_by=owner,
        wedge="intake",
        instruction="i",
        mode="read_only",
        provider="mock",
        model="m",
    )
    p = {"sid": session.id, "owner": owner, "step": step.id, "root": root.id}
    p |= {"doc": uuid4(), "node": uuid4(), "claim": uuid4(), "event": uuid4()}
    for sql in (
        "INSERT INTO documents (id, session_id, owner_id, kind, file_name, content_type, sha256,"
        " byte_size, page_count, title, extractor, char_count)"
        " VALUES (:doc, :sid, :owner, 'upload_pdf', 'a.pdf', 'application/pdf', 'ab', 1, 1,"
        " 't', 'x', 1)",
        "INSERT INTO graph_nodes (id, session_id, step_id, parent_id, kind, intake, model)"
        " VALUES (:node, :sid, :step, :root, 'intake', '{\"claims\": []}'::jsonb, 'm')",
        "INSERT INTO claims (id, session_id, origin, origin_node_id, alias_no, text, kind,"
        " load_bearing) VALUES (:claim, :sid, 'intake_candidate', :node, 1, 'c', 'core', true)",
        "INSERT INTO claim_events (id, session_id, claim_id, node_id, kind, method, actor)"
        " VALUES (:event, :sid, :claim, :node, 'declared_known', 'intake', 'captain')",
    ):
        await db.execute(text(sql), {k: v for k, v in p.items() if f":{k}" in sql})
    return session.id, p["doc"], p["claim"], p["event"]


async def v6_counts(db: AsyncSession, session_id: UUID) -> tuple[int, int, int]:
    return (
        await scalar(db, "SELECT count(*) FROM documents WHERE session_id = :s", s=session_id),
        await scalar(db, "SELECT count(*) FROM claims WHERE session_id = :s", s=session_id),
        await scalar(db, "SELECT count(*) FROM claim_events WHERE session_id = :s", s=session_id),
    )


async def test_v6_tables_are_append_only(db: AsyncSession, make_user: MakeUser) -> None:
    session_id, doc, claim, event = await v6_graph(db, await make_user())
    for table, row in (("documents", doc), ("claims", claim), ("claim_events", event)):
        await denied(db, f"UPDATE {table} SET id = id WHERE id = :id", id=row)  # noqa: S608
        await denied(db, f"DELETE FROM {table} WHERE id = :id", id=row)  # noqa: S608
        await denied(db, f"TRUNCATE {table}")
    await denied(db, "UPDATE claims SET text = 'x' WHERE id = :id", id=claim)
    await denied(db, "UPDATE claim_events SET kind = 'check_passed' WHERE id = :id", id=event)
    await denied(db, "UPDATE documents SET sha256 = 'cd' WHERE id = :id", id=doc)
    assert await v6_counts(db, session_id) == (1, 1, 1)


async def test_step_dismissals_are_append_only(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    session_id, step_id, _ = await graph(db, owner)
    await db.execute(
        text(
            "INSERT INTO step_dismissals (session_id, step_id, dismissed_by)"
            " VALUES (:session_id, :step_id, :dismissed_by)"
        ),
        {"session_id": session_id, "step_id": step_id, "dismissed_by": owner},
    )

    assert (
        await scalar(
            db,
            "SELECT dismissed_by FROM step_dismissals WHERE step_id = :step_id",
            step_id=step_id,
        )
        == owner
    )
    await denied(
        db,
        "UPDATE step_dismissals SET dismissed_by = :owner WHERE step_id = :step_id",
        owner=owner,
        step_id=step_id,
    )
    await denied(db, "DELETE FROM step_dismissals WHERE step_id = :step_id", step_id=step_id)
    await denied(db, "TRUNCATE step_dismissals")


async def test_purge_removes_only_target_session_dismissals(
    db: AsyncSession, make_user: MakeUser
) -> None:
    owner = await make_user()
    doomed, doomed_step, _ = await graph(db, owner)
    kept, kept_step, _ = await graph(db, owner)
    for session_id, step_id in ((doomed, doomed_step), (kept, kept_step)):
        await db.execute(
            text(
                "INSERT INTO step_dismissals (session_id, step_id, dismissed_by)"
                " VALUES (:session_id, :step_id, :owner)"
            ),
            {"session_id": session_id, "step_id": step_id, "owner": owner},
        )

    assert await repo.purge(db, owner, [doomed]) == 1
    assert (
        await scalar(db, "SELECT count(*) FROM step_dismissals WHERE session_id = :id", id=doomed)
        == 0
    )
    assert (
        await scalar(db, "SELECT count(*) FROM step_dismissals WHERE session_id = :id", id=kept)
        == 1
    )


async def test_v6_pinned_columns_cannot_be_updated(db: AsyncSession, make_user: MakeUser) -> None:
    session_id, step_id, _ = await graph(db, await make_user())
    await denied(db, "UPDATE sessions SET source_kind = 'web_url' WHERE id = :id", id=session_id)
    await denied(db, "UPDATE steps SET answers = '[]'::jsonb WHERE id = :id", id=step_id)


async def test_v6_allowed_column_updates(db: AsyncSession, make_user: MakeUser) -> None:
    user = await make_user()
    session_id, step_id, _ = await graph(db, user)
    await db.execute(
        text("UPDATE sessions SET goal = 'g', intake_submitted_at = now() WHERE id = :id"),
        {"id": session_id},
    )
    await db.execute(
        text("UPDATE steps SET frame_claim_ids = ARRAY[gen_random_uuid()] WHERE id = :id"),
        {"id": step_id},
    )
    await db.execute(
        text("UPDATE users SET document_notice_ack_at = now() WHERE id = :id"), {"id": user}
    )
    assert await scalar(db, "SELECT goal FROM sessions WHERE id = :id", id=session_id) == "g"
    sql = "SELECT cardinality(frame_claim_ids) FROM steps WHERE id = :id"
    assert await scalar(db, sql, id=step_id) == 1


async def test_purge_removes_v6_rows(db: AsyncSession, make_user: MakeUser) -> None:
    owner = await make_user()
    doomed, _, _, _ = await v6_graph(db, owner)
    kept, _, _, _ = await v6_graph(db, owner)
    assert await repo.purge(db, await make_user(), [doomed]) == 0  # another owner
    assert await v6_counts(db, doomed) == (1, 1, 1)

    assert await repo.purge(db, owner, [doomed]) == 1
    assert await v6_counts(db, doomed) == (0, 0, 0)
    assert await counts(db, doomed) == (0, 0, 0)
    assert await v6_counts(db, kept) == (1, 1, 1)
