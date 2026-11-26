"""Users, sessions and pending sign-ins (Phase 1 step 10b, ADR 0026).

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_TABLES = ("admin_users", "admin_sessions", "admin_login_requests")


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("idp_issuer", sa.String(512), nullable=False),
        sa.Column("idp_subject", sa.String(255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_users")),
        sa.UniqueConstraint(
            "tenant_id", "idp_issuer", "idp_subject", name=op.f("uq_admin_users_tenant_id")
        ),
        comment="People who signed in, by their IdP identity. No names or passwords (ADR 0026).",
    )
    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("secret_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("auth_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acr", sa.String(128), nullable=True),
        sa.Column("groups", sa.ARRAY(sa.String(255)), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(32), nullable=True),
        sa.CheckConstraint(
            "(revoked_at IS NULL) = (revoke_reason IS NULL)",
            name=op.f("ck_admin_sessions_revoked"),
        ),
        sa.CheckConstraint("expires_at > created_at", name=op.f("ck_admin_sessions_expiry")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_sessions")),
        sa.UniqueConstraint("secret_hash", name=op.f("uq_admin_sessions_secret_hash")),
        comment=(
            "Server-side sessions. Only a SHA-256 of the cookie secret is stored; "
            "idle and absolute timeouts are enforced on every request (ADR 0026)."
        ),
    )
    op.create_index("ix_admin_sessions_user", "admin_sessions", ["user_id", "created_at"])
    op.create_table(
        "admin_login_requests",
        sa.Column("state_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("secrets", sa.LargeBinary(), nullable=False),
        sa.Column("binding_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reauth_session_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("state_hash", name=op.f("pk_admin_login_requests")),
        comment=(
            "Sign-ins waiting for the IdP's callback, used once and only by the browser that "
            "started them. Nonce and PKCE verifier are sealed with ValueCipher; state and "
            "browser binding are kept only as hashes."
        ),
    )
    for table in _TABLES:
        _isolate(table)
    op.execute("GRANT SELECT, INSERT ON admin_users TO ocricr_app")
    op.execute("GRANT UPDATE (last_login_at) ON admin_users TO ocricr_app")
    op.execute("GRANT SELECT, INSERT ON admin_sessions TO ocricr_app")
    op.execute(
        "GRANT UPDATE (last_seen_at, auth_time, acr, revoked_at, revoke_reason) "
        "ON admin_sessions TO ocricr_app"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON admin_login_requests TO ocricr_app")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
