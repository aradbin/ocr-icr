"""Watched-folder ingestion sources (Phase 1 step 13b, ADR 0039).

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "admin_ingestion_sources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("folder", sa.String(255), nullable=False),
        sa.Column("form_hint", sa.String(64), nullable=True),
        sa.Column("max_pending_pages", sa.Integer(), nullable=False),
        sa.Column("after_success", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("changed_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('watched_folder')", name=op.f("ck_admin_ingestion_sources_kind")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_admin_ingestion_sources_status")
        ),
        sa.CheckConstraint(
            "after_success IN ('move', 'delete')",
            name=op.f("ck_admin_ingestion_sources_after_success"),
        ),
        sa.CheckConstraint(
            "max_pending_pages > 0", name=op.f("ck_admin_ingestion_sources_max_pending_pages")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_ingestion_sources")),
        comment=(
            "Ingestion sources (ADR 0039): watched folders below <watch_root>/<tenant id>/, "
            "changed only through change requests."
        ),
    )
    op.create_index(
        "ix_admin_ingestion_sources_active_folder",
        "admin_ingestion_sources",
        ["tenant_id", "folder"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.execute("ALTER TABLE admin_ingestion_sources ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_ingestion_sources FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON admin_ingestion_sources "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT, INSERT ON admin_ingestion_sources TO ocricr_app")
    op.execute(
        "GRANT UPDATE (name, folder, form_hint, max_pending_pages, after_success, status, "
        "changed_by, updated_at) ON admin_ingestion_sources TO ocricr_app"
    )

    op.add_column("ingestion_batches", sa.Column("source_id", sa.Uuid(), nullable=True))
    op.add_column("ingestion_uploads", sa.Column("source_ref", sa.String(32), nullable=True))
    op.create_index(
        "ix_ingestion_uploads_source_ref",
        "ingestion_uploads",
        ["tenant_id", "source_ref"],
        unique=True,
        postgresql_where=sa.text("source_ref IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_ingestion_uploads_source_ref", table_name="ingestion_uploads")
    op.drop_column("ingestion_uploads", "source_ref")
    op.drop_column("ingestion_batches", "source_id")
    op.drop_index("ix_admin_ingestion_sources_active_folder", table_name="admin_ingestion_sources")
    op.drop_table("admin_ingestion_sources")
