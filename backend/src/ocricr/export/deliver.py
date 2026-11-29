"""``export.deliver``: a verified document to its destinations (Phase 1 plan §5.15; ADR 0032).

Queued in the transaction that makes a document ``verified``. One job per document:

1. **Plan.** One delivery per active destination of the document's form, recorded once per
   generation (``verified``): a retried job finds the same deliveries. Deliveries whose
   destination was disabled meanwhile are cancelled.
2. **Deliver.** The result is assembled once and rendered per format. Each delivery not yet made
   goes to its exporter; its receipt (payload SHA-256 and size, target, response status, time)
   or its failure (constant reason) is stored with an audit event in its own transaction, so a
   later failure never loses an earlier receipt.
3. **Finish.** Once every required delivery is made, the document moves to ``exported``. With no
   required destination it stays ``verified``: nothing leaves the premises by default.

A failed delivery fails the job: retried with backoff if a retry can help, at most
``EXPORT_ATTEMPTS`` times. After that the document goes to ``failed`` with ``export_failed``,
into the supervisors' exception queue; their retry reruns this job, and deliveries already
made are not repeated.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from prometheus_client import CollectorRegistry, Counter
from pydantic import ValidationError
from sqlalchemy import Connection, Engine, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.admin.api import DestinationRegistry, DestinationView, signing_key
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType, Outcome
from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, DeliveryId, DocumentId, TenantId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import get_logger
from ocricr.core.safe import Count, SafeStr
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.schemas.result import DocumentResult, ExportRef, Provenance
from ocricr.core.tenancy import require_tenant
from ocricr.export.formats import FormatError, to_csv, to_json
from ocricr.export.interface import Delivery, DeliveryError, Exporter, Payload, Receipt
from ocricr.export.results import build_result
from ocricr.export.tables import export_deliveries
from ocricr.ingestion.api import batch_provenance
from ocricr.pipeline.api import (
    EXPORT_JOB,
    DocumentFailureRouting,
    DocumentLifecycle,
    PageRegistry,
    document_record,
)
from ocricr.review.api import Definitions, review_record

log = get_logger(__name__)

GENERATION: Final = "verified"
"""Deliveries planned when a document is verified (bulk exports get their own, step 17c)."""
ACTOR: Final = SafeStr("stage:export.deliver")
COMPONENT: Final = SafeStr("export")
COMPONENT_VERSION: Final = SafeStr("1.0.0")
EXPORT_FAILED: Final = SafeStr("export_failed")
_BULK_STATES: Final = frozenset({DocumentState.VERIFIED, DocumentState.EXPORTED})


class ExportMetrics:
    def __init__(self, registry: CollectorRegistry) -> None:
        self.deliveries = Counter(
            "ocricr_export_deliveries",
            "Delivery attempts, by destination kind and outcome (delivered, retry, failed).",
            ["kind", "outcome"],
            registry=registry,
        )


class Results:
    """Assembles a document's canonical result in the caller's tenant transaction."""

    def __init__(
        self,
        lifecycle: DocumentLifecycle,
        pages: PageRegistry,
        cipher: ValueCipher,
        definitions: Definitions,
    ) -> None:
        self.lifecycle, self.pages, self.cipher = lifecycle, pages, cipher
        self.definitions = definitions

    def build(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        exports_before: datetime | None = None,
    ) -> tuple[DocumentResult, FormDefinition | None]:
        """Raises ``DocumentNotFoundError``, and ``ValidationError`` if the tables disagree
        with the schema. ``exports`` lists deliveries made before ``exports_before`` (the
        planning time of the deliveries being made), so a retried delivery sends the same
        bytes."""
        record = document_record(conn, self.lifecycle, self.pages, document_id)
        doc = record.document
        definition = None
        if doc.form_id is not None and doc.form_version is not None:
            definition = self.definitions.definition(
                tenant, str(doc.form_id), str(doc.form_version)
            )
        review = review_record(conn, self.cipher, tenant, document_id)
        provenance = None
        if doc.batch_id is not None:
            found = batch_provenance(conn, doc.batch_id)
            if found is not None:
                channel, source = found
                provenance = Provenance(channel=channel.value, source_id=source)
        made = tuple(
            ExportRef(
                delivery_id=r.id,
                destination_id=r.destination_id,
                delivered_at=r.delivered_at,
                payload_sha256=r.payload_sha256,
            )
            for r in conn.execute(
                select(export_deliveries)
                .where(
                    export_deliveries.c.document_id == document_id,
                    export_deliveries.c.status == "delivered",
                    *(
                        [export_deliveries.c.delivered_at < exports_before]
                        if exports_before is not None
                        else []
                    ),
                )
                .order_by(export_deliveries.c.delivered_at, export_deliveries.c.id)
            ).all()
        )
        result = build_result(tenant, record, review, definition, provenance, made)
        return result, definition


@dataclass(frozen=True, slots=True)
class _Planned:
    delivery_id: DeliveryId
    destination: DestinationView
    required: bool
    status: str
    planned_at: datetime
    signing_key: bytes | None = field(default=None, repr=False)


def render(
    result: DocumentResult, definition: FormDefinition | None, destination: DestinationView
) -> Payload:
    """Raises ``FormatError``."""
    if destination.format == "json":
        return to_json(result)
    order = [f.name for f in definition.fields] if definition is not None else []
    if destination.csv_dialect == "excel":
        return to_csv(result, destination.csv_columns, order, "excel")
    return to_csv(result, destination.csv_columns, order, "plain")


def all_required_delivered(
    conn: Connection, lifecycle: DocumentLifecycle, document_id: DocumentId
) -> bool:
    """Whether a ``verified`` document has reached every required destination, from any wave
    (its first delivery, a bulk export, a pull)."""
    if lifecycle.get(conn, document_id).state is not DocumentState.VERIFIED:
        return False
    rows = conn.execute(
        select(
            export_deliveries.c.destination_id,
            export_deliveries.c.required,
            export_deliveries.c.status,
        ).where(
            export_deliveries.c.document_id == document_id,
            export_deliveries.c.status != "cancelled",
        )
    ).all()
    required = {r.destination_id for r in rows if r.required}
    delivered = {r.destination_id for r in rows if r.status == "delivered"}
    if not required or not required <= delivered:
        log.info(
            "export.not_exported",
            document_id=document_id,
            required=Count(len(required)),
            deliveries=Count(len(rows)),
        )
        return False
    return True


def mark_exported(
    conn: Connection, lifecycle: DocumentLifecycle, document_id: DocumentId, actor: SafeStr
) -> None:
    lifecycle.transition(conn, document_id, DocumentState.EXPORTED, actor=actor)
    log.info("export.document_exported", document_id=document_id)


class ExportHandler(DocumentFailureRouting):
    kind = EXPORT_JOB

    def __init__(
        self,
        engine: Engine,
        lifecycle: DocumentLifecycle,
        results: Results,
        exporters: Iterable[Exporter],
        clock: Clock,
        audit: AuditLog,
        registry: CollectorRegistry | None = None,
    ) -> None:
        self.engine, self.lifecycle, self.results = engine, lifecycle, results
        self.exporters = {e.kind: e for e in exporters}
        self.clock, self.audit = clock, audit
        self.metrics = ExportMetrics(registry or CollectorRegistry())

    def run(self, ctx: JobContext) -> None:
        document_id = ctx.payload.get("document_id")
        if not isinstance(document_id, DocumentId):
            raise PermanentJobError(SafeStr("payload_invalid"))
        bulk = ctx.payload.get("bulk")
        if bulk is not None and not isinstance(bulk, ChangeRequestId):
            raise PermanentJobError(SafeStr("payload_invalid"))
        wave = GENERATION if bulk is None else f"bulk:{bulk}"
        started = self.clock.now()
        with tenant_transaction(self.engine) as conn:
            document = self.lifecycle.get(conn, document_id)
            if bulk is None and document.state is not DocumentState.VERIFIED:
                return  # exported by an earlier attempt, or failed and not yet retried
            if bulk is not None and document.state not in _BULK_STATES:
                log.info("export.bulk_skipped", document_id=document_id, state=document.state)
                return
            planned = self._plan(conn, document_id, document.form_id, wave)
            # Pull deliveries wait for their client to fetch them (``export.pull``).
            to_send = [
                p
                for p in planned
                if p.status in ("pending", "failed") and p.destination.kind != "pull"
            ]
            result = definition = None
            if to_send:
                try:
                    result, definition = self.results.build(
                        conn, ctx.tenant, document_id, min(p.planned_at for p in to_send)
                    )
                except ValidationError:
                    log.error("export.result_invalid", document_id=document_id)
                    raise PermanentJobError(SafeStr("result_invalid")) from None
        failures: list[DeliveryError] = []
        rendered: dict[tuple[Any, ...], Payload | FormatError] = {}
        if result is not None:
            for item in to_send:
                failure = self._deliver(ctx.tenant, document_id, item, result, definition, rendered)
                if failure is not None:
                    failures.append(failure)
        if failures:
            first = failures[0]
            if any(f.retryable for f in failures):
                raise RetryableJobError(first.reason)
            raise PermanentJobError(first.reason)
        with tenant_transaction(self.engine) as conn:
            self._finish(conn, ctx, document_id, started)

    # ---------------------------------------------------------------- steps

    def _plan(
        self, conn: Connection, document_id: DocumentId, form_id: SafeStr | None, wave: str
    ) -> list[_Planned]:
        """The deliveries of ``wave``. A document's first wave (``verified``) is planned here;
        a bulk export's deliveries were recorded when it was approved."""
        now = self.clock.now()
        active = DestinationRegistry.for_form(conn, None if form_id is None else str(form_id))
        if active and wave == GENERATION:
            conn.execute(
                pg_insert(export_deliveries)
                .values(
                    [
                        {
                            "id": DeliveryId.new(self.clock),
                            "tenant_id": require_tenant(),
                            "document_id": document_id,
                            "destination_id": d.destination_id,
                            "generation": GENERATION,
                            "required": d.required,
                            "status": "pending",
                            "created_at": now,
                            "updated_at": now,
                        }
                        for d in active
                    ]
                )
                .on_conflict_do_nothing(
                    index_elements=["document_id", "destination_id", "generation"]
                )
            )
        by_id = {d.destination_id: d for d in active}
        rows = conn.execute(
            select(export_deliveries)
            .where(
                export_deliveries.c.document_id == document_id,
                export_deliveries.c.generation == wave,
            )
            .order_by(export_deliveries.c.id)
            .with_for_update()
        ).all()
        planned = []
        for r in rows:
            destination = by_id.get(r.destination_id)
            if destination is None:
                if r.status in ("pending", "failed"):
                    conn.execute(
                        update(export_deliveries)
                        .where(export_deliveries.c.id == r.id)
                        .values(status="cancelled", reason="destination_disabled", updated_at=now)
                    )
                continue
            key = None
            if destination.kind == "webhook" and r.status in ("pending", "failed"):
                key = signing_key(
                    conn, self.results.cipher, require_tenant(), destination.destination_id
                )
            planned.append(_Planned(r.id, destination, r.required, r.status, r.created_at, key))
        return planned

    def _payload(
        self,
        result: DocumentResult,
        definition: FormDefinition | None,
        destination: DestinationView,
        cache: dict[tuple[Any, ...], Payload | FormatError],
    ) -> Payload:
        key = (destination.format, destination.csv_columns, destination.csv_dialect)
        if key not in cache:
            try:
                cache[key] = render(result, definition, destination)
            except FormatError as exc:
                cache[key] = exc
        found = cache[key]
        if isinstance(found, FormatError):
            raise DeliveryError(SafeStr(found.code), retryable=False)
        return found

    def _deliver(
        self,
        tenant: TenantId,
        document_id: DocumentId,
        item: _Planned,
        result: DocumentResult,
        definition: FormDefinition | None,
        cache: dict[tuple[Any, ...], Payload | FormatError],
    ) -> DeliveryError | None:
        destination = item.destination
        payload: Payload | None = None
        try:
            payload = self._payload(result, definition, destination, cache)
            exporter = self.exporters.get(destination.kind)
            if exporter is None:
                raise DeliveryError(SafeStr("exporter_unavailable"), retryable=False)
            delivery = Delivery(
                tenant, item.delivery_id, document_id, destination, item.signing_key
            )
            receipt = exporter.deliver(delivery, payload)
        except DeliveryError as exc:
            self._failed(item, exc, payload)
            return exc
        except Exception as exc:  # noqa: BLE001 - an exporter bug must still leave a receipt
            failure = DeliveryError(
                SafeStr(f"unexpected.{type(exc).__name__.lower()}"[:64]), retryable=True
            )
            self._failed(item, failure, payload)
            return failure
        self._delivered(item, payload, receipt)
        return None

    def _targets(self, item: _Planned, document_id: DocumentId | None = None) -> dict[str, Any]:
        targets: dict[str, Any] = {
            "delivery": item.delivery_id,
            "destination": item.destination.destination_id,
        }
        if document_id is not None:
            targets["document"] = document_id
        return targets

    def _delivered(self, item: _Planned, payload: Payload, receipt: Receipt) -> None:
        now = self.clock.now()
        with tenant_transaction(self.engine) as conn:
            row = conn.execute(
                update(export_deliveries)
                .where(export_deliveries.c.id == item.delivery_id)
                .values(
                    status="delivered",
                    attempts=export_deliveries.c.attempts + 1,
                    format=item.destination.format,
                    payload_sha256=payload.sha256,
                    payload_bytes=len(payload.body),
                    target=receipt.target,
                    response_status=receipt.response_status,
                    reason=None,
                    updated_at=now,
                    delivered_at=now,
                )
                .returning(export_deliveries.c.document_id)
            ).one()
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.EXPORT_DELIVERED,
                    ActorKind.SYSTEM,
                    actor="export",
                    targets=self._targets(item, row.document_id),
                ),
            )
        self.metrics.deliveries.labels(item.destination.kind, "delivered").inc()
        log.info(
            "export.delivered",
            delivery_id=item.delivery_id,
            destination_id=item.destination.destination_id,
            bytes=Count(len(payload.body)),
        )

    def _failed(self, item: _Planned, failure: DeliveryError, payload: Payload | None) -> None:
        now = self.clock.now()
        with tenant_transaction(self.engine) as conn:
            row = conn.execute(
                update(export_deliveries)
                .where(export_deliveries.c.id == item.delivery_id)
                .values(
                    status="failed",
                    attempts=export_deliveries.c.attempts + 1,
                    format=item.destination.format,
                    payload_sha256=None if payload is None else payload.sha256,
                    payload_bytes=None if payload is None else len(payload.body),
                    response_status=failure.response_status,
                    reason=str(failure.reason),
                    updated_at=now,
                )
                .returning(export_deliveries.c.document_id)
            ).one()
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.EXPORT_DELIVERY_FAILED,
                    ActorKind.SYSTEM,
                    Outcome.FAILURE,
                    actor="export",
                    targets=self._targets(item, row.document_id),
                    reason=str(failure.reason),
                ),
            )
        outcome = "retry" if failure.retryable else "failed"
        self.metrics.deliveries.labels(item.destination.kind, outcome).inc()
        log.warning(
            "export.delivery_failed",
            delivery_id=item.delivery_id,
            destination_id=item.destination.destination_id,
            reason=failure.reason,
            retryable=failure.retryable,
        )

    def _finish(
        self, conn: Connection, ctx: JobContext, document_id: DocumentId, started: Any
    ) -> None:
        if not all_required_delivered(conn, self.lifecycle, document_id):
            return
        self.lifecycle.record_stage_run(
            conn,
            document_id,
            stage=SafeStr(EXPORT_JOB),
            component=COMPONENT,
            component_version=COMPONENT_VERSION,
            attempt=ctx.attempt,
            outcome=SafeStr("succeeded"),
            started_at=started,
            finished_at=self.clock.now(),
            job_id=ctx.job_id,
        )
        mark_exported(conn, self.lifecycle, document_id, ACTOR)

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        """Out of retries: the document goes to the exception queue as ``export_failed``; each
        delivery keeps its own reason. A bulk export's failed deliveries stay in its receipts
        (audited) and leave the document as it was: a re-send must not fail an exported
        document, and a verified one was not failing before."""
        if ctx.payload.get("bulk") is not None:
            log.warning("export.bulk_delivery_dead", job_id=ctx.job_id, reason=reason)
            return
        super().on_dead_letter(ctx, EXPORT_FAILED)
