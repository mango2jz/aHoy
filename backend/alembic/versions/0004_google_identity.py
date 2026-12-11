"""Add set-once Google identity keys and allow Google-only users.

Run as ahoy_owner. Downgrade refuses while any user lacks a GitHub identity, since
the previous schema cannot represent Google-only accounts and linked users lose
Google sign-in when this migration is reversed.

Revision ID: 0004_google_identity
Revises: 0003_step_dismissals
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_google_identity"
down_revision: str | None = "0003_step_dismissals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_IDENTITY_FUNCTION = "users_identity_set_once_fn"
_IDENTITY_TRIGGER = "users_identity_set_once"


def upgrade() -> None:
    op.alter_column("users", "github_id", existing_type=sa.BigInteger(), nullable=True)
    op.alter_column("users", "github_login", existing_type=sa.Text(), nullable=True)
    op.alter_column("users", "avatar_url", existing_type=sa.Text(), nullable=True)
    op.add_column("users", sa.Column("google_sub", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("google_email", sa.Text(), nullable=True))
    op.create_unique_constraint("uq_users_google_sub", "users", ["google_sub"])
    op.create_check_constraint(
        op.f("ck_users_has_identity"),
        "users",
        "github_id IS NOT NULL OR google_sub IS NOT NULL",
    )
    op.execute("GRANT UPDATE (github_id, google_sub, google_email) ON users TO ahoy_app")
    op.execute(
        f"""
        CREATE FUNCTION {_IDENTITY_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public, pg_temp
        AS $$
        BEGIN
            IF OLD.github_id IS NOT NULL
                AND NEW.github_id IS DISTINCT FROM OLD.github_id THEN
                RAISE EXCEPTION 'github_id is set once' USING ERRCODE = '23514';
            END IF;
            IF OLD.google_sub IS NOT NULL
                AND NEW.google_sub IS DISTINCT FROM OLD.google_sub THEN
                RAISE EXCEPTION 'google_sub is set once' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {_IDENTITY_TRIGGER} BEFORE UPDATE ON users "
        f"FOR EACH ROW EXECUTE FUNCTION {_IDENTITY_FUNCTION}()"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM users WHERE github_id IS NULL) THEN "
        "RAISE EXCEPTION 'cannot downgrade Google identities while users lack github_id'; "
        "END IF; END $$"
    )

    op.execute("REVOKE UPDATE (github_id, google_sub, google_email) ON users FROM ahoy_app")
    op.execute(f"DROP TRIGGER {_IDENTITY_TRIGGER} ON users")
    op.execute(f"DROP FUNCTION {_IDENTITY_FUNCTION}()")
    op.drop_constraint(op.f("ck_users_has_identity"), "users", type_="check")
    op.drop_constraint("uq_users_google_sub", "users", type_="unique")
    op.drop_column("users", "google_email")
    op.drop_column("users", "google_sub")
    op.execute("UPDATE users SET avatar_url = '' WHERE avatar_url IS NULL")
    op.alter_column("users", "github_id", existing_type=sa.BigInteger(), nullable=False)
    op.alter_column("users", "github_login", existing_type=sa.Text(), nullable=False)
    op.alter_column("users", "avatar_url", existing_type=sa.Text(), nullable=False)
