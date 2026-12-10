"""Add append-only step dismissals for canvas failure notices.

Revision ID: 0003_step_dismissals
Revises: 0002_v6_sources
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_step_dismissals"
down_revision: str | None = "0002_v6_sources"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_TZ = sa.DateTime(timezone=True)

# Keep this function in step with 0002. CREATE OR REPLACE preserves its owner and grants.
_PURGE_HEAD = r"""
CREATE OR REPLACE FUNCTION purge_sessions(owner_id uuid, session_ids uuid[])
RETURNS integer
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    purged integer;
BEGIN
    -- Wait for in-flight node and step inserts (they hold FOR KEY SHARE on the session row
    -- through their foreign keys). The DELETE below then takes a fresh snapshot that sees
    -- their rows, instead of failing on the foreign key at the end of the statement.
    PERFORM 1
    FROM public.sessions AS s
    WHERE s.owner_id = purge_sessions.owner_id
      AND s.id = ANY (purge_sessions.session_ids)
    FOR UPDATE;

    WITH targets AS (
        SELECT s.id
        FROM public.sessions AS s
        WHERE s.owner_id = purge_sessions.owner_id
          AND s.id = ANY (purge_sessions.session_ids)
    ),
"""
_PURGE_V6 = r"""    deleted_claim_events AS (
        DELETE FROM public.claim_events AS ce
        USING targets AS t
        WHERE ce.session_id = t.id
    ),
    deleted_claims AS (
        DELETE FROM public.claims AS c
        USING targets AS t
        WHERE c.session_id = t.id
    ),
    deleted_documents AS (
        DELETE FROM public.documents AS d
        USING targets AS t
        WHERE d.session_id = t.id
    ),
"""
_PURGE_DISMISSALS = r"""    deleted_step_dismissals AS (
        DELETE FROM public.step_dismissals AS sd
        USING targets AS t
        WHERE sd.session_id = t.id
    ),
"""
_PURGE_TAIL = r"""    deleted_nodes AS (
        DELETE FROM public.graph_nodes AS n
        USING targets AS t
        WHERE n.session_id = t.id
    ),
    deleted_steps AS (
        DELETE FROM public.steps AS st
        USING targets AS t
        WHERE st.session_id = t.id
    ),
    deleted_sessions AS (
        DELETE FROM public.sessions AS s
        USING targets AS t
        WHERE s.id = t.id
        RETURNING s.id
    )
    SELECT count(*) INTO purged FROM deleted_sessions;
    RETURN purged;
END;
$$
"""
PURGE_SESSIONS_V6 = _PURGE_HEAD + _PURGE_V6 + _PURGE_TAIL
PURGE_SESSIONS_V7 = _PURGE_HEAD + _PURGE_V6 + _PURGE_DISMISSALS + _PURGE_TAIL


def upgrade() -> None:
    op.create_table(
        "step_dismissals",
        sa.Column("session_id", _UUID, nullable=False),
        sa.Column("step_id", _UUID, nullable=False),
        sa.Column("dismissed_by", _UUID, nullable=False),
        sa.Column("created_at", _TZ, nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.PrimaryKeyConstraint("step_id", name="pk_step_dismissals"),
        sa.ForeignKeyConstraint(
            ["session_id", "step_id"],
            ["steps.session_id", "steps.id"],
            name="fk_step_dismissals_session_id_step_id_steps",
        ),
        sa.ForeignKeyConstraint(
            ["dismissed_by"], ["users.id"], name="fk_step_dismissals_dismissed_by_users"
        ),
    )
    op.create_index("ix_step_dismissals_session_id", "step_dismissals", ["session_id"])
    op.execute("GRANT SELECT, INSERT ON step_dismissals TO ahoy_app")
    op.execute("GRANT SELECT, DELETE ON step_dismissals TO ahoy_purge")
    op.execute(PURGE_SESSIONS_V7)


def downgrade() -> None:
    op.execute(PURGE_SESSIONS_V6)
    op.drop_index("ix_step_dismissals_session_id", table_name="step_dismissals")
    op.drop_table("step_dismissals")
