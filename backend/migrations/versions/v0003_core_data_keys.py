"""Wrapped data-encryption keys, tenant-scoped (ADR 0021).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "core_data_keys",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kek_id", sa.String(64), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "purpose IN ('objects', 'field_values')", name=op.f("ck_core_data_keys_purpose")
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_core_data_keys_version")),
        sa.PrimaryKeyConstraint("tenant_id", "purpose", "version", name=op.f("pk_core_data_keys")),
        comment="Wrapped data-encryption keys (ADR 0021). Insert-only for the application role.",
    )
    op.execute("ALTER TABLE core_data_keys ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE core_data_keys FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON core_data_keys USING ({_CONDITION}) "
        f"WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT, INSERT ON core_data_keys TO ocricr_app")


def downgrade() -> None:
    op.drop_table("core_data_keys")
