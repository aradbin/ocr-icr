"""Corrections within the undo window (step 16c, ADR 0030): a ``correct`` review action.

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW = "action IN ('key', 'mark', 'adjudicate', 'skip', 'wrong_crop', 'correct')"
_OLD = "action IN ('key', 'mark', 'adjudicate', 'skip', 'wrong_crop')"


def upgrade() -> None:
    op.drop_constraint(op.f("ck_review_actions_action"), "review_actions", type_="check")
    op.create_check_constraint(op.f("ck_review_actions_action"), "review_actions", _NEW)


def downgrade() -> None:
    # The old schema has no corrections: keep them as the key or mark they were (their values
    # stay; only the label "correction" is lost). Forced RLS hides rows from the owner too.
    op.drop_constraint(op.f("ck_review_actions_action"), "review_actions", type_="check")
    op.execute("ALTER TABLE review_actions NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE review_actions SET action = CASE WHEN mark IS NULL THEN 'key' ELSE 'mark' END"
        " WHERE action = 'correct'"
    )
    op.execute("ALTER TABLE review_actions FORCE ROW LEVEL SECURITY")
    op.create_check_constraint(op.f("ck_review_actions_action"), "review_actions", _OLD)
