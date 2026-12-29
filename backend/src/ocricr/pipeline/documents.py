"""Document lifecycle: states, transitions, history and stage timings (BUILD_PLAN §2.5, ADR 0034).

All functions take a connection from ``tenant_transaction()`` (row-level security confines them to
the current tenant). A transition and the jobs it triggers are written in that one transaction, so a
crash can never leave a document in a new state without its next job, or the reverse.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import Connection, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.ids import BatchId, DocumentId, JobId, TenantId
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import (
    DOCUMENT_TRANSITIONS,
    DocumentState,
    check_document_transition,
)
from ocricr.core.tenancy import require_tenant
from ocricr.pipeline.tables import (
    pipeline_document_events,
    pipeline_document_numbers,
    pipeline_documents,
    pipeline_stage_runs,
)


class DocumentNotFoundError(LookupError):
    pass


class TransactionalQueue(Protocol):
    def enqueue(self, spec: JobSpec, *, conn: Connection | None = None) -> JobId: ...


@dataclass(frozen=True, slots=True)
class DocumentView:
    document_id: DocumentId
    state: DocumentState
    reason: SafeStr | None
    batch_id: BatchId | None
    form_id: SafeStr | None
    form_version: SafeStr | None
    number: int
    """What people call the document: 1, 2, ... within its tenant (ADR 0047)."""


@dataclass(frozen=True, slots=True)
class DocumentEvent:
    from_state: DocumentState | None
    to_state: DocumentState
    reason: SafeStr | None
    actor: SafeStr
    at: datetime


def _opt(value: str | None) -> SafeStr | None:
    return None if value is None else SafeStr(value)


class DocumentLifecycle:
    def __init__(self, queue: TransactionalQueue, clock: Clock) -> None:
        self._queue = queue
        self._clock = clock

    def create(
        self,
        conn: Connection,
        document_id: DocumentId,
        *,
        actor: SafeStr,
        batch_id: BatchId | None = None,
        next_jobs: Sequence[JobSpec] = (),
    ) -> None:
        """A new document in ``received``, with its first jobs."""
        tenant = require_tenant()
        now = self._clock.now()
        conn.execute(
            insert(pipeline_documents).values(
                id=document_id,
                tenant_id=tenant,
                batch_id=batch_id,
                state=DocumentState.RECEIVED.value,
                number=self._next_number(conn, tenant),
                created_at=now,
                updated_at=now,
            )
        )
        self._event(conn, document_id, None, DocumentState.RECEIVED, None, actor, now)
        for spec in next_jobs:
            self._enqueue(conn, spec)

    @staticmethod
    def _next_number(conn: Connection, tenant: TenantId) -> int:
        """The tenant's next document number. The counter row stays locked until this transaction
        ends, so numbers are given out in order and a rolled-back document leaves no gap."""
        n = pipeline_document_numbers
        statement = pg_insert(n).values(tenant_id=tenant, last=1)
        number: int = conn.execute(
            statement.on_conflict_do_update(
                index_elements=[n.c.tenant_id], set_={"last": n.c.last + 1}
            ).returning(n.c.last)
        ).scalar_one()
        return number

    def get(self, conn: Connection, document_id: DocumentId) -> DocumentView:
        row = conn.execute(
            select(pipeline_documents).where(pipeline_documents.c.id == document_id)
        ).one_or_none()
        if row is None:
            raise DocumentNotFoundError("document not found")
        return DocumentView(
            row.id,
            DocumentState(row.state),
            _opt(row.reason),
            row.batch_id,
            _opt(row.form_id),
            _opt(row.form_version),
            row.number,
        )

    def transition(
        self,
        conn: Connection,
        document_id: DocumentId,
        to: DocumentState,
        *,
        actor: SafeStr,
        reason: SafeStr | None = None,
        next_jobs: Sequence[JobSpec] = (),
        form: tuple[SafeStr, SafeStr] | None = None,
    ) -> bool:
        """Move a document to ``to`` and enqueue ``next_jobs`` in the same transaction.

        Returns False, changing nothing, if the document is already in ``to``: a retried job
        repeats its transition harmlessly. Raises ``InvalidTransitionError`` for transitions the
        lifecycle forbids.
        """
        row = conn.execute(
            select(pipeline_documents.c.state)
            .where(pipeline_documents.c.id == document_id)
            .with_for_update()
        ).one_or_none()
        if row is None:
            raise DocumentNotFoundError("document not found")
        current = DocumentState(row.state)
        if current is to:
            return False
        check_document_transition(current, to)
        now = self._clock.now()
        values: dict[str, object] = {"state": to.value, "reason": reason, "updated_at": now}
        if form is not None:
            values["form_id"], values["form_version"] = form
        conn.execute(
            update(pipeline_documents).where(pipeline_documents.c.id == document_id).values(values)
        )
        self._event(conn, document_id, current, to, reason, actor, now)
        for spec in next_jobs:
            self._enqueue(conn, spec)
        return True

    def route_failure(
        self, conn: Connection, document_id: DocumentId, *, reason: SafeStr, actor: SafeStr
    ) -> bool:
        """Dead-letter routing: move the document to ``failed`` with ``reason`` if it still can.

        Idempotent. A document that already ended (exported, rejected) or already failed keeps its
        state; returns whether it moved.
        """
        current = self.get(conn, document_id).state
        if DocumentState.FAILED not in DOCUMENT_TRANSITIONS[current]:
            return False
        return self.transition(conn, document_id, DocumentState.FAILED, actor=actor, reason=reason)

    def history(self, conn: Connection, document_id: DocumentId) -> list[DocumentEvent]:
        rows = conn.execute(
            select(pipeline_document_events)
            .where(pipeline_document_events.c.document_id == document_id)
            .order_by(pipeline_document_events.c.id)
        ).all()
        return [
            DocumentEvent(
                None if r.from_state is None else DocumentState(r.from_state),
                DocumentState(r.to_state),
                _opt(r.reason),
                SafeStr(r.actor),
                r.at,
            )
            for r in rows
        ]

    def record_stage_run(
        self,
        conn: Connection,
        document_id: DocumentId,
        *,
        stage: SafeStr,
        component: SafeStr,
        component_version: SafeStr,
        attempt: int,
        outcome: SafeStr,
        started_at: datetime,
        finished_at: datetime,
        job_id: JobId | None = None,
    ) -> None:
        conn.execute(
            insert(pipeline_stage_runs).values(
                tenant_id=require_tenant(),
                document_id=document_id,
                job_id=job_id,
                stage=stage,
                component=component,
                component_version=component_version,
                attempt=attempt,
                outcome=outcome,
                started_at=started_at,
                finished_at=finished_at,
            )
        )

    def _event(
        self,
        conn: Connection,
        document_id: DocumentId,
        from_state: DocumentState | None,
        to_state: DocumentState,
        reason: SafeStr | None,
        actor: SafeStr,
        at: datetime,
    ) -> None:
        conn.execute(
            insert(pipeline_document_events).values(
                tenant_id=require_tenant(),
                document_id=document_id,
                from_state=None if from_state is None else from_state.value,
                to_state=to_state.value,
                reason=reason,
                actor=actor,
                at=at,
            )
        )

    def _enqueue(self, conn: Connection, spec: JobSpec) -> None:
        if spec.tenant != require_tenant():
            raise ValueError("a document's jobs must belong to its tenant")
        self._queue.enqueue(spec, conn=conn)
