"""Delivery receipts of a document, for supervisors and disputes (Phase 1 plan §5.15; T43).

Metadata only: the destination, the payload's SHA-256 and size, the target (a file name), the
receiver's status, the reason of a failure, and the times. Never content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, select

from ocricr.core.ids import DeliveryId, DestinationId, DocumentId
from ocricr.export.tables import export_deliveries


@dataclass(frozen=True, slots=True)
class DeliveryView:
    delivery_id: DeliveryId
    destination_id: DestinationId
    generation: str
    required: bool
    status: str
    attempts: int
    format: str | None
    payload_sha256: str | None
    payload_bytes: int | None
    target: str | None
    response_status: int | None
    reason: str | None
    created_at: datetime
    updated_at: datetime
    delivered_at: datetime | None


def deliveries(conn: Connection, document_id: DocumentId) -> list[DeliveryView]:
    """Oldest first. Run in the tenant's transaction."""
    rows = conn.execute(
        select(export_deliveries)
        .where(export_deliveries.c.document_id == document_id)
        .order_by(export_deliveries.c.created_at, export_deliveries.c.id)
    ).all()
    return [
        DeliveryView(
            r.id,
            r.destination_id,
            r.generation,
            r.required,
            r.status,
            r.attempts,
            r.format,
            r.payload_sha256,
            r.payload_bytes,
            r.target,
            r.response_status,
            r.reason,
            r.created_at,
            r.updated_at,
            r.delivered_at,
        )
        for r in rows
    ]
