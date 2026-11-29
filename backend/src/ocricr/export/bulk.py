"""Bulk export of past documents, through maker-checker (Phase 1 plan §5.15; ADR 0032; T42).

A supervisor (``export.request``) proposes to send the documents verified in a time window to
one active destination; another supervisor approves after a recent sign-in. On approval one
delivery per document is recorded (generation ``bulk:<change id>``) and one export job per
document is queued, in the same transaction. Every delivery is audited like any other.

- At most ``MAX_DOCUMENTS`` documents and ``MAX_WINDOW`` per request: a larger export is several
  requests, each seen by two people.
- Documents still ``verified`` (never delivered, e.g. verified while no destination existed) are
  included; ``exported`` ones only if the request says so (a re-send).
- The request goes stale if the destination or the set of documents changed before approval.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any, Final, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Connection
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.admin.api import ChangeError, DestinationRegistry, DestinationView
from ocricr.core.clock import Clock
from ocricr.core.ids import ChangeRequestId, DeliveryId, DestinationId, DocumentId
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import require_tenant
from ocricr.export.tables import export_deliveries
from ocricr.pipeline.api import TransactionalQueue, export_job, verified_between

MAX_DOCUMENTS: Final = 10_000
MAX_WINDOW: Final = timedelta(days=366)
KIND: Final = "bulk_export"


def generation(change_id: ChangeRequestId) -> str:
    return f"bulk:{change_id}"


class BulkExportPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    destination_id: str = Field(pattern=r"^dst_[0-9a-f]{32}$")
    verified_after: AwareDatetime
    """Documents verified at or after this time..."""
    verified_before: AwareDatetime
    """...and before this one."""
    include_exported: bool = False
    """Also send documents already exported (a re-send)."""

    @model_validator(mode="after")
    def _window(self) -> Self:
        if self.verified_before <= self.verified_after:
            raise ValueError("verified_before must be after verified_after")
        if self.verified_before - self.verified_after > MAX_WINDOW:
            raise ValueError("the window may span at most 366 days")
        return self


def _payload(payload: BaseModel) -> BulkExportPayload:
    if not isinstance(payload, BulkExportPayload):
        raise ChangeError(422, "payload_invalid")
    return payload


class BulkExportChange:
    name: str = KIND
    payload_model: type[BaseModel] = BulkExportPayload
    propose_permission: Permission = Permission.EXPORT_REQUEST
    approve_permission: Permission = Permission.EXPORT_REQUEST

    def __init__(self, queue: TransactionalQueue, clock: Clock) -> None:
        self.queue, self.clock = queue, clock

    def _scope(
        self, conn: Connection, payload: BaseModel
    ) -> tuple[DestinationView, list[DocumentId]]:
        p = _payload(payload)
        destination = DestinationRegistry.get(conn, DestinationId.parse(p.destination_id))
        if destination is None or destination.status != "active":
            raise ChangeError(422, "destination_not_active")
        documents = verified_between(
            conn,
            p.verified_after,
            p.verified_before,
            form_id=destination.form_id,
            include_exported=p.include_exported,
            limit=MAX_DOCUMENTS + 1,
        )
        if not documents:
            raise ChangeError(422, "nothing_to_export")
        if len(documents) > MAX_DOCUMENTS:
            raise ChangeError(422, "bulk_export_too_large")
        return destination, documents

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        try:
            destination, documents = self._scope(conn, payload)
        except ChangeError as exc:
            return hashlib.sha256(exc.code.encode()).hexdigest()
        state = "\t".join(
            str(v)
            for v in (
                destination.destination_id,
                destination.kind,
                destination.format,
                destination.form_id,
                destination.url,
                destination.folder,
                destination.updated_at.isoformat(),
            )
        )
        text = state + "\n" + "\n".join(str(d) for d in documents)
        return hashlib.sha256(text.encode()).hexdigest()

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        p = _payload(payload)
        destination, documents = self._scope(conn, payload)
        return {
            "bulk_export": {
                "destination_id": p.destination_id,
                "destination": destination.name,
                "documents": len(documents),
                "verified_after": p.verified_after.isoformat(),
                "verified_before": p.verified_before.isoformat(),
                "include_exported": p.include_exported,
            }
        }

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        destination, documents = self._scope(conn, payload)
        tenant = require_tenant()
        conn.execute(
            pg_insert(export_deliveries)
            .values(
                [
                    {
                        "id": DeliveryId.new(self.clock),
                        "tenant_id": tenant,
                        "document_id": d,
                        "destination_id": destination.destination_id,
                        "generation": generation(change_id),
                        "required": destination.required,
                        "status": "pending",
                        "created_at": now,
                        "updated_at": now,
                    }
                    for d in documents
                ]
            )
            .on_conflict_do_nothing(index_elements=["document_id", "destination_id", "generation"])
        )
        for d in documents:
            self.queue.enqueue(export_job(tenant, d, bulk=change_id), conn=conn)
