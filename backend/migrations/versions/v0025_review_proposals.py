"""What became of the machine's reading of each field (demo plan items 4 and 5).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ALLOWED = {
    "review_actions": "'confirmed', 'corrected'",
    "review_fields": "'right', 'wrong'",
}


def upgrade() -> None:
    for table, allowed in _ALLOWED.items():
        op.add_column(table, sa.Column("proposal", sa.String(16), nullable=True))
        op.create_check_constraint(op.f(f"ck_{table}_proposal"), table, f"proposal IN ({allowed})")
    op.execute("GRANT UPDATE (proposal) ON review_fields TO ocricr_app")


def downgrade() -> None:
    for table in _ALLOWED:
        op.drop_constraint(op.f(f"ck_{table}_proposal"), table, type_="check")
        op.drop_column(table, "proposal")  # its grant goes with it
