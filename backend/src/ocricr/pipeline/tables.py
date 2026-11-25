"""Tables owned by ``ocricr.pipeline`` (ADR 0020 conventions; ADR 0034)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Identity,
    Index,
    SmallInteger,
    String,
    Table,
    func,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import BatchId, DocumentId, JobId, TenantId

_STATES = (
    "'received', 'preprocessed', 'classified', 'extracted', 'in_review', 'verified', 'exported', "
    "'rejected', 'failed'"
)

pipeline_documents = Table(
    "pipeline_documents",
    metadata,
    Column("id", TypedId(DocumentId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("batch_id", TypedId(BatchId)),
    Column("state", String(16), nullable=False),
    Column("reason", String(128)),
    Column("form_id", String(64)),
    Column("form_version", String(32)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"state IN ({_STATES})", name="state"),
    Index("ix_pipeline_documents_tenant_state", "tenant_id", "state", "updated_at"),
    comment="Documents and their lifecycle state (BUILD_PLAN 2.5). No personal data.",
)

pipeline_document_events = Table(
    "pipeline_document_events",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("from_state", String(16)),
    Column("to_state", String(16), nullable=False),
    Column("reason", String(128)),
    Column("actor", String(128), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Index("ix_pipeline_document_events_document", "document_id", "id"),
    comment="Every document state transition, in order (BUILD_PLAN 2.5).",
)

pipeline_stage_runs = Table(
    "pipeline_stage_runs",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("job_id", TypedId(JobId)),
    Column("stage", String(64), nullable=False),
    Column("component", String(64), nullable=False),
    Column("component_version", String(64), nullable=False),
    Column("attempt", SmallInteger, nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("outcome IN ('succeeded', 'retry', 'dead')", name="outcome"),
    CheckConstraint("finished_at >= started_at", name="timing"),
    Index("ix_pipeline_stage_runs_document", "document_id", "id"),
    comment="Timing of every stage run per document (StageRun in results; BUILD_PLAN 6.2).",
)
