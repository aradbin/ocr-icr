"""Supervision: queue overview, exception queues and decisions, reassignment (ADR 0040).

Phase 1 plan §5.14 (supervisor screens). Supervisors see counts and ages per queue, the documents
and pages waiting for a person with their reason, and decide:

- **A required field ended illegible or empty** (``required_field_*``; human decision 2026-11-28):
  - *re-key*: the waiting fields get a new round of blind key tasks, never offered to anyone who
    keyed them before (except with ``review.one_person``, ADR 0050);
  - *accept*: they become final with their mark, produced by the supervisor, and the document is
    verified;
  - *reject*: the document ends ``rejected`` with a reason code.
- **Anything else stopped** (wrong crop, pipeline reasons such as ``form_unknown`` or
  ``alignment_failed``): *reject* now; classification, manual alignment and retries come with step
  16b.

Releasing a leased task returns it to the queue; priority moves a document's open work ahead.
Every decision is audited in its transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import Connection, Engine, func, insert, select, update

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.db import keyset_after, tenant_transaction
from ocricr.core.ids import DocumentId, PageId, TaskId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState, FieldState, check_field_transition
from ocricr.core.storage import ObjectStore
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import Intake, RefusedUpload
from ocricr.pipeline.api import (
    Classification,
    DocumentLifecycle,
    DocumentNotFoundError,
    ManualError,
    PageNotFoundError,
    PageRegistry,
    RefusedPage,
    StateCount,
    StoppedDocument,
    TransactionalQueue,
    WaitingPage,
    align_page,
    classify_page,
    corner_homography,
    document_counts,
    refused_page_count,
    refused_pages,
    retry_document,
    stopped_documents,
    waiting_page_count,
    waiting_pages,
)
from ocricr.review.definitions import Definitions
from ocricr.review.proposals import ReadingAccuracy, reading_accuracy
from ocricr.review.service import ReviewError, ReviewService
from ocricr.review.tables import review_documents, review_fields, review_tasks

log = get_logger(__name__)

REFUSED_WINDOW: Final = timedelta(days=30)
REQUIRED_MARKED: Final = ("required_field_illegible", "required_field_empty")


class Decision(StrEnum):
    REKEY = "rekey"
    ACCEPT = "accept"
    REJECT = "reject"


class RejectReason(StrEnum):
    """Why a supervisor rejected a document (constant codes, shown translated)."""

    UNREADABLE = "unreadable"
    INCOMPLETE = "incomplete"
    WRONG_FORM = "wrong_form"
    DUPLICATE = "duplicate"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class QueueCount:
    queue: str
    state: str | None
    count: int
    oldest: datetime | None


@dataclass(frozen=True, slots=True)
class Overview:
    tasks: list[QueueCount]
    """Review tasks waiting or leased, per kind ("key", "adjudicate") and state."""
    review_exceptions: list[QueueCount]
    """Documents stopped in review, per reason."""
    documents: list[StateCount]
    """Documents per pipeline state, and reason where the pipeline stopped them."""
    classification: QueueCount
    refused_uploads: QueueCount
    """Uploads refused or failed in the last 30 days."""
    refused_pages: QueueCount
    """Pages refused by QA or failed, outside any document, in the last 30 days."""


@dataclass(frozen=True, slots=True)
class ReviewException:
    document_id: DocumentId
    reason: str
    since: datetime


@dataclass(frozen=True, slots=True)
class LeasedTask:
    task_id: TaskId
    kind: str
    document_id: DocumentId
    field_name: str
    holder: UserId
    leased_at: datetime
    lease_expires_at: datetime


class Supervision:
    def __init__(
        self,
        engine: Engine,
        clock: Clock,
        audit: AuditLog,
        lifecycle: DocumentLifecycle,
        review: ReviewService,
        definitions: Definitions,
        store: ObjectStore,
        queue: TransactionalQueue,
    ) -> None:
        self.engine, self.clock, self.audit = engine, clock, audit
        self.lifecycle, self.review, self.definitions = lifecycle, review, definitions
        self.store, self.queue = store, queue
        self.pages = PageRegistry(clock)

    # ---------------------------------------------------------------- reading

    def reading(self, tenant: TenantId, days: int) -> ReadingAccuracy:
        since = self.clock.now() - timedelta(days=days)
        return reading_accuracy(self.engine, tenant, self.definitions, since)

    def overview(self, tenant: TenantId) -> Overview:
        t, d = review_tasks, review_documents
        since = self.clock.now() - REFUSED_WINDOW
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            tasks = conn.execute(
                select(t.c.kind, t.c.state, func.count(), func.min(t.c.created_at))
                .where(t.c.state.in_(["open", "leased"]))
                .group_by(t.c.kind, t.c.state)
                .order_by(t.c.kind, t.c.state)
            ).all()
            exceptions = conn.execute(
                select(d.c.reason, func.count(), func.min(d.c.updated_at))
                .where(d.c.status == "exception")
                .group_by(d.c.reason)
                .order_by(d.c.reason)
            ).all()
            documents = document_counts(conn)
            pages, oldest_page = waiting_page_count(conn)
            refused = Intake.refused_count(conn, since)
            pages_refused, oldest_refused = refused_page_count(conn, since)
        return Overview(
            [QueueCount(r[0], r[1], int(r[2]), r[3]) for r in tasks],
            [QueueCount("review", r[0], int(r[1]), r[2]) for r in exceptions],
            documents,
            QueueCount("classification", None, pages, oldest_page),
            QueueCount("refused_uploads", None, refused, None),
            QueueCount("refused_pages", None, pages_refused, oldest_refused),
        )

    def review_exceptions(
        self, tenant: TenantId, after: tuple[datetime, DocumentId] | None, limit: int
    ) -> list[ReviewException]:
        d = review_documents
        query = select(d.c.document_id, d.c.reason, d.c.updated_at).where(d.c.status == "exception")
        if after is not None:
            query = query.where(keyset_after(d.c.updated_at, d.c.document_id, after))
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(query.order_by(d.c.updated_at, d.c.document_id).limit(limit)).all()
        return [ReviewException(r.document_id, r.reason, r.updated_at) for r in rows]

    def stopped_documents(
        self, tenant: TenantId, after: tuple[datetime, DocumentId] | None, limit: int
    ) -> list[StoppedDocument]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return stopped_documents(conn, after, limit)

    def waiting_pages(
        self, tenant: TenantId, after: tuple[datetime, Any] | None, limit: int
    ) -> list[WaitingPage]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return waiting_pages(conn, after, limit)

    def refused_uploads(
        self, tenant: TenantId, after: tuple[datetime, Any] | None, limit: int
    ) -> list[RefusedUpload]:
        since = self.clock.now() - REFUSED_WINDOW
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return Intake.refused(conn, since, after, limit)

    def refused_pages(
        self, tenant: TenantId, after: tuple[datetime, Any] | None, limit: int
    ) -> list[RefusedPage]:
        since = self.clock.now() - REFUSED_WINDOW
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return refused_pages(conn, since, after, limit)

    def leased_tasks(
        self, tenant: TenantId, after: tuple[datetime, TaskId] | None, limit: int
    ) -> list[LeasedTask]:
        """Who is working on what: live leases, oldest first."""
        t = review_tasks
        query = select(t).where(t.c.state == "leased", t.c.lease_expires_at > self.clock.now())
        if after is not None:
            query = query.where(keyset_after(t.c.leased_at, t.c.id, after))
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(query.order_by(t.c.leased_at, t.c.id).limit(limit)).all()
        return [
            LeasedTask(
                r.id, r.kind, r.document_id, r.field_name, r.holder, r.leased_at, r.lease_expires_at
            )
            for r in rows
        ]

    # ---------------------------------------------------------------- deciding

    def _document(self, conn: Connection, document_id: DocumentId) -> Any:
        try:
            return self.lifecycle.get(conn, document_id)
        except DocumentNotFoundError:
            raise ReviewError(404, "not_found") from None  # also another tenant's

    def decide(
        self,
        tenant: TenantId,
        user: UserId,
        document_id: DocumentId,
        decision: Decision,
        reason: RejectReason | None = None,
    ) -> str:
        """Decide a stopped document; returns the review status it ends with (or the pipeline
        state for documents review never saw)."""
        if (decision is Decision.REJECT) != (reason is not None):
            raise ReviewError(
                422, "reject_reason_required" if reason is None else "reason_unexpected"
            )
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            pipeline = self._document(conn, document_id)
            doc = conn.execute(
                select(review_documents)
                .where(review_documents.c.document_id == document_id)
                .with_for_update()
            ).one_or_none()
            if doc is None:
                status = self._decide_stopped(conn, document_id, pipeline.state, decision, reason)
            else:
                if doc.status != "exception":
                    raise ReviewError(409, "not_in_exception_queue")
                if decision is not Decision.REJECT and doc.reason not in REQUIRED_MARKED:
                    raise ReviewError(409, "decision_not_available")
                status = self._decide_review(conn, tenant, doc, user, decision, reason, now)
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.EXCEPTION_DECIDED,
                    ActorKind.USER,
                    actor=user,
                    targets={"document": document_id},
                    reason=decision.value if reason is None else f"reject_{reason.value}",
                ),
            )
        log.info(
            "supervision.decided",
            document_id=document_id,
            decision=decision,
            reason=None if reason is None else reason,
        )
        return status

    def _decide_stopped(
        self,
        conn: Connection,
        document_id: DocumentId,
        state: DocumentState,
        decision: Decision,
        reason: RejectReason | None,
    ) -> str:
        """A document the pipeline stopped: only rejecting it is possible here (step 16b adds
        classification, alignment and retries)."""
        if state is not DocumentState.IN_REVIEW or decision is not Decision.REJECT:
            raise ReviewError(409, "decision_not_available")
        assert reason is not None  # noqa: S101 - checked by decide
        self.lifecycle.transition(
            conn,
            document_id,
            DocumentState.REJECTED,
            actor=SafeStr("supervisor"),
            reason=SafeStr(f"rejected_{reason.value}"),
        )
        return DocumentState.REJECTED.value

    def _decide_review(
        self,
        conn: Connection,
        tenant: TenantId,
        doc: Any,
        user: UserId,
        decision: Decision,
        reason: RejectReason | None,
        now: datetime,
    ) -> str:
        document_id: DocumentId = doc.document_id
        f = review_fields
        waiting = conn.execute(
            select(f)
            .where(f.c.document_id == document_id, f.c.state == "reviewed")
            .where(f.c.final_mark.is_not(None))
            .with_for_update()
        ).all()
        if decision is Decision.REJECT:
            assert reason is not None  # noqa: S101 - checked by decide
            conn.execute(
                update(review_documents)
                .where(review_documents.c.document_id == document_id)
                .values(status="rejected", reason=f"rejected_{reason.value}", updated_at=now)
            )
            conn.execute(
                update(review_tasks)
                .where(review_tasks.c.document_id == document_id)
                .where(review_tasks.c.state.in_(["open", "leased"]))
                .values(state="cancelled", holder=None, lease_expires_at=None)
            )
            self.lifecycle.transition(
                conn,
                document_id,
                DocumentState.REJECTED,
                actor=SafeStr("supervisor"),
                reason=SafeStr(f"rejected_{reason.value}"),
            )
            return "rejected"
        if decision is Decision.ACCEPT:
            for row in waiting:
                check_field_transition(FieldState.REVIEWED, FieldState.FINAL)
                conn.execute(
                    update(f)
                    .where(f.c.document_id == document_id, f.c.field_name == row.field_name)
                    .values(state=FieldState.FINAL.value, produced_by=str(user), updated_at=now)
                )
            conn.execute(
                update(review_documents)
                .where(review_documents.c.document_id == document_id)
                .values(status="in_review", reason=None, updated_at=now)
            )
            definition = self.definitions.definition(tenant, doc.form_id, doc.form_version)
            if definition is None:
                raise ReviewError(409, "form_unavailable")
            self.review.verify(conn, tenant, document_id, definition, now)
            return "done"
        # Re-key: a new round of blind keys for each waiting field, by people who haven't keyed it.
        # With one person it goes back to them, before the form they have open (ADR 0050).
        if self.review.one_person:
            self.review.release_keys(conn, user)
        for row in waiting:
            check_field_transition(FieldState.REVIEWED, FieldState.NEEDS_REVIEW)
            keyers = conn.execute(
                select(review_tasks.c.done_by).where(
                    review_tasks.c.document_id == document_id,
                    review_tasks.c.field_name == row.field_name,
                    review_tasks.c.done_by.is_not(None),
                )
            ).scalars()
            excluded = sorted({k.uuid for k in keyers})
            conn.execute(
                update(f)
                .where(f.c.document_id == document_id, f.c.field_name == row.field_name)
                .values(
                    state=FieldState.NEEDS_REVIEW.value,
                    final_mark=None,
                    round=row.round + 1,
                    updated_at=now,
                )
            )
            field_type = conn.execute(
                select(review_tasks.c.field_type)
                .where(
                    review_tasks.c.document_id == document_id,
                    review_tasks.c.field_name == row.field_name,
                )
                .limit(1)
            ).scalar_one()
            conn.execute(
                insert(review_tasks),
                [
                    {
                        "id": TaskId.new(self.clock),
                        "tenant_id": tenant,
                        "document_id": document_id,
                        "field_name": row.field_name,
                        "field_type": field_type,
                        "kind": "key",
                        "slot": slot,
                        "round": row.round + 1,
                        "state": "open",
                        "priority": 1,
                        "skipped_by": excluded,
                        "created_at": now,
                    }
                    for slot in range(1, row.keys_needed + 1)
                ],
            )
        conn.execute(
            update(review_documents)
            .where(review_documents.c.document_id == document_id)
            .values(status="in_review", reason=None, updated_at=now)
        )
        return "in_review"

    # ---------------------------------------------------------------- reassignment

    def release(self, tenant: TenantId, user: UserId, task_id: TaskId) -> None:
        """Take a leased task back from whoever holds it; it returns to the queue."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = conn.execute(
                select(review_tasks).where(review_tasks.c.id == task_id).with_for_update()
            ).one_or_none()
            if task is None:
                raise ReviewError(404, "not_found")
            if task.state != "leased":
                raise ReviewError(409, "task_not_leased")
            conn.execute(
                update(review_tasks)
                .where(review_tasks.c.id == task_id)
                .values(
                    state="open", holder=None, leased_at=None, served_at=None, lease_expires_at=None
                )
            )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.TASK_RELEASED,
                    ActorKind.USER,
                    actor=user,
                    targets={"task": task_id, "document": task.document_id},
                ),
            )

    def prioritize(
        self, tenant: TenantId, user: UserId, document_id: DocumentId, priority: int
    ) -> int:
        """Set the priority (0-9) of a document's open and leased review work; returns how many
        tasks changed."""
        if not 0 <= priority <= 9:
            raise ReviewError(422, "priority_out_of_range")
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            self._document(conn, document_id)
            changed = conn.execute(
                update(review_tasks)
                .where(review_tasks.c.document_id == document_id)
                .where(review_tasks.c.state.in_(["open", "leased"]))
                .values(priority=priority)
            ).rowcount
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.PRIORITY_CHANGED,
                    ActorKind.USER,
                    actor=user,
                    targets={"document": document_id},
                    reason=f"priority_{priority}",
                ),
            )
        return int(changed)


# ---------------------------------------------------------------- pages (step 16b)


@dataclass(frozen=True, slots=True)
class FormPages:
    form_id: str
    version: str
    title: str
    pages: list[tuple[int, float, float]]
    """(page number, width mm, height mm)."""


@dataclass(frozen=True, slots=True)
class DocumentPage:
    page_id: PageId
    form_page: int | None
    status: str
    reason: str | None
    width_px: int
    height_px: int
    width_mm: float | None
    height_mm: float | None
    alignment_method: str | None
    homography: tuple[float, ...] | None
    """Template millimetres to page pixels, row-major 3x3; null until the page is aligned."""


def _manual(exc: ManualError) -> ReviewError:
    return ReviewError(exc.status, exc.code)


class PageWork:
    """Classification, manual alignment and retries for supervisors (ADR 0040, step 16b)."""

    def __init__(self, supervision: Supervision) -> None:
        self.s = supervision

    def forms(self, tenant: TenantId) -> list[FormPages]:
        return [
            FormPages(
                d.form_id,
                d.version,
                d.title.en,
                [(p.number, p.size_mm.width, p.size_mm.height) for p in d.pages],
            )
            for d in self.s.definitions.published(tenant)
        ]

    def page_image(self, tenant: TenantId, user: UserId, page_id: PageId) -> bytes:
        """The normalized page (what alignment corners refer to); an audited content view."""
        with tenant_scope(tenant), tenant_transaction(self.s.engine) as conn:
            page = self._page(conn, page_id)
            if page.normalized_key is None:
                raise ReviewError(409, "page_not_ready")
            self.s.audit.append(
                conn,
                AuditEvent(
                    AuditType.PAGE_VIEWED,
                    ActorKind.USER,
                    actor=user,
                    targets={"page": page_id},
                ),
            )
        return self.s.store.get(tenant, page.normalized_key)

    def classify(
        self, tenant: TenantId, user: UserId, page_id: PageId, choice: Classification
    ) -> bool:
        if choice.form is not None:
            form_id, version, number = choice.form
            definition = next(
                (
                    d
                    for d in self.s.definitions.published(tenant)
                    if (d.form_id, d.version) == (form_id, version)
                ),
                None,
            )
            if definition is None or number not in {p.number for p in definition.pages}:
                raise ReviewError(422, "form_page_unknown")
        with tenant_scope(tenant), tenant_transaction(self.s.engine) as conn:
            try:
                queued = classify_page(conn, self.s.queue, self.s.pages, tenant, page_id, choice)
            except ManualError as exc:
                raise _manual(exc) from None
            self.s.audit.append(
                conn,
                AuditEvent(
                    AuditType.PAGE_CLASSIFIED,
                    ActorKind.USER,
                    actor=user,
                    targets={"page": page_id},
                    reason=choice.kind.value,
                ),
            )
        return queued

    def document_pages(self, tenant: TenantId, document_id: DocumentId) -> list[DocumentPage]:
        """The document's form pages, with their size, for aligning them by hand."""
        with tenant_scope(tenant), tenant_transaction(self.s.engine) as conn:
            document = self.s._document(conn, document_id)
            pages = [
                p for p in self.s.pages.for_document(conn, document_id) if p.role == "form_page"
            ]
        sizes: dict[int, tuple[float, float]] = {}
        if document.form_id is not None and document.form_version is not None:
            definition = self.s.definitions.definition(
                tenant, str(document.form_id), str(document.form_version)
            )
            if definition is not None:
                sizes = {p.number: (p.size_mm.width, p.size_mm.height) for p in definition.pages}
        out = []
        for p in sorted(pages, key=lambda p: p.form_page or 0):
            size = sizes.get(p.form_page or 0)
            out.append(
                DocumentPage(
                    p.page_id,
                    p.form_page,
                    p.status.value,
                    None if p.reason is None else str(p.reason),
                    p.record.width,
                    p.record.height,
                    None if size is None else size[0],
                    None if size is None else size[1],
                    None if p.alignment_method is None else str(p.alignment_method),
                    p.homography,
                )
            )
        return out

    def align(
        self,
        tenant: TenantId,
        user: UserId,
        page_id: PageId,
        corners: list[tuple[float, float]],
    ) -> bool:
        """Align a form page by the form's four corners on the scan; returns whether the document
        is being cropped again."""
        with tenant_scope(tenant), tenant_transaction(self.s.engine) as conn:
            page = self._page(conn, page_id)
            if page.document_id is None or page.form is None or page.form_page is None:
                raise ReviewError(409, "page_not_alignable")
            definition = self.s.definitions.definition(tenant, str(page.form[0]), str(page.form[1]))
            page_def = (
                None
                if definition is None
                else next((p for p in definition.pages if p.number == page.form_page), None)
            )
            if page_def is None:
                raise ReviewError(409, "form_unavailable")
            try:
                homography = corner_homography(
                    corners,
                    (page_def.size_mm.width, page_def.size_mm.height),
                    (page.record.width, page.record.height),
                )
                cropping = align_page(
                    conn, self.s.queue, self.s.lifecycle, self.s.pages, tenant, page_id, homography
                )
            except ManualError as exc:
                raise _manual(exc) from None
            self.s.audit.append(
                conn,
                AuditEvent(
                    AuditType.PAGE_ALIGNED,
                    ActorKind.USER,
                    actor=user,
                    targets={"page": page_id, "document": page.document_id},
                ),
            )
        return cropping

    def retry(self, tenant: TenantId, user: UserId, document_id: DocumentId) -> str:
        with tenant_scope(tenant), tenant_transaction(self.s.engine) as conn:
            self.s._document(conn, document_id)
            try:
                state = retry_document(
                    conn, self.s.queue, self.s.lifecycle, self.s.pages, tenant, document_id
                )
            except ManualError as exc:
                raise _manual(exc) from None
            self.s.audit.append(
                conn,
                AuditEvent(
                    AuditType.DOCUMENT_RETRIED,
                    ActorKind.USER,
                    actor=user,
                    targets={"document": document_id},
                ),
            )
        return state.value

    def _page(self, conn: Connection, page_id: PageId) -> Any:
        try:
            return self.s.pages.get(conn, page_id)
        except PageNotFoundError:
            raise ReviewError(404, "not_found") from None
