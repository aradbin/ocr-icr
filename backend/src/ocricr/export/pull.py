"""The pull API: the bank's system fetches verified results (Phase 1 plan §5.15; ADR 0032).

A **pull destination**, approved through maker-checker like any destination, names one API
client. That client then holds ``export.pull`` (checked at each authentication), and:

- ``feed`` lists its deliveries still waiting, oldest first (keyset pagination): the documents
  verified for it and not fetched yet;
- ``fetch`` returns one document's result in the destination's format and stores the receipt in
  the same transaction: the payload's SHA-256 and size, the target ``api_client:<id>``, status
  200, the time, and an audit event with the client as actor. A document becomes ``exported``
  once every required destination has it, as for pushed deliveries.

A fetch can be repeated (a lost response): it is served again and recorded again. A client only
ever sees documents planned for its own pull destinations; anything else is 404.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final

from pydantic import ValidationError
from sqlalchemy import Engine, select, update

from ocricr.admin.api import DestinationRegistry
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.db import keyset_after, tenant_transaction
from ocricr.core.ids import ApiClientId, DeliveryId, DocumentId, TenantId
from ocricr.core.log import get_logger
from ocricr.core.safe import Count, SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.tenancy import tenant_scope
from ocricr.export.deliver import Results, all_required_delivered, mark_exported, render
from ocricr.export.formats import FormatError
from ocricr.export.interface import Payload
from ocricr.export.tables import export_deliveries
from ocricr.pipeline.api import DocumentLifecycle, DocumentNotFoundError

log = get_logger(__name__)

ACTOR: Final = SafeStr("export.pull")
_SERVABLE: Final = frozenset({DocumentState.VERIFIED, DocumentState.EXPORTED})


class PullError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


@dataclass(frozen=True, slots=True)
class FeedItem:
    delivery_id: DeliveryId
    document_id: DocumentId
    form_id: str | None
    form_version: str | None
    format: str
    queued_at: datetime


class PullService:
    def __init__(
        self,
        engine: Engine,
        results: Results,
        lifecycle: DocumentLifecycle,
        clock: Clock,
        audit: AuditLog,
    ) -> None:
        self.engine, self.results, self.lifecycle = engine, results, lifecycle
        self.clock, self.audit = clock, audit

    def feed(
        self,
        tenant: TenantId,
        client: ApiClientId,
        after: tuple[datetime, DeliveryId] | None,
        limit: int,
    ) -> list[FeedItem]:
        """Up to ``limit`` deliveries waiting for ``client``, oldest first."""
        d = export_deliveries
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            pulls = {v.destination_id: v for v in DestinationRegistry.pulls(conn, client)}
            if not pulls:
                return []
            query = select(d).where(d.c.destination_id.in_(list(pulls)), d.c.status == "pending")
            if after is not None:
                query = query.where(keyset_after(d.c.created_at, d.c.id, after))
            rows = conn.execute(query.order_by(d.c.created_at, d.c.id).limit(limit)).all()
            items = []
            for r in rows:
                doc = self.lifecycle.get(conn, r.document_id)
                items.append(
                    FeedItem(
                        r.id,
                        r.document_id,
                        None if doc.form_id is None else str(doc.form_id),
                        None if doc.form_version is None else str(doc.form_version),
                        pulls[r.destination_id].format,
                        r.created_at,
                    )
                )
        return items

    def fetch(
        self, tenant: TenantId, client: ApiClientId, document_id: DocumentId
    ) -> tuple[Payload, DeliveryId]:
        """The document's result for ``client``, with its receipt stored. Raises ``PullError``."""
        d = export_deliveries
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            pulls = {v.destination_id: v for v in DestinationRegistry.pulls(conn, client)}
            rows = (
                conn.execute(
                    select(d)
                    .where(
                        d.c.document_id == document_id,
                        d.c.destination_id.in_(list(pulls)),
                        d.c.status.in_(["pending", "delivered"]),
                    )
                    .order_by(d.c.created_at, d.c.id)
                    .with_for_update()
                ).all()
                if pulls
                else []
            )
            if not rows:
                raise PullError(404, "not_found")
            pending = [r for r in rows if r.status == "pending"]
            row = pending[0] if pending else rows[-1]
            destination = pulls[row.destination_id]
            try:
                state = self.lifecycle.get(conn, document_id).state
            except DocumentNotFoundError:
                raise PullError(404, "not_found") from None
            if state not in _SERVABLE:
                raise PullError(409, "document_not_ready")
            try:
                result, definition = self.results.build(conn, tenant, document_id, row.created_at)
                payload = render(result, definition, destination)
            except ValidationError:
                log.error("export.result_invalid", document_id=document_id)
                raise PullError(500, "result_invalid") from None
            except FormatError as exc:
                raise PullError(409, exc.code) from None
            conn.execute(
                update(d)
                .where(d.c.id == row.id)
                .values(
                    status="delivered",
                    attempts=d.c.attempts + 1,
                    format=destination.format,
                    payload_sha256=payload.sha256,
                    payload_bytes=len(payload.body),
                    target=f"api_client:{client}",
                    response_status=200,
                    reason=None,
                    updated_at=now,
                    delivered_at=now,
                )
            )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.EXPORT_DELIVERED,
                    ActorKind.API_CLIENT,
                    actor=client,
                    targets={
                        "delivery": row.id,
                        "destination": destination.destination_id,
                        "document": document_id,
                    },
                ),
            )
            if all_required_delivered(conn, self.lifecycle, document_id):
                mark_exported(conn, self.lifecycle, document_id, ACTOR)
        log.info(
            "export.pulled",
            delivery_id=row.id,
            destination_id=destination.destination_id,
            bytes=Count(len(payload.body)),
        )
        return payload, row.id
