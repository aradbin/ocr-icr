"""Page status, quality measurements and the normalized image (Phase 1 step 6, ADR 0035).

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = "status, reason, qa_warnings, skew_degrees, blur_score, ink_ratio, normalized_key"


def upgrade() -> None:
    op.add_column(
        "pipeline_pages",
        sa.Column("status", sa.String(16), server_default="decoded", nullable=False),
    )
    op.add_column("pipeline_pages", sa.Column("reason", sa.String(128), nullable=True))
    op.add_column(
        "pipeline_pages", sa.Column("qa_warnings", sa.ARRAY(sa.String(32)), nullable=True)
    )
    op.add_column("pipeline_pages", sa.Column("skew_degrees", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("blur_score", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("ink_ratio", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("normalized_key", sa.String(512), nullable=True))
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"),
        "pipeline_pages",
        "status IN ('decoded', 'checked', 'preprocessed', 'rejected', 'blank', 'failed')",
    )
    op.create_check_constraint(
        op.f("ck_pipeline_pages_reason"),
        "pipeline_pages",
        "status NOT IN ('rejected', 'failed') OR reason IS NOT NULL",
    )
    op.execute(f"GRANT UPDATE ({_COLUMNS}) ON pipeline_pages TO ocricr_app")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE ({_COLUMNS}) ON pipeline_pages FROM ocricr_app")
    op.drop_constraint(op.f("ck_pipeline_pages_reason"), "pipeline_pages", type_="check")
    op.drop_constraint(op.f("ck_pipeline_pages_status"), "pipeline_pages", type_="check")
    for column in (
        "normalized_key",
        "ink_ratio",
        "blur_score",
        "skew_degrees",
        "qa_warnings",
        "reason",
        "status",
    ):
        op.drop_column("pipeline_pages", column)
