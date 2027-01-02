"""Document mode: one document's fields in Form Definition order (plan §5.14; ADR 0030).

For supervisors (``document.view``), and for a senior verifier holding an adjudication task of the
document (their "assigned" document, plan §5.11).

Someone keying sees the form around the task they hold (ADR 0048): the fields to key in their role
and the form's pages, never a value.

- Final values are shown **masked** for ``government_id``, ``financial`` and ``contact`` fields
  (last three characters, plan §5.11); fields not final show no value at all (keys are blind).
- **Reveal** shows one masked value in full, on request.
- Every view of a document, page image and revealed value is audited (content views).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import Connection, Engine, func, select

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, PageId, TaskId, TenantId, UserId
from ocricr.core.masking import is_masked, mask
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.storage import ObjectStore
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import DocumentLifecycle, DocumentNotFoundError, PageRegistry
from ocricr.review.definitions import Definitions
from ocricr.review.service import ReviewError, ReviewService
from ocricr.review.tables import review_documents, review_fields, review_tasks


@dataclass(frozen=True, slots=True)
class FieldView:
    name: str
    label: str
    label_bn: str | None
    page: int
    region: tuple[float, float, float, float]
    """x, y, width, height in mm on the template page (to highlight it on the page image)."""
    type: str
    required: bool
    pii: str
    state: str
    value: str | bool | None
    """The final value as written; masked where its class is masked; None until final."""
    masked: bool
    mark: str | None
    produced_by: str | None
    decided: str | None
    """How the final value came to be: ``one`` person, two who ``agreed``, or ``settled``."""
    reading: str | None
    """Whether the computer read the final value ``right`` or ``wrong``; None: it read none."""
    warnings: tuple[str, ...]
    round: int


@dataclass(frozen=True, slots=True)
class PageView:
    page_id: PageId
    form_page: int | None
    width_px: int
    height_px: int
    homography: tuple[float, ...] | None
    """Template millimetres to page pixels, row-major 3x3; null until the page is aligned."""


@dataclass(frozen=True, slots=True)
class DocumentDetail:
    document_id: DocumentId
    number: int
    form_id: str
    form_version: str
    state: str
    review_status: str | None
    reason: str | None
    warnings: tuple[str, ...]
    fields: list[FieldView]
    pages: list[PageView]


@dataclass(frozen=True, slots=True)
class HistoryEvent:
    kind: str
    at: datetime
    reason: str | None = None


_EVENTS: Final = {
    DocumentState.EXTRACTED: "read",
    DocumentState.VERIFIED: "finished",
    DocumentState.EXPORTED: "exported",
    DocumentState.FAILED: "stopped",
    DocumentState.REJECTED: "rejected",
}
_CHECKS: Final = {
    ("key", 1): "first_check",
    ("key", 2): "second_check",
    ("adjudicate", 0): "settled",
}


@dataclass(frozen=True, slots=True)
class KeyingField:
    name: str
    label: str
    label_bn: str | None
    page: int
    region: tuple[float, float, float, float]
    state: str
    """``open``, ``done`` (by whoever has this role), or ``skipped`` by this person."""


@dataclass(frozen=True, slots=True)
class KeyingForm:
    """The form around a key task: what there is to key in this role, and the pages. No values:
    not the reading, not what anyone typed, not a final value."""

    document_id: DocumentId
    number: int
    slot: int
    fields: list[KeyingField]
    pages: list[PageView]


class DocumentViews:
    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        review: ReviewService,
        definitions: Definitions,
        audit: AuditLog,
        lifecycle: DocumentLifecycle,
        pages: PageRegistry,
    ) -> None:
        self.engine, self.store, self.review = engine, store, review
        self.definitions, self.audit, self.lifecycle, self.pages = (
            definitions,
            audit,
            lifecycle,
            pages,
        )

    # ---------------------------------------------------------------- supervisors

    def view(self, tenant: TenantId, user: UserId, document_id: DocumentId) -> DocumentDetail:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            detail = self._detail(conn, tenant, document_id)
            self._audit(conn, AuditType.DOCUMENT_VIEWED, user, {"document": document_id})
        return detail

    def history(self, conn: Connection, document_id: DocumentId) -> list[HistoryEvent]:
        """What happened to a document, oldest first: when, never who or what. Run in the
        tenant's transaction."""
        self._document(conn, document_id)
        events = []
        for e in self.lifecycle.history(conn, document_id):
            if e.from_state is None:
                kind: str | None = "received"
            elif e.from_state is DocumentState.FAILED and e.to_state is not DocumentState.REJECTED:
                kind = "resumed"
            else:
                kind = _EVENTS.get(e.to_state)
            if kind is not None:
                events.append(HistoryEvent(kind, e.at, None if e.reason is None else str(e.reason)))
        t = review_tasks
        for r in conn.execute(
            select(t.c.kind, t.c.slot, func.max(t.c.done_at).label("at"))
            .where(t.c.document_id == document_id)
            .group_by(t.c.kind, t.c.slot)
            .having(func.count().filter(t.c.state.in_(["open", "leased"])) == 0)
        ):
            kind = _CHECKS.get((r.kind, r.slot))
            if kind is not None and r.at is not None:
                events.append(HistoryEvent(kind, r.at))
        return sorted(events, key=lambda e: e.at)

    def reveal(
        self, tenant: TenantId, user: UserId, document_id: DocumentId, field_name: str
    ) -> str | bool | None:
        """One final value in full; audited."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            self._document(conn, document_id)
            finals = self.review.final_values(conn, tenant, document_id)
            if field_name not in finals:
                known = conn.execute(
                    select(review_fields.c.field_name).where(
                        review_fields.c.document_id == document_id,
                        review_fields.c.field_name == field_name,
                    )
                ).first()
                raise ReviewError(409 if known else 404, "not_final" if known else "not_found")
            self._audit(
                conn,
                AuditType.VALUE_REVEALED,
                user,
                {"document": document_id},
                reason=field_name,  # a Form Definition identifier, never a value
            )
        written: str | bool | None = finals[field_name][0]
        return written

    # ---------------------------------------------------------------- adjudicators

    def for_task(self, tenant: TenantId, user: UserId, task_id: TaskId) -> DocumentDetail:
        """Document mode for the holder of an adjudication task, on that task's document."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._adjudication(conn, task_id, user)
            detail = self._detail(conn, tenant, task.document_id)
            self._audit(
                conn,
                AuditType.DOCUMENT_VIEWED,
                user,
                {"document": task.document_id, "task": task_id},
            )
        return detail

    def page_for_task(self, tenant: TenantId, user: UserId, task_id: TaskId) -> bytes:
        """The page image of the field being adjudicated (normalized; audited)."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._adjudication(conn, task_id, user)
            definition = self._definition(conn, tenant, task.document_id)
            number = definition.field(task.field_name).page
            page = self._form_page(conn, task.document_id, number)
            if page is None:
                raise ReviewError(409, "page_unavailable")
            self._audit(
                conn,
                AuditType.PAGE_VIEWED,
                user,
                {"page": page.page_id, "task": task_id},
            )
        return self.store.get(tenant, page.normalized_key)

    # ---------------------------------------------------------------- keyers

    def form_for_task(self, tenant: TenantId, user: UserId, task_id: TaskId) -> KeyingForm:
        """The form around a key task, for its holder: fields and pages, never a value."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._keying(conn, task_id, user)
            document = self._document(conn, task.document_id)
            definition = self._definition(conn, tenant, task.document_id)
            t = review_tasks
            rows = {
                r.field_name: r  # the latest round last
                for r in conn.execute(
                    select(t.c.field_name, t.c.state, self.review.skipped(user).label("skipped"))
                    .where(t.c.document_id == task.document_id, t.c.kind == "key")
                    .where(t.c.slot == task.slot)
                    .order_by(t.c.round)
                )
            }
            pages = self._pages(conn, task.document_id)
            self._audit(
                conn,
                AuditType.DOCUMENT_VIEWED,
                user,
                {"document": task.document_id, "task": task_id},
            )

        def state(row: Any) -> str:
            if row.state in ("done", "cancelled"):
                return "done"
            return "skipped" if row.skipped else "open"

        return KeyingForm(
            task.document_id,
            document.number,
            task.slot,
            [
                KeyingField(
                    f.name,
                    f.label.en,
                    f.label.bn,
                    f.page,
                    (f.region.x, f.region.y, f.region.width, f.region.height),
                    state(rows[f.name]),
                )
                for f in definition.fields
                if f.name in rows
            ],
            pages,
        )

    def form_page_for_task(
        self, tenant: TenantId, user: UserId, task_id: TaskId, number: int
    ) -> bytes:
        """One page of the form around a key task, for its holder (normalized; audited). Form
        pages only: cards and papers behind the form stay with supervisors."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._keying(conn, task_id, user)
            page = self._form_page(conn, task.document_id, number)
            if page is None:
                raise ReviewError(404, "not_found")
            self._audit(
                conn,
                AuditType.PAGE_VIEWED,
                user,
                {"page": page.page_id, "document": task.document_id, "task": task_id},
            )
        return self.store.get(tenant, page.normalized_key)

    # ---------------------------------------------------------------- internals

    def _keying(self, conn: Connection, task_id: TaskId, user: UserId) -> Any:
        task = self.review.held(conn, task_id, user)
        if task.kind != "key":
            raise ReviewError(409, "task_not_held")
        return task

    def _definition(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId
    ) -> FormDefinition:
        doc = conn.execute(
            select(review_documents.c.form_id, review_documents.c.form_version).where(
                review_documents.c.document_id == document_id
            )
        ).one()
        definition = self.definitions.definition(tenant, doc.form_id, doc.form_version)
        if definition is None:
            raise ReviewError(409, "form_unavailable")
        return definition

    def _form_page(self, conn: Connection, document_id: DocumentId, number: int) -> Any:
        """The form page with this number, once its image is ready."""
        return next(
            (
                p
                for p in self.pages.for_document(conn, document_id)
                if p.form_page == number and p.role == "form_page" and p.normalized_key is not None
            ),
            None,
        )

    def _pages(self, conn: Connection, document_id: DocumentId) -> list[PageView]:
        return [
            PageView(p.page_id, p.form_page, p.record.width, p.record.height, p.homography)
            for p in sorted(
                self.pages.for_document(conn, document_id), key=lambda p: p.form_page or 0
            )
            if p.role == "form_page"
        ]

    def _adjudication(self, conn: Connection, task_id: TaskId, user: UserId) -> Any:
        task = conn.execute(select(review_tasks).where(review_tasks.c.id == task_id)).one_or_none()
        if task is None:
            raise ReviewError(404, "not_found")
        if task.kind != "adjudicate" or task.state != "leased" or task.holder != user:
            raise ReviewError(409, "task_not_held")
        return task

    def _document(self, conn: Connection, document_id: DocumentId) -> Any:
        try:
            return self.lifecycle.get(conn, document_id)
        except DocumentNotFoundError:
            raise ReviewError(404, "not_found") from None

    def _detail(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId
    ) -> DocumentDetail:
        document = self._document(conn, document_id)
        if document.form_id is None or document.form_version is None:
            raise ReviewError(409, "form_unknown")
        definition = self.definitions.definition(
            tenant, str(document.form_id), str(document.form_version)
        )
        if definition is None:
            raise ReviewError(409, "form_unavailable")
        review = conn.execute(
            select(review_documents).where(review_documents.c.document_id == document_id)
        ).one_or_none()
        rows = {
            r.field_name: r
            for r in conn.execute(
                select(review_fields).where(review_fields.c.document_id == document_id)
            )
        }
        finals = self.review.final_values(conn, tenant, document_id)
        t = review_tasks
        settled = {
            (r.field_name, r.round)
            for r in conn.execute(
                select(t.c.field_name, t.c.round).where(
                    t.c.document_id == document_id, t.c.kind != "key", t.c.state == "done"
                )
            )
        }
        fields = []
        for field in definition.fields:
            row = rows.get(field.name)
            written = finals.get(field.name, (None, None, None))[0]
            masked = isinstance(written, str) and is_masked(field.pii)
            fields.append(
                FieldView(
                    name=field.name,
                    label=field.label.en,
                    label_bn=field.label.bn,
                    page=field.page,
                    region=(
                        field.region.x,
                        field.region.y,
                        field.region.width,
                        field.region.height,
                    ),
                    type=field.type.value,
                    required=field.required,
                    pii=field.pii.value,
                    state="not_routed" if row is None else row.state,
                    value=mask(written, field.pii)
                    if masked and isinstance(written, str)
                    else written,
                    masked=masked,
                    mark=None if row is None else row.final_mark,
                    produced_by=None if row is None else row.produced_by,
                    decided=_decided(row, settled),
                    reading=None if row is None else row.proposal,
                    warnings=() if row is None else tuple(row.warnings),
                    round=1 if row is None else row.round,
                )
            )
        pages = self._pages(conn, document_id)
        return DocumentDetail(
            document_id,
            document.number,
            definition.form_id,
            definition.version,
            document.state.value,
            None if review is None else review.status,
            None if review is None else review.reason,
            () if review is None else tuple(review.warnings),
            fields,
            pages,
        )

    def _audit(
        self,
        conn: Connection,
        kind: AuditType,
        user: UserId,
        targets: dict[str, Any],
        reason: str | None = None,
    ) -> None:
        self.audit.append(
            conn, AuditEvent(kind, ActorKind.USER, actor=user, targets=targets, reason=reason)
        )


def _decided(row: Any, settled: set[tuple[str, int]]) -> str | None:
    if row is None or row.state != FieldState.FINAL.value:
        return None
    if (row.field_name, row.round) in settled:
        return "settled"
    return "agreed" if row.produced_by == "agreement" else "one"
