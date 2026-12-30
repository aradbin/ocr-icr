"""Review work is handed out one form at a time: oldest document first (ADR 0048).

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_WAITING = sa.text("state IN ('open', 'leased')")


def upgrade() -> None:
    op.drop_index("ix_review_tasks_claimable", "review_tasks")
    op.create_index(
        "ix_review_tasks_claimable",
        "review_tasks",
        ["tenant_id", "kind", sa.text("priority DESC"), "created_at", "document_id", "slot"],
        postgresql_where=_WAITING,
    )


def downgrade() -> None:
    op.drop_index("ix_review_tasks_claimable", "review_tasks")
    op.create_index(
        "ix_review_tasks_claimable",
        "review_tasks",
        ["tenant_id", "kind", "priority", "field_type", "created_at"],
        postgresql_where=_WAITING,
    )
