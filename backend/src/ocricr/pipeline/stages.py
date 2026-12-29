"""Page stages and assembly (Phase 1 plan §4.3, §5.5, §5.6; ADRs 0025, 0035).

``pipeline.qa`` → ``pipeline.preprocess`` → ``pipeline.identify`` per page, then
``pipeline.assemble`` per upload once every page is settled.

The page stages read page images written by the sandboxed decoder: PNGs encoded by our own code
and authenticated by the encrypted store, never the uploaded bytes themselves (ADR 0022).

A page settles as ``identified``, ``unidentified``, ``rejected`` or ``blank`` (properties of the
scan), or ``failed`` (the system gave up), each with a reason where it stopped. A page that
``needs_classification`` waits for a supervisor. Whichever stage settles the last page of an
upload queues its assembly.
"""

from __future__ import annotations

import io
import time
from collections.abc import Mapping
from typing import Any, Final

import numpy as np
from PIL import Image
from sqlalchemy import Connection, Engine, select, update

from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, DocumentId, PageId, TenantId, UploadId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import get_logger
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.pipeline.assembly import WAITING, AssemblyPage, assemble, ready
from ocricr.pipeline.catalog import CatalogPageNotFoundError, FormCatalog, find_page
from ocricr.pipeline.documents import DocumentLifecycle, TransactionalQueue
from ocricr.pipeline.identify import IdentifyOutcome, identify
from ocricr.pipeline.pages import PageRegistry, PageStatus, PageView
from ocricr.pipeline.quality import (
    DEFAULT_THRESHOLDS,
    Gray,
    QaOutcome,
    QaThresholds,
    assess,
    normalize,
)
from ocricr.pipeline.registration import register
from ocricr.pipeline.tables import pipeline_documents, pipeline_pages

log = get_logger(__name__)

QA_JOB: Final = "pipeline.qa"
PREPROCESS_JOB: Final = "pipeline.preprocess"
IDENTIFY_JOB: Final = "pipeline.identify"
ASSEMBLE_JOB: Final = "pipeline.assemble"
REGISTER_JOB: Final = "pipeline.register"
CROP_JOB: Final = "pipeline.crop"
REVIEW_JOB: Final = "review.route"
"""Queued when a document is extracted; handled by ``ocricr.review`` (ADR 0030)."""


EXPORT_JOB: Final = "export.deliver"
"""Queued when a document is verified; handled by ``ocricr.export`` (ADR 0032)."""
EXPORT_ATTEMPTS: Final = 10
"""Backoff 2 s doubling to 10 min: about 17 minutes of retries before the exception queue."""


def export_job(
    tenant: TenantId,
    document_id: DocumentId,
    generation: str | None = None,
    bulk: ChangeRequestId | None = None,
) -> JobSpec:
    """Deliver a verified document to its destinations. ``generation`` makes the key new when a
    failed export is retried; ``bulk`` delivers the deliveries of an approved bulk export."""
    key = f"{EXPORT_JOB}:{document_id}" + ("" if generation is None else f":{generation}")
    payload: dict[str, object] = {"document_id": document_id}
    if bulk is not None:
        key += f":bulk-{bulk}"
        payload["bulk"] = bulk
    return JobSpec(EXPORT_JOB, tenant, key, payload, max_attempts=EXPORT_ATTEMPTS)


def review_job(tenant: TenantId, document_id: DocumentId, generation: str | None = None) -> JobSpec:
    """``generation`` makes the key new when a document is routed again (ADR 0040)."""
    key = f"{REVIEW_JOB}:{document_id}" + ("" if generation is None else f":{generation}")
    return JobSpec(REVIEW_JOB, tenant, key, {"document_id": document_id})


DPI_MISMATCH: Final = 0.05
"""Relative difference between file DPI and registered scale that earns a warning."""


def page_job(kind: str, tenant: TenantId, page_id: PageId) -> JobSpec:
    return JobSpec(kind, tenant, f"{kind}:{page_id}", {"page_id": page_id})


def assemble_job(tenant: TenantId, upload_id: UploadId) -> JobSpec:
    return JobSpec(ASSEMBLE_JOB, tenant, f"{ASSEMBLE_JOB}:{upload_id}", {"upload_id": upload_id})


def assemble_if_ready(
    conn: Connection, queue: TransactionalQueue, tenant: TenantId, upload_id: UploadId
) -> bool:
    """Queue the upload's assembly if no page is still in progress. Call under ``lock_upload``."""
    statuses = conn.execute(
        select(pipeline_pages.c.status).where(pipeline_pages.c.upload_id == upload_id)
    ).scalars()
    if any(status in WAITING for status in statuses):
        return False
    queue.enqueue(assemble_job(tenant, upload_id), conn=conn)
    return True


def normalized_key(page: PageView) -> ObjectKey:
    return ObjectKey.of(
        "uploads", page.record.upload_id, "pages", f"{page.record.source_index:04d}-normalized.png"
    )


class _PageStage:
    engine: Engine
    store: ObjectStore
    queue: TransactionalQueue
    clock: Clock
    pages: PageRegistry

    def _page(self, ctx: JobContext) -> PageView:
        page_id = ctx.payload.get("page_id")
        if not isinstance(page_id, PageId):
            raise PermanentJobError(SafeStr("bad_payload"))
        with tenant_transaction(self.engine) as conn:
            return self.pages.get(conn, page_id)

    def _gray(self, ctx: JobContext, key: ObjectKey) -> Gray:
        data = self.store.get(ctx.tenant, key)
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            return np.asarray(image.convert("L"), dtype=np.uint8)

    def _settle(
        self,
        ctx: JobContext,
        page: PageView,
        expected: PageStatus,
        values: Mapping[str, Any],
        next_job: str | None = None,
    ) -> bool:
        """Move the page from ``expected``; queue ``next_job``, or assembly if it settled."""
        with tenant_transaction(self.engine) as conn:
            self.pages.lock_upload(conn, page.record.upload_id)
            changed = conn.execute(
                update(pipeline_pages)
                .where(
                    pipeline_pages.c.id == page.page_id,
                    pipeline_pages.c.status == expected.value,
                )
                .values(values)
            ).rowcount
            if changed and next_job is not None:
                self.queue.enqueue(page_job(next_job, ctx.tenant, page.page_id), conn=conn)
            elif changed:
                assemble_if_ready(conn, self.queue, ctx.tenant, page.record.upload_id)
        return bool(changed)

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        page = self._page(ctx)
        if page.status in (PageStatus.DECODED, PageStatus.CHECKED, PageStatus.PREPROCESSED):
            self._settle(
                ctx, page, page.status, {"status": PageStatus.FAILED.value, "reason": reason}
            )
            log.info("page.failed", page_id=page.page_id, reason=reason)


class QaHandler(_PageStage):
    """Measure quality; reject capture-standard violations; keep blank pages aside."""

    kind = QA_JOB

    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        queue: TransactionalQueue,
        clock: Clock,
        thresholds: QaThresholds = DEFAULT_THRESHOLDS,
    ) -> None:
        self.engine, self.store, self.queue, self.clock = engine, store, queue, clock
        self.pages = PageRegistry(clock)
        self.thresholds = thresholds

    def run(self, ctx: JobContext) -> None:
        page = self._page(ctx)
        if page.status is not PageStatus.DECODED:
            return  # checked by an earlier attempt
        started = time.perf_counter()
        gray = self._gray(ctx, page.record.image_key)
        result = assess(gray, page.record.dpi_x, page.record.source_bits, self.thresholds)
        status = {
            QaOutcome.CHECKED: PageStatus.CHECKED,
            QaOutcome.REJECTED: PageStatus.REJECTED,
            QaOutcome.BLANK: PageStatus.BLANK,
        }[result.outcome]
        self._settle(
            ctx,
            page,
            PageStatus.DECODED,
            {
                "status": status.value,
                "reason": result.reason,
                "qa_warnings": list(result.warnings),
                "skew_degrees": result.skew_degrees,
                "blur_score": result.blur_score,
                "ink_ratio": result.ink_ratio,
            },
            next_job=PREPROCESS_JOB if status is PageStatus.CHECKED else None,
        )
        log.info(
            "page.checked",
            page_id=page.page_id,
            status=status,
            reason=None if result.reason is None else SafeStr(result.reason),
            warnings=tuple(SafeStr(w) for w in result.warnings) or None,
            skew_degrees=result.skew_degrees,
            seconds=round(time.perf_counter() - started, 3),
        )


class PreprocessHandler(_PageStage):
    """Store the normalized grayscale page that identification and registration work on."""

    kind = PREPROCESS_JOB

    def __init__(
        self, engine: Engine, store: ObjectStore, queue: TransactionalQueue, clock: Clock
    ) -> None:
        self.engine, self.store, self.queue, self.clock = engine, store, queue, clock
        self.pages = PageRegistry(clock)

    def run(self, ctx: JobContext) -> None:
        page = self._page(ctx)
        if page.status is not PageStatus.CHECKED:
            return  # preprocessed by an earlier attempt, or not eligible
        gray = self._gray(ctx, page.record.image_key)
        flat = normalize(gray, page.record.dpi_x)
        out = io.BytesIO()
        Image.fromarray(flat, "L").save(out, format="PNG", compress_level=3)
        key = normalized_key(page)
        try:
            self.store.put(ctx.tenant, key, out.getvalue(), content_type="image/png")
        except ObjectExistsError:
            if self.store.head(ctx.tenant, key) is None:
                raise RetryableJobError(SafeStr("page_store_conflict")) from None
        self._settle(
            ctx,
            page,
            PageStatus.CHECKED,
            {"status": PageStatus.PREPROCESSED.value, "normalized_key": key.value},
            next_job=IDENTIFY_JOB,
        )
        log.info("page.preprocessed", page_id=page.page_id)


class IdentifyHandler(_PageStage):
    """QR code first, then template matching, against the published forms (ADR 0025)."""

    kind = IDENTIFY_JOB

    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        queue: TransactionalQueue,
        clock: Clock,
        catalog: FormCatalog,
    ) -> None:
        self.engine, self.store, self.queue, self.clock = engine, store, queue, clock
        self.pages = PageRegistry(clock)
        self.catalog = catalog

    def run(self, ctx: JobContext) -> None:
        page = self._page(ctx)
        if page.status is not PageStatus.PREPROCESSED or page.normalized_key is None:
            return  # identified by an earlier attempt
        gray = self._gray(ctx, page.normalized_key)
        result = identify(
            gray,
            page.record.dpi_x or 300.0,
            page.skew_degrees or 0.0,
            self.catalog.forms(ctx.tenant),
            black_and_white=page.record.source_bits == 1,
        )
        status = {
            IdentifyOutcome.IDENTIFIED: PageStatus.IDENTIFIED,
            IdentifyOutcome.UNIDENTIFIED: PageStatus.UNIDENTIFIED,
            IdentifyOutcome.NEEDS_CLASSIFICATION: PageStatus.NEEDS_CLASSIFICATION,
        }[result.outcome]
        self._settle(
            ctx,
            page,
            PageStatus.PREPROCESSED,
            {
                "status": status.value,
                "form_id": result.form_id,
                "form_version": result.form_version,
                "form_page": result.form_page,
                "identify_method": None if result.method is None else result.method.value,
                "identify_score": result.score,
            },
        )
        log.info(
            "page.identified",
            page_id=page.page_id,
            status=status,
            method=result.method,
            form_page=result.form_page,
            score=result.score,
        )


class AssembleHandler:
    """Group an upload's settled pages into documents and start each one (ADR 0025)."""

    kind = ASSEMBLE_JOB
    ACTOR: Final = SafeStr("job:pipeline.assemble")

    def __init__(
        self, engine: Engine, queue: TransactionalQueue, clock: Clock, catalog: FormCatalog
    ) -> None:
        self.engine, self.queue, self.clock, self.catalog = engine, queue, clock, catalog
        self.pages = PageRegistry(clock)
        self.lifecycle = DocumentLifecycle(queue, clock)

    def run(self, ctx: JobContext) -> None:
        upload_id = ctx.payload.get("upload_id")
        if not isinstance(upload_id, UploadId):
            raise PermanentJobError(SafeStr("bad_payload"))
        with tenant_transaction(self.engine) as conn:
            self.pages.lock_upload(conn, upload_id)
            views = self.pages.for_upload(conn, upload_id)
            if any(v.document_id is not None for v in views):
                return  # assembled by an earlier attempt
            # Each identified page's own version, even if retired since: never an empty set.
            required = {}
            for key in {(str(v.form[0]), str(v.form[1])) for v in views if v.form is not None}:
                form = self.catalog.form(ctx.tenant, *key)
                if form is not None:
                    required[key] = frozenset(p.number for p in form.definition.pages if p.required)
            pages = [
                AssemblyPage(
                    v.page_id,
                    v.record.source_index,
                    v.status.value,
                    None if v.form is None else (str(v.form[0]), str(v.form[1])),
                    v.form_page,
                )
                for v in views
            ]
            if not ready(pages):
                return  # a page is still in progress; its stage queues assembly again
            plans = assemble(pages, required)
            for plan in plans:
                self._start(conn, ctx.tenant, plan.form, plan.problem, plan.pages)
        log.info("upload.assembled", upload_id=upload_id, documents=len(plans))

    def _start(
        self,
        conn: Connection,
        tenant: TenantId,
        form: tuple[str, str] | None,
        problem: str | None,
        pages: list[tuple[PageId, Any, int | None]],
    ) -> None:
        document_id = DocumentId.new(self.clock)
        self.lifecycle.create(conn, document_id, actor=self.ACTOR)
        self.lifecycle.transition(conn, document_id, DocumentState.PREPROCESSED, actor=self.ACTOR)
        if problem is not None or form is None:
            self.lifecycle.transition(
                conn,
                document_id,
                DocumentState.IN_REVIEW,
                actor=self.ACTOR,
                reason=SafeStr(problem or "form_unknown"),
            )
        else:
            register = [
                JobSpec(
                    REGISTER_JOB,
                    tenant,
                    f"{REGISTER_JOB}:{page_id}",
                    {"page_id": page_id, "document_id": document_id},
                )
                for page_id, role, _ in pages
                if role == "form_page"
            ]
            self.lifecycle.transition(
                conn,
                document_id,
                DocumentState.CLASSIFIED,
                actor=self.ACTOR,
                form=(SafeStr(form[0]), SafeStr(form[1])),
                next_jobs=register,
            )
        for page_id, role, _ in pages:
            conn.execute(
                update(pipeline_pages)
                .where(pipeline_pages.c.id == page_id)
                .values(document_id=document_id, role=str(role))
            )


class RegisterHandler(_PageStage):
    """Align a form page to its template; send failures to manual alignment (ADR 0024)."""

    kind = REGISTER_JOB
    ACTOR: Final = SafeStr("job:pipeline.register")

    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        queue: TransactionalQueue,
        clock: Clock,
        catalog: FormCatalog,
    ) -> None:
        self.engine, self.store, self.queue, self.clock = engine, store, queue, clock
        self.pages = PageRegistry(clock)
        self.catalog = catalog
        self.lifecycle = DocumentLifecycle(queue, clock)

    def _document(self, ctx: JobContext) -> DocumentId:
        document_id = ctx.payload.get("document_id")
        if not isinstance(document_id, DocumentId):
            raise PermanentJobError(SafeStr("bad_payload"))
        return document_id

    def run(self, ctx: JobContext) -> None:
        page = self._page(ctx)
        document_id = self._document(ctx)
        if page.status is PageStatus.IDENTIFIED and page.normalized_key is not None:
            self._register(ctx, page, document_id)
        with tenant_transaction(self.engine) as conn:
            self._advance_document(conn, ctx.tenant, document_id)

    def _register(self, ctx: JobContext, page: PageView, document_id: DocumentId) -> None:
        if page.form is None or page.form_page is None or page.normalized_key is None:
            raise PermanentJobError(SafeStr("page_not_identified"))
        try:
            form, template = find_page(
                self.catalog, ctx.tenant, str(page.form[0]), str(page.form[1]), page.form_page
            )
        except CatalogPageNotFoundError:
            raise PermanentJobError(SafeStr("form_page_not_in_catalog")) from None
        page_def = next(p for p in form.definition.pages if p.number == page.form_page)
        dpi = page.record.dpi_x or 300.0
        result = register(
            self._gray(ctx, page.normalized_key),
            dpi,
            page.skew_degrees or 0.0,
            template.image,
            template.dpi,
            page_def,
            black_and_white=page.record.source_bits == 1,
        )
        warnings: list[str] = [str(w) for w in page.qa_warnings]
        if any(a.kind == "corner_mark" for a in page_def.anchors) and result.marks_found < 2:
            warnings.append("corner_marks_missing")
        if page.record.dpi_x and abs(result.measured_dpi / dpi - 1) > DPI_MISMATCH:
            warnings.append("resolution_mismatch")
        status = PageStatus.REGISTERED if result.accepted else PageStatus.ALIGNMENT_FAILED
        with tenant_transaction(self.engine) as conn:
            self._lock_document(conn, document_id)
            conn.execute(
                update(pipeline_pages)
                .where(
                    pipeline_pages.c.id == page.page_id,
                    pipeline_pages.c.status == PageStatus.IDENTIFIED.value,
                )
                .values(
                    status=status.value,
                    reason=None if result.accepted else "alignment_failed",
                    qa_warnings=warnings,
                    homography=[float(v) for v in result.homography.ravel()],
                    alignment_method=result.method.value,
                    alignment_agreement=result.agreement,
                    alignment_residual_mm=result.mark_residual_mm,
                    marks_found=result.marks_found,
                    measured_dpi=result.measured_dpi,
                )
            )
        log.info(
            "page.registered",
            page_id=page.page_id,
            status=status,
            method=result.method,
            agreement=result.agreement,
            marks_found=result.marks_found,
        )

    @staticmethod
    def _lock_document(conn: Connection, document_id: DocumentId) -> None:
        conn.execute(
            select(pipeline_documents.c.id)
            .where(pipeline_documents.c.id == document_id)
            .with_for_update()
        ).one_or_none()

    def _advance_document(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId
    ) -> None:
        """Last form page done: crop the document, or send it to manual alignment."""
        self._lock_document(conn, document_id)
        if self.lifecycle.get(conn, document_id).state is not DocumentState.CLASSIFIED:
            return  # already moved on
        statuses = [
            PageStatus(s)
            for s in conn.execute(
                select(pipeline_pages.c.status).where(
                    pipeline_pages.c.document_id == document_id,
                    pipeline_pages.c.role == "form_page",
                )
            ).scalars()
        ]
        if PageStatus.IDENTIFIED in statuses:
            return  # another form page is still being registered
        if PageStatus.REGISTERED in statuses and all(s is PageStatus.REGISTERED for s in statuses):
            self.queue.enqueue(
                JobSpec(
                    CROP_JOB, tenant, f"{CROP_JOB}:{document_id}", {"document_id": document_id}
                ),
                conn=conn,
            )
            return
        reason = "alignment_failed" if PageStatus.ALIGNMENT_FAILED in statuses else "page_failed"
        self.lifecycle.transition(
            conn, document_id, DocumentState.IN_REVIEW, actor=self.ACTOR, reason=SafeStr(reason)
        )

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        page = self._page(ctx)
        document_id = self._document(ctx)
        with tenant_transaction(self.engine) as conn:
            self._lock_document(conn, document_id)
            conn.execute(
                update(pipeline_pages)
                .where(
                    pipeline_pages.c.id == page.page_id,
                    pipeline_pages.c.status == PageStatus.IDENTIFIED.value,
                )
                .values(status=PageStatus.FAILED.value, reason=reason)
            )
            self.lifecycle.route_failure(conn, document_id, reason=reason, actor=self.ACTOR)
        log.info("page.failed", page_id=page.page_id, reason=reason)
