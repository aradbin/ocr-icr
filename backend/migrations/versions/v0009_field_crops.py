"""Field crops and recognizer candidates (Phase 1 step 8b, ADR 0036).

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "pipeline_field_crops",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("page_id", sa.Uuid(), nullable=False),
        sa.Column("crop_key", sa.String(512), nullable=False),
        sa.Column("crop_dpi", sa.Float(), nullable=False),
        sa.Column("margin_mm", sa.Float(), nullable=False),
        sa.Column("quad", sa.ARRAY(sa.Float()), nullable=False),
        sa.Column("shift_x_mm", sa.Float(), nullable=False),
        sa.Column("shift_y_mm", sa.Float(), nullable=False),
        sa.Column("outside_scan", sa.Boolean(), nullable=False),
        sa.Column("recognizer", sa.String(64), nullable=True),
        sa.Column("recognizer_version", sa.String(64), nullable=True),
        sa.Column("calibrated", sa.Boolean(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("candidates", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("cardinality(quad) = 8", name=op.f("ck_pipeline_field_crops_quad")),
        sa.CheckConstraint(
            "(recognizer IS NULL) = (candidates IS NULL) "
            "AND (recognizer IS NULL) = (confidence IS NULL)",
            name=op.f("ck_pipeline_field_crops_recognition"),
        ),
        sa.PrimaryKeyConstraint("document_id", "field_name", name=op.f("pk_pipeline_field_crops")),
        comment=(
            "One crop per field of a document: encrypted image object, its quad in page pixels "
            "(FieldLocation) and the recognizer's candidates, sealed with ValueCipher (ADR 0036)."
        ),
    )
    op.execute("ALTER TABLE pipeline_field_crops ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pipeline_field_crops FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON pipeline_field_crops "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    # Crops are written once; nothing about them changes afterwards.
    op.execute("GRANT SELECT, INSERT ON pipeline_field_crops TO ocricr_app")


def downgrade() -> None:
    op.drop_table("pipeline_field_crops")
