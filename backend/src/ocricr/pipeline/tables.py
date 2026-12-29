"""Tables owned by ``ocricr.pipeline`` (ADR 0020 conventions; ADR 0034)."""

from __future__ import annotations

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Identity,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    UniqueConstraint,
    func,
    text,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import BatchId, DocumentId, JobId, PageId, TenantId, UploadId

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
    Column("number", BigInteger, nullable=False),  # what people call it: 1, 2, ... per tenant
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"state IN ({_STATES})", name="state"),
    UniqueConstraint("tenant_id", "number"),
    Index("ix_pipeline_documents_tenant_state", "tenant_id", "state", "updated_at"),
    comment="Documents and their lifecycle state (BUILD_PLAN 2.5). No personal data.",
)

pipeline_document_numbers = Table(
    "pipeline_document_numbers",
    metadata,
    Column("tenant_id", TypedId(TenantId), primary_key=True),
    Column("last", BigInteger, nullable=False),
    comment="The last document number given out per tenant (ADR 0047).",
)

pipeline_document_events = Table(
    "pipeline_document_events",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("from_state", String(16)),
    Column("to_state", String(16), nullable=False),
    Column("reason", String(128)),
    Column("actor", String(128), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("id", "at"),
    Index("ix_pipeline_document_events_document", "document_id", "id"),
    postgresql_partition_by="RANGE (at)",
    comment="Every document state transition, in order (BUILD_PLAN 2.5).",
)

pipeline_stage_runs = Table(
    "pipeline_stage_runs",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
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
    PrimaryKeyConstraint("id", "started_at"),
    Index("ix_pipeline_stage_runs_document", "document_id", "id"),
    postgresql_partition_by="RANGE (started_at)",
    comment="Timing of every stage run per document (StageRun in results; BUILD_PLAN 6.2).",
)

_PAGE_STATES = (
    "'decoded', 'checked', 'preprocessed', 'identified', 'unidentified', 'needs_classification', "
    "'registered', 'alignment_failed', 'rejected', 'blank', 'failed'"
)

PENDING_PAGE_STATES = ("decoded", "checked", "preprocessed", "identified", "needs_classification")
"""Pages still on their way to a document or a final status (the pending-pages quota)."""
_PENDING_PAGES = ", ".join(f"'{s}'" for s in PENDING_PAGE_STATES)

pipeline_pages = Table(
    "pipeline_pages",
    metadata,
    Column("id", TypedId(PageId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("upload_id", TypedId(UploadId), nullable=False),
    Column("source_index", Integer, nullable=False),
    Column("image_key", String(512), nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("width", Integer, nullable=False),
    Column("height", Integer, nullable=False),
    Column("mode", String(4), nullable=False),
    Column("source_bits", SmallInteger, nullable=False),
    Column("dpi_x", Float),
    Column("dpi_y", Float),
    Column("document_id", TypedId(DocumentId)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("status", String(32), nullable=False, server_default="decoded"),
    Column("reason", String(128)),
    Column("qa_warnings", ARRAY(String(32))),
    Column("skew_degrees", Float),
    Column("blur_score", Float),
    Column("ink_ratio", Float),
    Column("normalized_key", String(512)),
    Column("form_id", String(64)),
    Column("form_version", String(32)),
    Column("form_page", Integer),
    Column("identify_method", String(16)),
    Column("identify_score", Float),
    Column("role", String(16)),
    Column("homography", ARRAY(Float)),
    Column("alignment_method", String(16)),
    Column("alignment_agreement", Float),
    Column("alignment_residual_mm", Float),
    Column("marks_found", Integer),
    Column("measured_dpi", Float),
    UniqueConstraint("upload_id", "source_index"),
    CheckConstraint(f"status IN ({_PAGE_STATES})", name="status"),
    CheckConstraint("role IN ('form_page', 'attachment')", name="role"),
    CheckConstraint(
        "status <> 'identified' OR (form_id IS NOT NULL AND form_page IS NOT NULL)",
        name="identified",
    ),
    CheckConstraint("status NOT IN ('rejected', 'failed') OR reason IS NOT NULL", name="reason"),
    CheckConstraint("mode IN ('L', 'RGB')", name="mode"),
    CheckConstraint("source_bits IN (1, 8, 16)", name="source_bits"),
    CheckConstraint("width > 0 AND height > 0", name="size"),
    Index(
        "ix_pipeline_pages_pending",
        "tenant_id",
        postgresql_where=text(f"status IN ({_PENDING_PAGES})"),
    ),
    comment="Decoded pages, one per page of an upload (images are encrypted objects).",
)


pipeline_field_crops = Table(
    "pipeline_field_crops",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("field_name", String(64), nullable=False),
    Column("page_id", TypedId(PageId), nullable=False),
    Column("crop_key", String(512), nullable=False),
    Column("crop_dpi", Float, nullable=False),
    Column("margin_mm", Float, nullable=False),
    Column("quad", ARRAY(Float), nullable=False),
    Column("shift_x_mm", Float, nullable=False),
    Column("shift_y_mm", Float, nullable=False),
    Column("outside_scan", Boolean, nullable=False),
    Column("recognizer", String(64)),
    Column("recognizer_version", String(64)),
    Column("calibrated", Boolean),
    Column("confidence", Float),
    Column("candidates", LargeBinary),
    Column("created_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("document_id", "field_name"),
    CheckConstraint("cardinality(quad) = 8", name="quad"),
    CheckConstraint(
        "(recognizer IS NULL) = (candidates IS NULL) "
        "AND (recognizer IS NULL) = (confidence IS NULL)",
        name="recognition",
    ),
    comment=(
        "One crop per field of a document: encrypted image object, its quad in page pixels "
        "(FieldLocation) and the recognizer's candidates, sealed with ValueCipher (ADR 0036)."
    ),
)


pipeline_card_values = Table(
    "pipeline_card_values",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("field_name", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("source", String(16)),
    Column("card_id", String(64)),
    Column("card_version", String(32)),
    Column("page_id", TypedId(PageId)),
    Column("crop_key", String(512)),
    Column("confidence", Float),
    Column("reading", LargeBinary),
    Column("created_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("document_id", "field_name"),
    CheckConstraint(
        "state IN ('read', 'conflict', 'unreadable', 'unmatched', 'not_found')", name="state"
    ),
    CheckConstraint("source IN ('print', 'barcode', 'both')", name="source"),
    CheckConstraint(
        "(state = 'read') = (reading IS NOT NULL) AND (state = 'read') = (source IS NOT NULL)",
        name="reading",
    ),
    CheckConstraint("(page_id IS NULL) = (crop_key IS NULL)", name="crop"),
    comment=(
        "What an identity card copied behind the form says about a form field, sealed with "
        "ValueCipher, or why nothing is known."
    ),
)
