"""Export destinations and delivery receipts (Phase 1 step 17a, ADR 0032).

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def _tenant_isolation(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def upgrade() -> None:
    op.create_table(
        "admin_export_destinations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("form_id", sa.String(64), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("folder", sa.String(255), nullable=True),
        sa.Column("csv_columns", sa.ARRAY(sa.String(64)), server_default="{}", nullable=False),
        sa.Column("csv_dialect", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("changed_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('file_drop')", name=op.f("ck_admin_export_destinations_kind")),
        sa.CheckConstraint(
            "format IN ('json', 'csv')", name=op.f("ck_admin_export_destinations_format")
        ),
        sa.CheckConstraint(
            "csv_dialect IN ('plain', 'excel')",
            name=op.f("ck_admin_export_destinations_csv_dialect"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_admin_export_destinations_status")
        ),
        sa.CheckConstraint(
            "kind <> 'file_drop' OR folder IS NOT NULL",
            name=op.f("ck_admin_export_destinations_folder"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_export_destinations")),
        comment=(
            "Export destinations (ADR 0032): where verified documents go and in which format, "
            "changed only through change requests. No destination, no export."
        ),
    )
    op.create_index(
        "ix_admin_export_destinations_active_name",
        "admin_export_destinations",
        ["tenant_id", "name"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    _tenant_isolation("admin_export_destinations")
    op.execute("GRANT SELECT, INSERT ON admin_export_destinations TO ocricr_app")
    op.execute(
        "GRANT UPDATE (name, format, form_id, required, folder, csv_columns, csv_dialect, "
        "status, changed_by, updated_at) ON admin_export_destinations TO ocricr_app"
    )

    op.create_table(
        "export_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.String(64), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("format", sa.String(8), nullable=True),
        sa.Column("payload_sha256", sa.String(64), nullable=True),
        sa.Column("payload_bytes", sa.BigInteger(), nullable=True),
        sa.Column("target", sa.String(255), nullable=True),
        sa.Column("response_status", sa.SmallInteger(), nullable=True),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed', 'cancelled')",
            name=op.f("ck_export_deliveries_status"),
        ),
        sa.CheckConstraint(
            "(status = 'delivered') = (delivered_at IS NOT NULL)"
            " AND (status <> 'delivered' OR (payload_sha256 IS NOT NULL AND format IS NOT NULL))",
            name=op.f("ck_export_deliveries_receipt"),
        ),
        sa.CheckConstraint(
            "status NOT IN ('failed', 'cancelled') OR reason IS NOT NULL",
            name=op.f("ck_export_deliveries_reason"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_export_deliveries_attempts")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_export_deliveries")),
        sa.UniqueConstraint(
            "document_id",
            "destination_id",
            "generation",
            name=op.f("uq_export_deliveries_document_id"),
        ),
        comment=(
            "One delivery of a document to a destination, and its receipt: the payload's "
            "SHA-256 and size, the target, the response status and the time (ADR 0032, T43). "
            "No content."
        ),
    )
    op.create_index("ix_export_deliveries_document", "export_deliveries", ["document_id"])
    op.create_index(
        "ix_export_deliveries_status", "export_deliveries", ["tenant_id", "status", "updated_at"]
    )
    _tenant_isolation("export_deliveries")
    # Receipts are evidence (T43): the application may record attempts and outcomes, never
    # delete them or change what a delivery was for.
    op.execute("GRANT SELECT, INSERT ON export_deliveries TO ocricr_app")
    op.execute(
        "GRANT UPDATE (status, attempts, format, payload_sha256, payload_bytes, target, "
        "response_status, reason, updated_at, delivered_at) ON export_deliveries TO ocricr_app"
    )


def downgrade() -> None:
    op.drop_index("ix_export_deliveries_status", table_name="export_deliveries")
    op.drop_index("ix_export_deliveries_document", table_name="export_deliveries")
    op.drop_table("export_deliveries")
    op.drop_index(
        "ix_admin_export_destinations_active_name", table_name="admin_export_destinations"
    )
    op.drop_table("admin_export_destinations")
