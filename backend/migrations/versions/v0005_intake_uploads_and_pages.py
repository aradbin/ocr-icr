"""Batches, uploads and decoded pages (Phase 1 step 5b).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_TABLES = ("ingestion_batches", "ingestion_uploads", "pipeline_pages")


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def upgrade() -> None:
    op.create_table(
        "ingestion_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "channel IN ('upload', 'api', 'watched_folder')",
            name=op.f("ck_ingestion_batches_channel"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingestion_batches")),
        comment="A set of files received together (Phase 1 plan 5.4).",
    )
    op.create_table(
        "ingestion_uploads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=True),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(8), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(128), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("original_name", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('received', 'accepted', 'decoded', 'rejected', 'failed')",
            name=op.f("ck_ingestion_uploads_status"),
        ),
        sa.CheckConstraint(
            "kind IN ('png', 'jpeg', 'tiff', 'pdf')", name=op.f("ck_ingestion_uploads_kind")
        ),
        sa.CheckConstraint(
            "status NOT IN ('rejected', 'failed') OR reason IS NOT NULL",
            name=op.f("ck_ingestion_uploads_reason"),
        ),
        sa.CheckConstraint(
            "status = 'rejected' OR (object_key IS NOT NULL AND sha256 IS NOT NULL)",
            name=op.f("ck_ingestion_uploads_stored"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingestion_uploads")),
        comment=(
            "Received files. original_name is sealed with ValueCipher (ADR 0021); rejected and "
            "failed uploads carry a reason (no silent failures)."
        ),
    )
    op.create_index("ix_ingestion_uploads_batch", "ingestion_uploads", ["batch_id", "created_at"])
    op.create_index(
        "ix_ingestion_uploads_tenant_status",
        "ingestion_uploads",
        ["tenant_id", "status", "updated_at"],
    )
    op.create_table(
        "pipeline_pages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("upload_id", sa.Uuid(), nullable=False),
        sa.Column("source_index", sa.Integer(), nullable=False),
        sa.Column("image_key", sa.String(512), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("mode", sa.String(4), nullable=False),
        sa.Column("source_bits", sa.SmallInteger(), nullable=False),
        sa.Column("dpi_x", sa.Float(), nullable=True),
        sa.Column("dpi_y", sa.Float(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("mode IN ('L', 'RGB')", name=op.f("ck_pipeline_pages_mode")),
        sa.CheckConstraint("source_bits IN (1, 8, 16)", name=op.f("ck_pipeline_pages_source_bits")),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_pipeline_pages_size")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_pages")),
        sa.UniqueConstraint("upload_id", "source_index", name=op.f("uq_pipeline_pages_upload_id")),
        comment="Decoded pages, one per page of an upload (images are encrypted objects).",
    )
    for table in _TABLES:
        _isolate(table)
    op.execute("GRANT SELECT, INSERT ON ingestion_batches TO ocricr_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON ingestion_uploads TO ocricr_app")
    op.execute("GRANT SELECT, INSERT ON pipeline_pages TO ocricr_app")
    # Page assembly (step 7) links pages to documents; nothing else about a page changes.
    op.execute("GRANT UPDATE (document_id) ON pipeline_pages TO ocricr_app")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
