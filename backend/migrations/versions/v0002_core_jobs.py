"""Job queue table (ADR 0005 addendum).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "core_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(100), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("enqueued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_token", sa.String(64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reason", sa.String(128), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'dead')", name=op.f("ck_core_jobs_state")
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts", name=op.f("ck_core_jobs_attempts")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_core_jobs")),
        comment="Job queue (ADR 0005). References only, never document content.",
    )
    op.create_index(
        "uq_core_jobs_tenant_key", "core_jobs", ["tenant_id", "idempotency_key"], unique=True
    )
    op.create_index(
        "ix_core_jobs_claim",
        "core_jobs",
        ["kind", "available_at", "enqueued_at"],
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_core_jobs_dead", "core_jobs", ["tenant_id"], postgresql_where=sa.text("state = 'dead'")
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON core_jobs TO ocricr_app")


def downgrade() -> None:
    op.drop_table("core_jobs")
