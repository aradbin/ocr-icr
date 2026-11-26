"""Page registration results (Phase 1 step 8a, ADR 0024).

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "'decoded', 'checked', 'preprocessed', 'identified', 'unidentified', 'needs_classification', "
    "'rejected', 'blank', 'failed'"
)
_NEW = (
    "'decoded', 'checked', 'preprocessed', 'identified', 'unidentified', 'needs_classification', "
    "'registered', 'alignment_failed', 'rejected', 'blank', 'failed'"
)
_COLUMNS = (
    "homography, alignment_method, alignment_agreement, alignment_residual_mm, marks_found, "
    "measured_dpi"
)


def upgrade() -> None:
    op.add_column("pipeline_pages", sa.Column("homography", sa.ARRAY(sa.Float()), nullable=True))
    op.add_column("pipeline_pages", sa.Column("alignment_method", sa.String(16), nullable=True))
    op.add_column("pipeline_pages", sa.Column("alignment_agreement", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("alignment_residual_mm", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("marks_found", sa.Integer(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("measured_dpi", sa.Float(), nullable=True))
    op.drop_constraint(op.f("ck_pipeline_pages_status"), "pipeline_pages", type_="check")
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"), "pipeline_pages", f"status IN ({_NEW})"
    )
    op.execute(f"GRANT UPDATE ({_COLUMNS}) ON pipeline_pages TO ocricr_app")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE ({_COLUMNS}) ON pipeline_pages FROM ocricr_app")
    op.drop_constraint(op.f("ck_pipeline_pages_status"), "pipeline_pages", type_="check")
    # Registered pages fall back to identified: registration runs again after a re-upgrade.
    # Every tenant's rows: the owner is exempt from row security only while it is not forced.
    op.execute("ALTER TABLE pipeline_pages NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE pipeline_pages SET status = 'identified', reason = NULL"
        " WHERE status IN ('registered', 'alignment_failed')"
    )
    op.execute("ALTER TABLE pipeline_pages FORCE ROW LEVEL SECURITY")
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"), "pipeline_pages", f"status IN ({_OLD})"
    )
    for column in (
        "measured_dpi",
        "marks_found",
        "alignment_residual_mm",
        "alignment_agreement",
        "alignment_method",
        "homography",
    ):
        op.drop_column("pipeline_pages", column)
