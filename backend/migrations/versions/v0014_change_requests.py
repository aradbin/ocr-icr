"""Maker-checker change requests (Phase 1 step 12a, ADR 0029).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_STATES = "'pending', 'approved', 'rejected', 'withdrawn', 'stale'"


def upgrade() -> None:
    op.create_table(
        "admin_change_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("diff", postgresql.JSONB(), nullable=False),
        sa.Column("base_fingerprint", sa.String(64), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("maker", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(500), nullable=True),
        sa.CheckConstraint(f"status IN ({_STATES})", name=op.f("ck_admin_change_requests_status")),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL) "
            "AND (status = 'pending') = (decided_by IS NULL)",
            name=op.f("ck_admin_change_requests_decided"),
        ),
        sa.CheckConstraint(
            "status <> 'approved' OR decided_by <> maker",
            name=op.f("ck_admin_change_requests_four_eyes"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_change_requests")),
        comment=(
            "Maker-checker change requests (ADR 0029): proposed configuration change, its diff "
            "and the fingerprint of what it was based on. Approval applies it in the same "
            "transaction."
        ),
    )
    op.create_index(
        "ix_admin_change_requests_status",
        "admin_change_requests",
        ["tenant_id", "status", "created_at"],
    )
    op.execute("ALTER TABLE admin_change_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_change_requests FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON admin_change_requests "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT, INSERT ON admin_change_requests TO ocricr_app")
    op.execute(
        "GRANT UPDATE (status, decided_by, decided_at, decision_note) "
        "ON admin_change_requests TO ocricr_app"
    )
    # Role mappings now change through approved change requests (the only code path that writes).
    op.execute("GRANT INSERT, DELETE ON admin_role_mappings TO ocricr_app")


def downgrade() -> None:
    op.execute("REVOKE INSERT, DELETE ON admin_role_mappings FROM ocricr_app")
    op.drop_table("admin_change_requests")
