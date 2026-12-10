"""v6: document sources, intake and claims (T40).

- sessions: `source_kind`; the repo fields become nullable, required iff `github_repo`
  (ck_sessions_source_fields, which also keeps document sessions private and unshared);
  `goal` and `intake_submitted_at` (set once by POST /intake).
- steps: `answers` (quiz_answer steps) and `frame_claim_ids` (set when the step starts).
  `uq_steps_one_overview` (one parentless step per session) is replaced by two partial unique
  indexes, `uq_steps_one_live_intake` and `uq_steps_one_live_overview`: at most one live
  (queued, running or done) Intake and one live Overview step per session.
- graph_nodes: the `intake` kind and its `intake` payload (CHECKs as for the other kinds).
- users: `document_notice_ack_at`.
- documents, claims, claim_events: append-only (SELECT, INSERT for ahoy_app), removed only
  by purge_sessions(), which now deletes them in the same statement as the graph rows.
  Composite keys keep a claim's origin node, and an event's claim, node and step, inside
  the event's session. No ON DELETE actions (see 0001).
- Stored waypoints change shape in place (no production data): `code_refs` -> `refs` with
  `kind: "code"`, `key_points` strings -> `{text, ref_ids: [], basis: "inference"}`, and
  each next move gains `target: "tangent"` (the v6.1 `NextMove.target`).
  Downgrade reverses it (doc refs are dropped; there are none before v6 sources).

Downgrade fails while any document session or intake node exists (the 0001 NOT NULL and
CHECK constraints refuse them); purge those sessions first.

Revision ID: 0002_v6_sources
Revises: 0001_initial
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_v6_sources"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_TZ = sa.DateTime(timezone=True)
_JSONB = postgresql.JSONB(none_as_null=True)
_NOW = sa.text("now()")
_GEN_UUID = sa.text("gen_random_uuid()")

_REPO_COLUMNS = ("installation_id", "repo_id", "repo_full_name", "ref", "commit_sha")
_SOURCE_FIELDS = (
    "(source_kind = 'github_repo' AND "
    + " AND ".join(f"{c} IS NOT NULL" for c in _REPO_COLUMNS)
    + ") OR (source_kind <> 'github_repo' AND "
    + " AND ".join(f"{c} IS NULL" for c in _REPO_COLUMNS)
    + " AND private AND NOT shared)"
)
_LIVE = "status IN ('queued', 'running', 'done')"

# Cross-field CHECKs (copied from store/models.py: a migration must not change later).
DOCUMENT_KIND_FIELDS_CHECK = (
    "(kind = 'web_url' AND source_url IS NOT NULL AND final_url IS NOT NULL"
    " AND file_name IS NULL)"
    " OR (kind = 'upload_pdf' AND file_name IS NOT NULL AND source_url IS NULL"
    " AND final_url IS NULL)"
)
CLAIM_ORIGIN_KIND_CHECK = (
    "(origin = 'intake_candidate' AND kind IN ('prerequisite', 'core'))"
    " OR (origin = 'captain_added' AND kind = 'captain')"
    " OR (origin = 'key_point' AND kind = 'key_point')"
)
CLAIM_EVENT_INTAKE_CHECK = (
    r"(kind LIKE 'declared\_%') = (method = 'intake')"
    " AND (method = 'intake') = (actor = 'captain')"
    " AND (method = 'intake') = (step_id IS NULL)"
)

# Column-level UPDATE added for ahoy_app (SPEC -> Data model -> Database roles).
APP_UPDATE_COLUMNS: dict[str, tuple[str, ...]] = {
    "sessions": ("goal", "intake_submitted_at"),  # set once by POST /intake
    "steps": ("frame_claim_ids",),  # set with status = 'running'
    "users": ("document_notice_ack_at",),
}
_NEW_TABLES = "documents, claims, claim_events"

GRANTS = (
    f"GRANT SELECT, INSERT ON {_NEW_TABLES} TO ahoy_app",
    *(
        f"GRANT UPDATE ({', '.join(cols)}) ON {table} TO ahoy_app"
        for table, cols in APP_UPDATE_COLUMNS.items()
    ),
    f"GRANT SELECT, DELETE ON {_NEW_TABLES} TO ahoy_purge",
)
REVOKES = tuple(
    f"REVOKE UPDATE ({', '.join(cols)}) ON {table} FROM ahoy_app"
    for table, cols in APP_UPDATE_COLUMNS.items()
)

# Same function as 0001 (owner, SECURITY DEFINER, search_path and grants are kept by
# CREATE OR REPLACE), plus the v6 tables. One statement, so every foreign key between the
# purged rows is checked only once all of them are gone.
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
PURGE_SESSIONS_V1 = _PURGE_HEAD + _PURGE_TAIL

# Stored waypoints: v5 -> v6 shape. Element order is kept (WITH ORDINALITY).
RESHAPE_UP = r"""
UPDATE graph_nodes
SET waypoint = (waypoint - 'code_refs' - 'key_points') || jsonb_build_object(
    'refs', COALESCE((
        SELECT jsonb_agg(jsonb_build_object('kind', 'code') || r ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'code_refs') WITH ORDINALITY AS e (r, ord)
    ), '[]'::jsonb),
    'key_points', COALESCE((
        SELECT jsonb_agg(
            CASE WHEN jsonb_typeof(k) = 'string'
                THEN jsonb_build_object(
                    'text', k #>> '{}', 'ref_ids', '[]'::jsonb, 'basis', 'inference')
                ELSE k
            END
            ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'key_points') WITH ORDINALITY AS e (k, ord)
    ), '[]'::jsonb),
    'next_moves', COALESCE((
        SELECT jsonb_agg(jsonb_build_object('target', 'tangent') || m ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'next_moves') WITH ORDINALITY AS e (m, ord)
    ), '[]'::jsonb)
)
WHERE waypoint IS NOT NULL AND waypoint ? 'code_refs'
"""

RESHAPE_DOWN = r"""
UPDATE graph_nodes
SET waypoint = (waypoint - 'refs' - 'key_points') || jsonb_build_object(
    'code_refs', COALESCE((
        SELECT jsonb_agg(r - 'kind' ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'refs') WITH ORDINALITY AS e (r, ord)
        WHERE r ->> 'kind' = 'code'
    ), '[]'::jsonb),
    'key_points', COALESCE((
        SELECT jsonb_agg(
            CASE WHEN jsonb_typeof(k) = 'object' THEN k -> 'text' ELSE k END ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'key_points') WITH ORDINALITY AS e (k, ord)
    ), '[]'::jsonb),
    'next_moves', COALESCE((
        SELECT jsonb_agg(m - 'target' ORDER BY ord)
        FROM jsonb_array_elements(waypoint -> 'next_moves') WITH ORDINALITY AS e (m, ord)
    ), '[]'::jsonb)
)
WHERE waypoint IS NOT NULL AND waypoint ? 'refs'
"""


def upgrade() -> None:
    # --- users ---------------------------------------------------------------------
    op.add_column("users", sa.Column("document_notice_ack_at", _TZ, nullable=True))

    # --- sessions ------------------------------------------------------------------
    # Every existing session is a repo session; the default only backfills them.
    op.add_column(
        "sessions",
        sa.Column(
            "source_kind", sa.Text(), nullable=False, server_default=sa.text("'github_repo'")
        ),
    )
    op.alter_column("sessions", "source_kind", server_default=None)
    for name in _REPO_COLUMNS:
        op.alter_column("sessions", name, nullable=True)
    op.add_column("sessions", sa.Column("goal", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("intake_submitted_at", _TZ, nullable=True))
    op.create_check_constraint(
        op.f("ck_sessions_source_kind"),
        "sessions",
        "source_kind IN ('github_repo', 'web_url', 'upload_pdf')",
    )
    op.create_check_constraint(op.f("ck_sessions_source_fields"), "sessions", _SOURCE_FIELDS)

    # --- steps ---------------------------------------------------------------------
    op.add_column("steps", sa.Column("answers", _JSONB, nullable=True))
    op.add_column(
        "steps",
        sa.Column(
            "frame_claim_ids",
            postgresql.ARRAY(_UUID),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
    )
    op.create_check_constraint(
        op.f("ck_steps_answers_is_array"),
        "steps",
        "answers IS NULL OR jsonb_typeof(answers) = 'array'",
    )
    op.drop_index("uq_steps_one_overview", table_name="steps")
    op.create_index(
        "uq_steps_one_live_intake",
        "steps",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text(f"wedge = 'intake' AND {_LIVE}"),
    )
    op.create_index(
        "uq_steps_one_live_overview",
        "steps",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text(f"wedge = 'overview' AND {_LIVE}"),
    )

    # --- graph_nodes ---------------------------------------------------------------
    op.add_column("graph_nodes", sa.Column("intake", _JSONB, nullable=True))
    op.drop_constraint(op.f("ck_graph_nodes_kind"), "graph_nodes", type_="check")
    op.create_check_constraint(
        op.f("ck_graph_nodes_kind"),
        "graph_nodes",
        "kind IN ('root', 'tool', 'blocked', 'intake', 'waypoint', 'error')",
    )
    op.create_check_constraint(
        op.f("ck_graph_nodes_intake_iff_intake"),
        "graph_nodes",
        "(kind = 'intake') = (intake IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_graph_nodes_intake_is_object"),
        "graph_nodes",
        "intake IS NULL OR jsonb_typeof(intake) = 'object'",
    )

    # --- documents, claims, claim_events -------------------------------------------
    op.create_table(
        "documents",
        sa.Column("id", _UUID, nullable=False, server_default=_GEN_UUID),
        sa.Column("session_id", _UUID, nullable=False),
        sa.Column("owner_id", _UUID, nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("file_name", sa.Text(), nullable=True),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("extractor", sa.Text(), nullable=False),
        sa.Column("char_count", sa.BigInteger(), nullable=False),
        sa.Column("fetched_at", _TZ, nullable=False, server_default=_NOW),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.UniqueConstraint("session_id", name="uq_documents_session_id"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], name="fk_documents_session_id_sessions"
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name="fk_documents_owner_id_users"),
        sa.CheckConstraint("kind IN ('web_url', 'upload_pdf')", name=op.f("ck_documents_kind")),
        sa.CheckConstraint(DOCUMENT_KIND_FIELDS_CHECK, name=op.f("ck_documents_kind_fields")),
    )

    op.create_table(
        "claims",
        sa.Column("id", _UUID, nullable=False, server_default=_GEN_UUID),
        sa.Column("session_id", _UUID, nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("origin_node_id", _UUID, nullable=False),
        sa.Column("key_point_index", sa.Integer(), nullable=True),
        sa.Column("alias_no", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("load_bearing", sa.Boolean(), nullable=False),
        sa.Column("created_at", _TZ, nullable=False, server_default=_NOW),
        sa.PrimaryKeyConstraint("id", name="pk_claims"),
        sa.UniqueConstraint("session_id", "id", name="uq_claims_session_id_id"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], name="fk_claims_session_id_sessions"
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "origin_node_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_claims_session_id_origin_node_id_graph_nodes",
        ),
        sa.CheckConstraint(
            "origin IN ('intake_candidate', 'captain_added', 'key_point')",
            name=op.f("ck_claims_origin"),
        ),
        sa.CheckConstraint(
            "kind IN ('prerequisite', 'core', 'key_point', 'captain')", name=op.f("ck_claims_kind")
        ),
        sa.CheckConstraint(CLAIM_ORIGIN_KIND_CHECK, name=op.f("ck_claims_origin_kind")),
        sa.CheckConstraint("alias_no >= 1", name=op.f("ck_claims_alias_no_positive")),
        sa.CheckConstraint(
            "(origin = 'key_point') = (key_point_index IS NOT NULL)",
            name=op.f("ck_claims_key_point_index_iff_key_point"),
        ),
        sa.CheckConstraint(
            "key_point_index IS NULL OR key_point_index >= 0",
            name=op.f("ck_claims_key_point_index"),
        ),
    )
    op.create_index(
        "uq_claims_session_id_alias_no", "claims", ["session_id", "alias_no"], unique=True
    )
    op.create_index(
        "uq_claims_origin_node_id_key_point_index",
        "claims",
        ["origin_node_id", "key_point_index"],
        unique=True,
    )

    op.create_table(
        "claim_events",
        sa.Column("id", _UUID, nullable=False, server_default=_GEN_UUID),
        sa.Column("session_id", _UUID, nullable=False),
        sa.Column("claim_id", _UUID, nullable=False),
        sa.Column("node_id", _UUID, nullable=False),
        sa.Column("step_id", _UUID, nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("created_at", _TZ, nullable=False, server_default=_NOW),
        sa.PrimaryKeyConstraint("id", name="pk_claim_events"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.id"], name="fk_claim_events_session_id_sessions"
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "claim_id"],
            ["claims.session_id", "claims.id"],
            name="fk_claim_events_session_id_claim_id_claims",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "node_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_claim_events_session_id_node_id_graph_nodes",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "step_id"],
            ["steps.session_id", "steps.id"],
            name="fk_claim_events_session_id_step_id_steps",
        ),
        sa.CheckConstraint(
            "kind IN ('declared_known', 'declared_unsure', 'declared_unknown',"
            " 'check_passed', 'check_partial', 'check_failed')",
            name=op.f("ck_claim_events_kind"),
        ),
        sa.CheckConstraint(
            "method IN ('intake', 'explain_back', 'quiz_answer')",
            name=op.f("ck_claim_events_method"),
        ),
        sa.CheckConstraint(
            "actor IN ('captain', 'model_grader')", name=op.f("ck_claim_events_actor")
        ),
        sa.CheckConstraint(
            CLAIM_EVENT_INTAKE_CHECK, name=op.f("ck_claim_events_intake_declaration")
        ),
    )
    op.create_index("ix_claim_events_claim_id", "claim_events", ["claim_id"])
    op.create_index("ix_claim_events_node_id", "claim_events", ["node_id"])
    op.create_index(
        "ix_claim_events_session_id_created_at", "claim_events", ["session_id", "created_at"]
    )

    # --- grants, purge_sessions(), stored waypoints ---------------------------------
    for statement in GRANTS:
        op.execute(statement)
    op.execute(PURGE_SESSIONS_V6)
    op.execute(RESHAPE_UP)


def downgrade() -> None:
    op.execute(RESHAPE_DOWN)
    op.execute(PURGE_SESSIONS_V1)
    for statement in REVOKES:
        op.execute(statement)

    op.drop_table("claim_events")
    op.drop_table("claims")
    op.drop_table("documents")

    op.drop_constraint(op.f("ck_graph_nodes_intake_is_object"), "graph_nodes", type_="check")
    op.drop_constraint(op.f("ck_graph_nodes_intake_iff_intake"), "graph_nodes", type_="check")
    op.drop_constraint(op.f("ck_graph_nodes_kind"), "graph_nodes", type_="check")
    op.create_check_constraint(
        op.f("ck_graph_nodes_kind"),
        "graph_nodes",
        "kind IN ('root', 'tool', 'blocked', 'waypoint', 'error')",
    )
    op.drop_column("graph_nodes", "intake")

    op.drop_index("uq_steps_one_live_overview", table_name="steps")
    op.drop_index("uq_steps_one_live_intake", table_name="steps")
    op.create_index(
        "uq_steps_one_overview",
        "steps",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("parent_node_id IS NULL"),
    )
    op.drop_constraint(op.f("ck_steps_answers_is_array"), "steps", type_="check")
    op.drop_column("steps", "frame_claim_ids")
    op.drop_column("steps", "answers")

    op.drop_constraint(op.f("ck_sessions_source_fields"), "sessions", type_="check")
    op.drop_constraint(op.f("ck_sessions_source_kind"), "sessions", type_="check")
    op.drop_column("sessions", "intake_submitted_at")
    op.drop_column("sessions", "goal")
    for name in _REPO_COLUMNS:
        op.alter_column("sessions", name, nullable=False)
    op.drop_column("sessions", "source_kind")

    op.drop_column("users", "document_notice_ack_at")
