"""Tables owned by ``ocricr.export`` (ADR 0020 conventions; Phase 1 plan §7; ADR 0032)."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    SmallInteger,
    String,
    Table,
    UniqueConstraint,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import DeliveryId, DestinationId, DocumentId, DownloadId, TenantId, UserId

DELIVERY_STATES = ("pending", "delivered", "failed", "cancelled")

export_deliveries = Table(
    "export_deliveries",
    metadata,
    Column("id", TypedId(DeliveryId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("destination_id", TypedId(DestinationId), nullable=False),
    Column("generation", String(64), nullable=False),
    Column("required", Boolean, nullable=False),
    Column("status", String(16), nullable=False),
    Column("attempts", SmallInteger, nullable=False, server_default="0"),
    Column("format", String(8)),
    Column("payload_sha256", String(64)),
    Column("payload_bytes", BigInteger),
    Column("target", String(255)),
    Column("response_status", SmallInteger),
    Column("reason", String(64)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("delivered_at", DateTime(timezone=True)),
    UniqueConstraint("document_id", "destination_id", "generation"),
    CheckConstraint("status IN ('pending', 'delivered', 'failed', 'cancelled')", name="status"),
    CheckConstraint(
        "(status = 'delivered') = (delivered_at IS NOT NULL)"
        " AND (status <> 'delivered' OR (payload_sha256 IS NOT NULL AND format IS NOT NULL))",
        name="receipt",
    ),
    CheckConstraint("status NOT IN ('failed', 'cancelled') OR reason IS NOT NULL", name="reason"),
    CheckConstraint("attempts >= 0", name="attempts"),
    Index("ix_export_deliveries_document", "document_id"),
    Index("ix_export_deliveries_status", "tenant_id", "status", "updated_at"),
    comment=(
        "One delivery of a document to a destination, and its receipt: the payload's SHA-256 "
        "and size, the target, the response status and the time (ADR 0032, T43). No content."
    ),
)

export_downloads = Table(
    "export_downloads",
    metadata,
    Column("id", TypedId(DownloadId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("user_id", TypedId(UserId), nullable=False),
    Column("format", String(8), nullable=False),
    Column("payload_sha256", String(64), nullable=False),
    Column("payload_bytes", BigInteger, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    CheckConstraint("format IN ('csv', 'json')", name="format"),
    Index("ix_export_downloads_document", "document_id", "at"),
    comment=(
        "One finished form downloaded by a person: who, when, the format, and the file's "
        "SHA-256 and size (ADR 0049, T43). No content."
    ),
)
