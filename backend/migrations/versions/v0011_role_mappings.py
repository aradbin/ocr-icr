"""IdP group to role mappings (Phase 1 step 11, ADR 0027).

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_ROLES = "'operator', 'senior_verifier', 'supervisor', 'config_admin', 'system_admin', 'auditor'"


def upgrade() -> None:
    op.create_table(
        "admin_role_mappings",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("idp_group", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.CheckConstraint(f"role IN ({_ROLES})", name=op.f("ck_admin_role_mappings_role")),
        sa.CheckConstraint("length(idp_group) > 0", name=op.f("ck_admin_role_mappings_group")),
        sa.PrimaryKeyConstraint(
            "tenant_id", "idp_group", "role", name=op.f("pk_admin_role_mappings")
        ),
        comment=(
            "Which IdP groups hold which role, per tenant. The application may only read it: "
            "changes go through maker-checker (step 12) or the first-install bootstrap."
        ),
    )
    op.execute("ALTER TABLE admin_role_mappings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_role_mappings FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON admin_role_mappings "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT ON admin_role_mappings TO ocricr_app")


def downgrade() -> None:
    op.drop_table("admin_role_mappings")
