from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

GCM_NONCE_BYTES = 12
SHA256_BYTES = 32

_UUID_DEFAULT = text("gen_random_uuid()")


def _tz(nullable: bool = False, *, now: bool = False) -> Any:
    return mapped_column(
        DateTime(timezone=True),
        nullable=nullable,
        server_default=func.now() if now else None,
    )


def _jsonb() -> Any:
    return mapped_column(JSONB(none_as_null=True), nullable=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "github_id IS NOT NULL OR google_sub IS NOT NULL",
            name="has_identity",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    github_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    github_login: Mapped[str | None] = mapped_column(Text, nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    google_sub: Mapped[str | None] = mapped_column(Text, unique=True, nullable=True)
    google_email: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB)
    private_repo_notice_ack_at: Mapped[datetime | None] = _tz(nullable=True)
    document_notice_ack_at: Mapped[datetime | None] = _tz(nullable=True)
    created_at: Mapped[datetime] = _tz(now=True)


class GitHubTokensRow(Base):
    __tablename__ = "github_tokens"
    __table_args__ = (
        CheckConstraint(
            f"octet_length(access_token_nonce) = {GCM_NONCE_BYTES}", name="access_nonce_len"
        ),
        CheckConstraint(
            f"octet_length(refresh_token_nonce) = {GCM_NONCE_BYTES}", name="refresh_nonce_len"
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    access_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    access_token_nonce: Mapped[bytes] = mapped_column(LargeBinary)
    access_expires_at: Mapped[datetime] = _tz()
    refresh_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    refresh_token_nonce: Mapped[bytes] = mapped_column(LargeBinary)
    refresh_expires_at: Mapped[datetime] = _tz()


class AuthSessionRow(Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint(f"octet_length(id_hash) = {SHA256_BYTES}", name="id_hash_len"),
    )

    id_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = _tz(now=True)
    last_seen_at: Mapped[datetime] = _tz(now=True)
    user_agent: Mapped[str] = mapped_column(Text)


_REPO_COLUMNS = ("installation_id", "repo_id", "repo_full_name", "ref", "commit_sha")
SESSION_SOURCE_FIELDS_CHECK = (
    "(source_kind = 'github_repo' AND "
    + " AND ".join(f"{c} IS NOT NULL" for c in _REPO_COLUMNS)
    + ") OR (source_kind <> 'github_repo' AND "
    + " AND ".join(f"{c} IS NULL" for c in _REPO_COLUMNS)
    + " AND private AND NOT shared)"
)


class SessionRow(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("status IN ('preparing', 'ready', 'failed')", name="status"),
        CheckConstraint(
            "source_kind IN ('github_repo', 'web_url', 'upload_pdf')", name="source_kind"
        ),
        CheckConstraint(SESSION_SOURCE_FIELDS_CHECK, name="source_fields"),
        Index("ix_sessions_owner_id_created_at", "owner_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    source_kind: Mapped[str] = mapped_column(Text)
    installation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    repo_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    repo_full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(Text, nullable=True)
    private: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(Text)
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    shared: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    intake_submitted_at: Mapped[datetime | None] = _tz(nullable=True)
    created_at: Mapped[datetime] = _tz(now=True)


_LIVE_STEP_STATUSES = "('queued', 'running', 'done')"


class StepRow(Base):
    __tablename__ = "steps"
    __table_args__ = (
        CheckConstraint("mode IN ('read_only', 'safe', 'auto')", name="mode"),
        CheckConstraint(
            "status IN ('queued', 'running', 'done', 'error', 'interrupted')", name="status"
        ),
        CheckConstraint(
            "answers IS NULL OR jsonb_typeof(answers) = 'array'", name="answers_is_array"
        ),
        UniqueConstraint("session_id", "id"),
        ForeignKeyConstraint(
            ["session_id", "parent_node_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_steps_session_id_parent_node_id_graph_nodes",
            use_alter=True,
        ),
        Index(
            "ix_steps_open",
            "status",
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_steps_steered_by_created_at", "steered_by", "created_at"),
        Index(
            "uq_steps_one_live_intake",
            "session_id",
            unique=True,
            postgresql_where=text(f"wedge = 'intake' AND status IN {_LIVE_STEP_STATUSES}"),
        ),
        Index(
            "uq_steps_one_live_overview",
            "session_id",
            unique=True,
            postgresql_where=text(f"wedge = 'overview' AND status IN {_LIVE_STEP_STATUSES}"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id"), index=True)
    parent_node_id: Mapped[UUID | None] = mapped_column(nullable=True)
    steered_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    wedge: Mapped[str] = mapped_column(Text)
    instruction: Mapped[str] = mapped_column(Text)
    allow_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    answers: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    frame_claim_ids: Mapped[list[UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), server_default=text("'{}'::uuid[]")
    )
    mode: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _tz(now=True)
    started_at: Mapped[datetime | None] = _tz(nullable=True)
    closed_at: Mapped[datetime | None] = _tz(nullable=True)


class StepDismissalRow(Base):
    __tablename__ = "step_dismissals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["session_id", "step_id"],
            ["steps.session_id", "steps.id"],
            name="fk_step_dismissals_session_id_step_id_steps",
        ),
    )

    session_id: Mapped[UUID] = mapped_column(index=True)
    step_id: Mapped[UUID] = mapped_column(primary_key=True)
    dismissed_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )


class GraphNodeRow(Base):
    __tablename__ = "graph_nodes"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('root', 'tool', 'blocked', 'intake', 'waypoint', 'error')", name="kind"
        ),
        CheckConstraint("mode IS NULL OR mode IN ('read_only', 'safe', 'auto')", name="mode"),
        CheckConstraint("(kind = 'root') = (step_id IS NULL)", name="step_id_iff_not_root"),
        CheckConstraint("parent_id IS DISTINCT FROM id", name="parent_not_self"),
        CheckConstraint("(kind = 'tool') = (tool IS NOT NULL)", name="tool_iff_tool"),
        CheckConstraint("(kind = 'blocked') = (blocked IS NOT NULL)", name="blocked_iff_blocked"),
        CheckConstraint("(kind = 'intake') = (intake IS NOT NULL)", name="intake_iff_intake"),
        CheckConstraint(
            "(kind = 'waypoint') = (waypoint IS NOT NULL)", name="waypoint_iff_waypoint"
        ),
        CheckConstraint("steer IS NULL OR jsonb_typeof(steer) = 'object'", name="steer_is_object"),
        CheckConstraint("tool IS NULL OR jsonb_typeof(tool) = 'object'", name="tool_is_object"),
        CheckConstraint(
            "blocked IS NULL OR jsonb_typeof(blocked) = 'object'", name="blocked_is_object"
        ),
        CheckConstraint(
            "intake IS NULL OR jsonb_typeof(intake) = 'object'", name="intake_is_object"
        ),
        CheckConstraint(
            "waypoint IS NULL OR jsonb_typeof(waypoint) = 'object'", name="waypoint_is_object"
        ),
        CheckConstraint(
            r"(kind = 'error' AND error IS NOT NULL AND error ~ '\S')"
            " OR (kind <> 'error' AND error IS NULL)",
            name="error_iff_error",
        ),
        UniqueConstraint("session_id", "id"),
        ForeignKeyConstraint(
            ["session_id", "step_id"],
            ["steps.session_id", "steps.id"],
            name="fk_graph_nodes_session_id_step_id_steps",
        ),
        ForeignKeyConstraint(
            ["session_id", "parent_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_graph_nodes_session_id_parent_id_graph_nodes",
        ),
        Index("ix_graph_nodes_session_id_created_at", "session_id", "created_at"),
        Index(
            "uq_graph_nodes_one_root",
            "session_id",
            unique=True,
            postgresql_where=text("kind = 'root'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id"))
    step_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    parent_id: Mapped[UUID | None] = mapped_column(nullable=True, index=True)
    kind: Mapped[str] = mapped_column(Text)
    steer: Mapped[dict[str, Any] | None] = _jsonb()
    mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool: Mapped[dict[str, Any] | None] = _jsonb()
    blocked: Mapped[dict[str, Any] | None] = _jsonb()
    intake: Mapped[dict[str, Any] | None] = _jsonb()
    waypoint: Mapped[dict[str, Any] | None] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _tz(now=True)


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


class DocumentRow(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint("kind IN ('web_url', 'upload_pdf')", name="kind"),
        CheckConstraint(DOCUMENT_KIND_FIELDS_CHECK, name="kind_fields"),
        UniqueConstraint("session_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id"))
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_type: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    byte_size: Mapped[int] = mapped_column(BigInteger)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str] = mapped_column(Text)
    extractor: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(BigInteger)
    fetched_at: Mapped[datetime] = _tz(now=True)


class ClaimRow(Base):
    __tablename__ = "claims"
    __table_args__ = (
        CheckConstraint(
            "origin IN ('intake_candidate', 'captain_added', 'key_point')", name="origin"
        ),
        CheckConstraint("kind IN ('prerequisite', 'core', 'key_point', 'captain')", name="kind"),
        CheckConstraint(CLAIM_ORIGIN_KIND_CHECK, name="origin_kind"),
        CheckConstraint("alias_no >= 1", name="alias_no_positive"),
        CheckConstraint(
            "(origin = 'key_point') = (key_point_index IS NOT NULL)",
            name="key_point_index_iff_key_point",
        ),
        CheckConstraint("key_point_index IS NULL OR key_point_index >= 0", name="key_point_index"),
        UniqueConstraint("session_id", "id"),
        ForeignKeyConstraint(
            ["session_id", "origin_node_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_claims_session_id_origin_node_id_graph_nodes",
        ),
        Index("uq_claims_session_id_alias_no", "session_id", "alias_no", unique=True),
        Index(
            "uq_claims_origin_node_id_key_point_index",
            "origin_node_id",
            "key_point_index",
            unique=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id"))
    origin: Mapped[str] = mapped_column(Text)
    origin_node_id: Mapped[UUID] = mapped_column()
    key_point_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    alias_no: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    load_bearing: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = _tz(now=True)


class ClaimEventRow(Base):
    __tablename__ = "claim_events"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('declared_known', 'declared_unsure', 'declared_unknown',"
            " 'check_passed', 'check_partial', 'check_failed')",
            name="kind",
        ),
        CheckConstraint("method IN ('intake', 'explain_back', 'quiz_answer')", name="method"),
        CheckConstraint("actor IN ('captain', 'model_grader')", name="actor"),
        CheckConstraint(CLAIM_EVENT_INTAKE_CHECK, name="intake_declaration"),
        ForeignKeyConstraint(
            ["session_id", "claim_id"],
            ["claims.session_id", "claims.id"],
            name="fk_claim_events_session_id_claim_id_claims",
        ),
        ForeignKeyConstraint(
            ["session_id", "node_id"],
            ["graph_nodes.session_id", "graph_nodes.id"],
            name="fk_claim_events_session_id_node_id_graph_nodes",
        ),
        ForeignKeyConstraint(
            ["session_id", "step_id"],
            ["steps.session_id", "steps.id"],
            name="fk_claim_events_session_id_step_id_steps",
        ),
        Index("ix_claim_events_session_id_created_at", "session_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=_UUID_DEFAULT)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("sessions.id"))
    claim_id: Mapped[UUID] = mapped_column(index=True)
    node_id: Mapped[UUID] = mapped_column(index=True)
    step_id: Mapped[UUID | None] = mapped_column(nullable=True)
    kind: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _tz(now=True)


class WebhookDeliveryRow(Base):
    __tablename__ = "webhook_deliveries"

    delivery_id: Mapped[str] = mapped_column(Text, primary_key=True)
    received_at: Mapped[datetime] = _tz(now=True)
