"""Application group role and the tenant registry.

Revision ID: 0001
Revises:
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The group role is cluster-wide and may be pre-created by the bank's DBA; it is never dropped
    # by a downgrade, because other databases on the cluster may use it.
    op.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ocricr_app') THEN "
        "CREATE ROLE ocricr_app NOLOGIN NOBYPASSRLS; "
        "END IF; END $$"
    )
    op.create_table(
        "core_tenants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('active', 'suspended')", name=op.f("ck_core_tenants_status")
        ),
        sa.CheckConstraint(
            "code ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name=op.f("ck_core_tenants_code_format")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_core_tenants")),
        sa.UniqueConstraint("code", name=op.f("uq_core_tenants_code")),
        comment="Tenant registry. Not tenant-scoped: the application role may only read it.",
    )
    op.execute("GRANT SELECT ON core_tenants TO ocricr_app")


def downgrade() -> None:
    op.drop_table("core_tenants")
