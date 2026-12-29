"""Tables owned by ``ocricr.ingestion`` (ADR 0020 conventions; Phase 1 plan §5.4, §7)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    String,
    Table,
    func,
    text,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import BatchId, SourceId, TenantId, UploadId

ingestion_batches = Table(
    "ingestion_batches",
    metadata,
    Column("id", TypedId(BatchId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("channel", String(16), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("status", String(16), nullable=False, server_default="submitted"),
    Column("form_hint", String(64)),
    Column("submitted_at", DateTime(timezone=True)),
    Column("source_id", TypedId(SourceId)),  # the watched-folder source it came from
    CheckConstraint("channel IN ('upload', 'api', 'watched_folder')", name="channel"),
    CheckConstraint("status IN ('open', 'submitted')", name="status"),
    Index("ix_ingestion_batches_owner", "tenant_id", "created_by", "created_at", "id"),
    comment="A set of files received together (Phase 1 plan 5.4).",
)

ingestion_uploads = Table(
    "ingestion_uploads",
    metadata,
    Column("id", TypedId(UploadId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("batch_id", TypedId(BatchId), nullable=False),
    Column("object_key", String(512)),
    Column("size", BigInteger, nullable=False),
    Column("sha256", String(64)),
    Column("kind", String(8)),
    Column("status", String(16), nullable=False),
    Column("reason", String(128)),
    Column("page_count", Integer),
    Column("original_name", LargeBinary),
    # Watched folder: the token in the file's name while it is in processing/ (ADR 0039).
    Column("source_ref", String(32)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(
        "status IN ('received', 'accepted', 'decoded', 'rejected', 'failed')", name="status"
    ),
    CheckConstraint("kind IN ('png', 'jpeg', 'tiff', 'pdf')", name="kind"),
    CheckConstraint("status NOT IN ('rejected', 'failed') OR reason IS NOT NULL", name="reason"),
    CheckConstraint(
        "status = 'rejected' OR (object_key IS NOT NULL AND sha256 IS NOT NULL)", name="stored"
    ),
    Index("ix_ingestion_uploads_batch", "batch_id", "created_at"),
    Index("ix_ingestion_uploads_tenant_status", "tenant_id", "status", "updated_at"),
    Index(
        "ix_ingestion_uploads_source_ref",
        "tenant_id",
        "source_ref",
        unique=True,
        postgresql_where=text("source_ref IS NOT NULL"),
    ),
    comment=(
        "Received files. original_name is sealed with ValueCipher (ADR 0021); rejected and failed "
        "uploads carry a reason (no silent failures)."
    ),
)
