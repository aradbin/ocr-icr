"""Webhook export destinations (Phase 1 step 17b, ADR 0032 addendum).

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_T = "admin_export_destinations"


def upgrade() -> None:
    op.add_column(_T, sa.Column("url", sa.String(2000), nullable=True))
    op.add_column(_T, sa.Column("mutual_tls", sa.Boolean(), server_default="false", nullable=False))
    op.add_column(_T, sa.Column("signing_secret", sa.LargeBinary(), nullable=True))
    op.add_column(_T, sa.Column("secret_issued_by", sa.Uuid(), nullable=True))
    op.add_column(
        _T, sa.Column("secret_retrievable_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.drop_constraint(op.f("ck_admin_export_destinations_kind"), _T, type_="check")
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_kind"), _T, "kind IN ('file_drop', 'webhook')"
    )
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_webhook"),
        _T,
        "(kind = 'webhook') = (url IS NOT NULL)"
        " AND (kind <> 'webhook' OR (signing_secret IS NOT NULL AND secret_issued_by IS NOT NULL))",
    )
    op.execute(
        f"GRANT UPDATE (url, mutual_tls, signing_secret, secret_issued_by, "
        f"secret_retrievable_until) ON {_T} TO ocricr_app"
    )


def downgrade() -> None:
    # The old schema has no webhooks: their destinations are removed (their receipts stay).
    # Forced RLS hides rows from the owner too.
    op.execute(f"ALTER TABLE {_T} NO FORCE ROW LEVEL SECURITY")
    op.execute("DELETE FROM admin_export_destinations WHERE kind = 'webhook'")
    op.execute(f"ALTER TABLE {_T} FORCE ROW LEVEL SECURITY")
    op.drop_constraint(op.f("ck_admin_export_destinations_webhook"), _T, type_="check")
    op.drop_constraint(op.f("ck_admin_export_destinations_kind"), _T, type_="check")
    op.create_check_constraint(
        op.f("ck_admin_export_destinations_kind"), _T, "kind IN ('file_drop')"
    )
    for column in (
        "secret_retrievable_until",
        "secret_issued_by",
        "signing_secret",
        "mutual_tls",
        "url",
    ):
        op.drop_column(_T, column)
