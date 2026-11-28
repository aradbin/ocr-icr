"""Review rounds (re-keying by a supervisor) and rejected review documents (step 16a, ADR 0040).

Also widens ``pipeline_pages.status`` to 32 characters: ``needs_classification`` (20) never fit
in 16, so a page needing classification could not be saved (found by the supervision tests).

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PAGE_STATES = (
    "'decoded', 'checked', 'preprocessed', 'identified', 'unidentified', 'needs_classification', "
    "'registered', 'alignment_failed', 'rejected', 'blank', 'failed'"
)


def _page_checks() -> None:
    """Recreate the page checks after a type change, so their definitions read as when created."""
    for name in ("status", "reason"):
        op.drop_constraint(op.f(f"ck_pipeline_pages_{name}"), "pipeline_pages", type_="check")
    op.create_check_constraint(
        op.f("ck_pipeline_pages_status"), "pipeline_pages", f"status IN ({_PAGE_STATES})"
    )
    op.create_check_constraint(
        op.f("ck_pipeline_pages_reason"),
        "pipeline_pages",
        "status NOT IN ('rejected', 'failed') OR reason IS NOT NULL",
    )


def upgrade() -> None:
    op.add_column(
        "review_fields", sa.Column("round", sa.SmallInteger(), server_default="1", nullable=False)
    )
    op.add_column(
        "review_tasks", sa.Column("round", sa.SmallInteger(), server_default="1", nullable=False)
    )
    op.drop_constraint(op.f("uq_review_tasks_document_id"), "review_tasks", type_="unique")
    op.create_unique_constraint(
        op.f("uq_review_tasks_document_id"),
        "review_tasks",
        ["document_id", "field_name", "round", "kind", "slot"],
    )
    for name in ("status", "reason"):
        op.drop_constraint(op.f(f"ck_review_documents_{name}"), "review_documents", type_="check")
    op.create_check_constraint(
        op.f("ck_review_documents_status"),
        "review_documents",
        "status IN ('in_review', 'exception', 'done', 'rejected')",
    )
    op.create_check_constraint(
        op.f("ck_review_documents_reason"),
        "review_documents",
        "(status IN ('exception', 'rejected')) = (reason IS NOT NULL)",
    )
    op.execute("GRANT UPDATE (round) ON review_fields TO ocricr_app")
    op.alter_column(
        "pipeline_pages",
        "status",
        type_=sa.String(32),
        existing_type=sa.String(16),
        existing_nullable=False,
        existing_server_default=sa.text("'decoded'::character varying"),
    )
    _page_checks()


def downgrade() -> None:
    # Pages waiting for classification don't fit the old column: they become unidentified,
    # keeping their reason, so a supervisor still finds them.
    op.execute("ALTER TABLE pipeline_pages NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE pipeline_pages SET status = 'unidentified' WHERE status = 'needs_classification'"
    )
    op.execute("ALTER TABLE pipeline_pages FORCE ROW LEVEL SECURITY")
    op.alter_column(
        "pipeline_pages",
        "status",
        type_=sa.String(16),
        existing_type=sa.String(32),
        existing_nullable=False,
        existing_server_default=sa.text("'decoded'::character varying"),
    )
    _page_checks()
    op.execute("REVOKE UPDATE (round) ON review_fields FROM ocricr_app")
    # Rejected documents become exceptions again (their reason is kept); later rounds go.
    # Forced row-level security hides every row from the owner too: lift it for these two.
    for table in ("review_documents", "review_tasks"):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute("UPDATE review_documents SET status = 'exception' WHERE status = 'rejected'")
    op.execute("DELETE FROM review_tasks WHERE round > 1")
    for table in ("review_documents", "review_tasks"):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for name in ("status", "reason"):
        op.drop_constraint(op.f(f"ck_review_documents_{name}"), "review_documents", type_="check")
    op.create_check_constraint(
        op.f("ck_review_documents_status"),
        "review_documents",
        "status IN ('in_review', 'exception', 'done')",
    )
    op.create_check_constraint(
        op.f("ck_review_documents_reason"),
        "review_documents",
        "(status = 'exception') = (reason IS NOT NULL)",
    )
    op.drop_constraint(op.f("uq_review_tasks_document_id"), "review_tasks", type_="unique")
    op.create_unique_constraint(
        op.f("uq_review_tasks_document_id"),
        "review_tasks",
        ["document_id", "field_name", "kind", "slot"],
    )
    op.drop_column("review_tasks", "round")
    op.drop_column("review_fields", "round")
