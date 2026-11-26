"""Page identification and assembly columns (Phase 1 step 7, ADR 0025).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_STATES = "'decoded', 'checked', 'preprocessed', 'rejected', 'blank', 'failed'"
_NEW_STATES = (
    "'decoded', 'checked', 'preprocessed', 'identified', 'unidentified', 'needs_classification', "
    "'rejected', 'blank', 'failed'"
)
_COLUMNS = "form_id, form_version, form_page, identify_method, identify_score, role"


def upgrade() -> None:
    op.add_column("pipeline_pages", sa.Column("form_id", sa.String(64), nullable=True))
    op.add_column("pipeline_pages", sa.Column("form_version", sa.String(32), nullable=True))
    op.add_column("pipeline_pages", sa.Column("form_page", sa.Integer(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("identify_method", sa.String(16), nullable=True))
    op.add_column("pipeline_pages", sa.Column("identify_score", sa.Float(), nullable=True))
    op.add_column("pipeline_pages", sa.Column("role", sa.String(16), nullable=True))
    op.drop_constraint(op.f("ck_pipeline_pages_status"), "pipeline_pages", type_="check")
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"), "pipeline_pages", f"status IN ({_NEW_STATES})"
    )
    op.create_check_constraint(
        op.f("ck_pipeline_pages_role"), "pipeline_pages", "role IN ('form_page', 'attachment')"
    )
    op.create_check_constraint(
        op.f("ck_pipeline_pages_identified"),
        "pipeline_pages",
        "status <> 'identified' OR (form_id IS NOT NULL AND form_page IS NOT NULL)",
    )
    op.execute(f"GRANT UPDATE ({_COLUMNS}) ON pipeline_pages TO ocricr_app")


def downgrade() -> None:
    op.execute(f"REVOKE UPDATE ({_COLUMNS}) ON pipeline_pages FROM ocricr_app")
    op.drop_constraint(op.f("ck_pipeline_pages_identified"), "pipeline_pages", type_="check")
    op.drop_constraint(op.f("ck_pipeline_pages_role"), "pipeline_pages", type_="check")
    op.drop_constraint(op.f("ck_pipeline_pages_status"), "pipeline_pages", type_="check")
    # Identification results fall back to preprocessed: it runs again after a re-upgrade.
    # Every tenant's rows: the owner is exempt from row security only while it is not forced.
    op.execute("ALTER TABLE pipeline_pages NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE pipeline_pages SET status = 'preprocessed', reason = NULL"
        " WHERE status IN ('identified', 'unidentified', 'needs_classification')"
    )
    op.execute("ALTER TABLE pipeline_pages FORCE ROW LEVEL SECURITY")
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"), "pipeline_pages", f"status IN ({_OLD_STATES})"
    )
    for column in (
        "role",
        "identify_score",
        "identify_method",
        "form_page",
        "form_version",
        "form_id",
    ):
        op.drop_column("pipeline_pages", column)
