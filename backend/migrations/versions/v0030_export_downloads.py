"""Finished forms downloaded by supervisors, each with its receipt (ADR 0049).

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "export_downloads",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("payload_bytes", sa.BigInteger(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("format IN ('csv', 'json')", name=op.f("ck_export_downloads_format")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_export_downloads")),
        comment=(
            "One finished form downloaded by a person: who, when, the format, and the file's "
            "SHA-256 and size (ADR 0049, T43). No content."
        ),
    )
    op.create_index("ix_export_downloads_document", "export_downloads", ["document_id", "at"])
    op.execute("ALTER TABLE export_downloads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE export_downloads FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON export_downloads "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    # Evidence, like delivery receipts: the application adds them and never changes them.
    op.execute("GRANT SELECT, INSERT ON export_downloads TO ocricr_app")


def downgrade() -> None:
    op.drop_index("ix_export_downloads_document", table_name="export_downloads")
    op.drop_table("export_downloads")
