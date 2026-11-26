"""Page stages: ``pipeline.qa`` and ``pipeline.preprocess`` (Phase 1 plan §4.3, §5.5; ADR 0035).

Both read page images written by the sandboxed decoder: PNGs encoded by our own code and
authenticated by the encrypted store, never the uploaded bytes themselves (ADR 0022).

Every page ends ``preprocessed`` (and goes on to ``pipeline.identify``), ``rejected`` or ``blank``
(a property of the scan), or ``failed`` (the system gave up), each with a reason where it stopped.
"""

from __future__ import annotations

import io
import time
from typing import Final

import numpy as np
from PIL import Image
from sqlalchemy import Engine, update

from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import PageId, TenantId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import get_logger
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.pipeline.documents import TransactionalQueue
from ocricr.pipeline.pages import PageRegistry, PageStatus, PageView
from ocricr.pipeline.quality import (
    DEFAULT_THRESHOLDS,
    Gray,
    QaOutcome,
    QaThresholds,
    assess,
    normalize,
)
from ocricr.pipeline.tables import pipeline_pages

log = get_logger(__name__)

QA_JOB: Final = "pipeline.qa"
PREPROCESS_JOB: Final = "pipeline.preprocess"
IDENTIFY_JOB: Final = "pipeline.identify"


def page_job(kind: str, tenant: TenantId, page_id: PageId) -> JobSpec:
    return JobSpec(kind, tenant, f"{kind}:{page_id}", {"page_id": page_id})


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

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        page = self._page(ctx)
        if page.status in (PageStatus.DECODED, PageStatus.CHECKED):
            with tenant_transaction(self.engine) as conn:
                conn.execute(
                    update(pipeline_pages)
                    .where(pipeline_pages.c.id == page.page_id)
                    .values(status=PageStatus.FAILED.value, reason=reason)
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
        with tenant_transaction(self.engine) as conn:
            changed = conn.execute(
                update(pipeline_pages)
                .where(
                    pipeline_pages.c.id == page.page_id,
                    pipeline_pages.c.status == PageStatus.DECODED.value,
                )
                .values(
                    status=status.value,
                    reason=result.reason,
                    qa_warnings=list(result.warnings),
                    skew_degrees=result.skew_degrees,
                    blur_score=result.blur_score,
                    ink_ratio=result.ink_ratio,
                )
            ).rowcount
            if changed and status is PageStatus.CHECKED:
                self.queue.enqueue(page_job(PREPROCESS_JOB, ctx.tenant, page.page_id), conn=conn)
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
        with tenant_transaction(self.engine) as conn:
            changed = conn.execute(
                update(pipeline_pages)
                .where(
                    pipeline_pages.c.id == page.page_id,
                    pipeline_pages.c.status == PageStatus.CHECKED.value,
                )
                .values(status=PageStatus.PREPROCESSED.value, normalized_key=key.value)
            ).rowcount
            if changed:
                self.queue.enqueue(page_job(IDENTIFY_JOB, ctx.tenant, page.page_id), conn=conn)
        log.info("page.preprocessed", page_id=page.page_id)
