"""Finding a person's own recent batches, for the Upload page (ADR 0038 addendum).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_ingestion_batches_owner",
        "ingestion_batches",
        ["tenant_id", "created_by", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_ingestion_batches_owner", "ingestion_batches")
