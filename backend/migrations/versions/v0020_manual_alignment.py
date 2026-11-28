"""Manual alignment re-crops a page (step 16b, ADR 0040): the application may delete crops.

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("GRANT DELETE ON pipeline_field_crops TO ocricr_app")


def downgrade() -> None:
    op.execute("REVOKE DELETE ON pipeline_field_crops FROM ocricr_app")
