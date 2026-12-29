"""What identity cards behind a form say about its fields (docs/plans/nid-cards.md, step 5).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "pipeline_card_values",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=True),
        sa.Column("card_id", sa.String(64), nullable=True),
        sa.Column("card_version", sa.String(32), nullable=True),
        sa.Column("page_id", sa.Uuid(), nullable=True),
        sa.Column("crop_key", sa.String(512), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("reading", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('read', 'conflict', 'unreadable', 'unmatched', 'not_found')",
            name=op.f("ck_pipeline_card_values_state"),
        ),
        sa.CheckConstraint(
            "source IN ('print', 'barcode', 'both')", name=op.f("ck_pipeline_card_values_source")
        ),
        sa.CheckConstraint(
            "(state = 'read') = (reading IS NOT NULL) AND (state = 'read') = (source IS NOT NULL)",
            name=op.f("ck_pipeline_card_values_reading"),
        ),
        sa.CheckConstraint(
            "(page_id IS NULL) = (crop_key IS NULL)", name=op.f("ck_pipeline_card_values_crop")
        ),
        sa.PrimaryKeyConstraint("document_id", "field_name", name=op.f("pk_pipeline_card_values")),
        comment=(
            "What an identity card copied behind the form says about a form field, sealed with "
            "ValueCipher, or why nothing is known."
        ),
    )
    op.execute("ALTER TABLE pipeline_card_values ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pipeline_card_values FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON pipeline_card_values "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    # Never changed; read again from scratch after a manual alignment.
    op.execute("GRANT SELECT, INSERT, DELETE ON pipeline_card_values TO ocricr_app")


def downgrade() -> None:
    op.drop_table("pipeline_card_values")
