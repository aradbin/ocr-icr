"""Pull destinations for the results API (Phase 1 step 17c, ADR 0032 addendum).

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_T = "admin_export_destinations"


def upgrade() -> None:
    op.add_column(_T, sa.Column("api_client_id", sa.Uuid(), nullable=True))
    op.drop_constraint(op.f("ck_admin_export_destinations_kind"), _T, type_="check")
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_kind"), _T, "kind IN ('file_drop', 'webhook', 'pull')"
    )
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_pull"),
        _T,
        "(kind = 'pull') = (api_client_id IS NOT NULL)",
    )
    op.create_index(
        "ix_admin_export_destinations_pull_client",
        _T,
        ["api_client_id"],
        postgresql_where=sa.text("kind = 'pull' AND status = 'active'"),
    )
    op.execute(f"GRANT UPDATE (api_client_id) ON {_T} TO ocricr_app")


def downgrade() -> None:
    # The old schema has no pull destinations: they are removed (their receipts stay).
    op.execute(f"ALTER TABLE {_T} NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM admin_export_destinations WHERE kind = 'pull'")
    op.execute(f"ALTER TABLE {_T} FORCE ROW LEVEL SECURITY")
    op.drop_index("ix_admin_export_destinations_pull_client", table_name=_T)
    op.drop_constraint(op.f("ck_admin_export_destinations_pull"), _T, type_="check")
    op.drop_constraint(op.f("ck_admin_export_destinations_kind"), _T, type_="check")
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_kind"), _T, "kind IN ('file_drop', 'webhook')"
    )
    op.drop_column(_T, "api_client_id")
