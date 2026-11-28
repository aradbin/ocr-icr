"""Review tasks, fields, documents and actions (Phase 1 step 15a-2, ADR 0030).

``review_actions`` is partitioned by month from 2026-01 to 2028-10, like the other append-only
tables (ADR 0028); ``ocricr-admin partitions`` adds more.

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_FIRST, _LAST = (2026, 1), (2028, 10)
_FIELD_STATES = "'needs_review', 'reviewed', 'double_reviewed', 'final'"


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def _months() -> list[tuple[int, int]]:
    year, month = _FIRST
    out = []
    while (year, month) <= _LAST:
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def upgrade() -> None:
    op.create_table(
        "review_documents",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("form_id", sa.String(64), nullable=False),
        sa.Column("form_version", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("warnings", sa.ARRAY(sa.String(64)), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('in_review', 'exception', 'done')", name=op.f("ck_review_documents_status")
        ),
        sa.CheckConstraint(
            "(status = 'exception') = (reason IS NOT NULL)", name=op.f("ck_review_documents_reason")
        ),
        sa.PrimaryKeyConstraint("document_id", name=op.f("pk_review_documents")),
        comment=(
            "A document under review: in_review, done, or in the supervisor exception queue with "
            "a reason; failed cross-field rules as warnings (ADR 0030)."
        ),
    )
    op.create_index(
        "ix_review_documents_status", "review_documents", ["tenant_id", "status", "updated_at"]
    )

    op.create_table(
        "review_fields",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("keys_needed", sa.SmallInteger(), nullable=False),
        sa.Column("qa_sample", sa.Boolean(), nullable=False),
        sa.Column("final_written", sa.LargeBinary(), nullable=True),
        sa.Column("final_normalized", sa.LargeBinary(), nullable=True),
        sa.Column("final_mark", sa.String(16), nullable=True),
        sa.Column("produced_by", sa.String(64), nullable=True),
        sa.Column("warnings", sa.ARRAY(sa.String(64)), server_default="{}", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"state IN ({_FIELD_STATES})", name=op.f("ck_review_fields_state")),
        sa.CheckConstraint("keys_needed IN (1, 2)", name=op.f("ck_review_fields_keys_needed")),
        sa.CheckConstraint(
            "final_mark IN ('illegible', 'empty')", name=op.f("ck_review_fields_final_mark")
        ),
        sa.CheckConstraint(
            "(state = 'final') = (produced_by IS NOT NULL)"
            " AND (state <> 'final' OR (final_mark IS NULL) = (final_written IS NOT NULL))",
            name=op.f("ck_review_fields_final"),
        ),
        sa.PrimaryKeyConstraint("document_id", "field_name", name=op.f("pk_review_fields")),
        comment=(
            "Each field's review state and final value (sealed), with who produced it (ADR 0030)."
        ),
    )

    op.create_table(
        "review_tasks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("field_type", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("slot", sa.SmallInteger(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("holder", sa.Uuid(), nullable=True),
        sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("served_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("skipped_by", sa.ARRAY(sa.Uuid()), server_default="{}", nullable=False),
        sa.Column("done_by", sa.Uuid(), nullable=True),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('key', 'adjudicate')", name=op.f("ck_review_tasks_kind")),
        sa.CheckConstraint("(kind = 'key') = (slot IN (1, 2))", name=op.f("ck_review_tasks_slot")),
        sa.CheckConstraint(
            "state IN ('open', 'leased', 'done', 'cancelled')", name=op.f("ck_review_tasks_state")
        ),
        sa.CheckConstraint(
            "(state = 'leased') = (holder IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name=op.f("ck_review_tasks_lease"),
        ),
        sa.CheckConstraint(
            "(state = 'done') = (done_by IS NOT NULL AND done_at IS NOT NULL)",
            name=op.f("ck_review_tasks_done"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_tasks")),
        sa.UniqueConstraint(
            "document_id", "field_name", "kind", "slot", name=op.f("uq_review_tasks_document_id")
        ),
        comment=(
            "Review work: one key task per blind slot, and an adjudication task on a mismatch; "
            "leased to one person at a time (ADR 0030)."
        ),
    )
    op.create_index(
        "ix_review_tasks_claimable",
        "review_tasks",
        ["tenant_id", "kind", "priority", "field_type", "created_at"],
        postgresql_where=sa.text("state IN ('open', 'leased')"),
    )
    op.create_index(
        "ix_review_tasks_holder",
        "review_tasks",
        ["holder"],
        postgresql_where=sa.text("state = 'leased'"),
    )
    op.create_index("ix_review_tasks_document", "review_tasks", ["document_id"])

    op.create_table(
        "review_actions",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("field_name", sa.String(64), nullable=False),
        sa.Column("actor", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("written", sa.LargeBinary(), nullable=True),
        sa.Column("normalized", sa.LargeBinary(), nullable=True),
        sa.Column("mark", sa.String(16), nullable=True),
        sa.Column(
            "warnings_confirmed", sa.ARRAY(sa.String(64)), server_default="{}", nullable=False
        ),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("served_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('key', 'mark', 'adjudicate', 'skip', 'wrong_crop')",
            name=op.f("ck_review_actions_action"),
        ),
        sa.CheckConstraint("mark IN ('illegible', 'empty')", name=op.f("ck_review_actions_mark")),
        sa.CheckConstraint("duration_ms >= 0", name=op.f("ck_review_actions_duration")),
        sa.PrimaryKeyConstraint("id", "at", name=op.f("pk_review_actions")),
        postgresql_partition_by="RANGE (at)",
        comment=(
            "Every review action, append-only and partitioned by month: who, what, the value "
            "(sealed), the warnings confirmed, handling time (ADR 0030)."
        ),
    )
    op.create_index("ix_review_actions_task", "review_actions", ["task_id", "id"])
    op.create_index("ix_review_actions_actor", "review_actions", ["tenant_id", "actor", "at"])

    for table in ("review_documents", "review_fields", "review_tasks", "review_actions"):
        _isolate(table)
    for year, month in _months():
        end = (year + 1, 1) if month == 12 else (year, month + 1)
        name = f"review_actions_y{year}m{month:02d}"
        op.execute(
            f"CREATE TABLE {name} PARTITION OF review_actions FOR VALUES "
            f"FROM ('{year}-{month:02d}-01 00:00:00+00') "
            f"TO ('{end[0]}-{end[1]:02d}-01 00:00:00+00')"
        )
        _isolate(name)

    op.execute(
        "GRANT SELECT, INSERT ON review_documents, review_fields, review_tasks TO ocricr_app"
    )
    op.execute(
        "GRANT UPDATE (status, reason, warnings, updated_at) ON review_documents TO ocricr_app"
    )
    op.execute(
        "GRANT UPDATE (state, final_written, final_normalized, final_mark, produced_by, warnings, "
        "updated_at) ON review_fields TO ocricr_app"
    )
    op.execute(
        "GRANT UPDATE (state, priority, holder, leased_at, served_at, lease_expires_at, "
        "skipped_by, done_by, done_at) ON review_tasks TO ocricr_app"
    )
    # Actions are history: insert-only for the application.
    op.execute("GRANT SELECT, INSERT ON review_actions TO ocricr_app")


def downgrade() -> None:
    op.drop_table("review_actions")  # with its partitions
    op.drop_table("review_tasks")
    op.drop_table("review_fields")
    op.drop_table("review_documents")
