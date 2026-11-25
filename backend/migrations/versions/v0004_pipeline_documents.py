"""Document lifecycle tables; dead-letter routing on the job queue (ADR 0034).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_STATES = (
    "'received', 'preprocessed', 'classified', 'extracted', 'in_review', 'verified', 'exported', "
    "'rejected', 'failed'"
)
_TABLES = ("pipeline_documents", "pipeline_document_events", "pipeline_stage_runs")


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def upgrade() -> None:
    op.add_column("core_jobs", sa.Column("routed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_core_jobs_unrouted",
        "core_jobs",
        ["kind", "enqueued_at"],
        postgresql_where=sa.text("state = 'dead' AND routed_at IS NULL"),
    )

    op.create_table(
        "pipeline_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(128), nullable=True),
        sa.Column("form_id", sa.String(64), nullable=True),
        sa.Column("form_version", sa.String(32), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(f"state IN ({_STATES})", name=op.f("ck_pipeline_documents_state")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_documents")),
        comment="Documents and their lifecycle state (BUILD_PLAN 2.5). No personal data.",
    )
    op.create_index(
        "ix_pipeline_documents_tenant_state",
        "pipeline_documents",
        ["tenant_id", "state", "updated_at"],
    )

    op.create_table(
        "pipeline_document_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("from_state", sa.String(16), nullable=True),
        sa.Column("to_state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(128), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_document_events")),
        comment="Every document state transition, in order (BUILD_PLAN 2.5).",
    )
    op.create_index(
        "ix_pipeline_document_events_document",
        "pipeline_document_events",
        ["document_id", "id"],
    )

    op.create_table(
        "pipeline_stage_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("component", sa.String(64), nullable=False),
        sa.Column("component_version", sa.String(64), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'retry', 'dead')", name=op.f("ck_pipeline_stage_runs_outcome")
        ),
        sa.CheckConstraint("finished_at >= started_at", name=op.f("ck_pipeline_stage_runs_timing")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_stage_runs")),
        comment="Timing of every stage run per document (StageRun in results; BUILD_PLAN 6.2).",
    )
    op.create_index("ix_pipeline_stage_runs_document", "pipeline_stage_runs", ["document_id", "id"])

    for table in _TABLES:
        _isolate(table)
    op.execute("GRANT SELECT, INSERT, UPDATE ON pipeline_documents TO ocricr_app")
    # Events and stage runs are history: insert-only for the application.
    op.execute("GRANT SELECT, INSERT ON pipeline_document_events TO ocricr_app")
    op.execute("GRANT SELECT, INSERT ON pipeline_stage_runs TO ocricr_app")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table)
    op.drop_index("ix_core_jobs_unrouted", table_name="core_jobs")
    op.drop_column("core_jobs", "routed_at")
