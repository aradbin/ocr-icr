"""Decoded pages: registration and lookup (Phase 1 plan §4.3, §7).

A page is registered once per ``(upload, position)``. Registration is idempotent, so a retried
decode job that registers the same pages again changes nothing.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import Connection, Row, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.ids import DocumentId, PageId, UploadId
from ocricr.core.safe import SafeStr
from ocricr.core.storage import ObjectKey
from ocricr.core.tenancy import require_tenant
from ocricr.pipeline.tables import PENDING_PAGE_STATES, pipeline_pages


class PageNotFoundError(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class PageRecord:
    upload_id: UploadId
    source_index: int
    image_key: ObjectKey
    sha256: str
    width: int
    height: int
    mode: str
    source_bits: int
    dpi_x: float | None
    dpi_y: float | None


class PageStatus(StrEnum):
    DECODED = "decoded"
    CHECKED = "checked"
    PREPROCESSED = "preprocessed"
    IDENTIFIED = "identified"
    UNIDENTIFIED = "unidentified"
    NEEDS_CLASSIFICATION = "needs_classification"
    REGISTERED = "registered"
    ALIGNMENT_FAILED = "alignment_failed"
    REJECTED = "rejected"
    BLANK = "blank"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class PageView:
    page_id: PageId
    record: PageRecord
    document_id: DocumentId | None
    status: PageStatus
    reason: SafeStr | None
    qa_warnings: tuple[SafeStr, ...]
    skew_degrees: float | None
    blur_score: float | None
    ink_ratio: float | None
    normalized_key: ObjectKey | None
    form: tuple[SafeStr, SafeStr] | None = None
    """(form ID, version) once identified."""
    form_page: int | None = None
    identify_method: SafeStr | None = None
    identify_score: float | None = None
    role: SafeStr | None = None
    homography: tuple[float, ...] | None = None
    """Template mm → page px, row-major 3x3, once registered."""
    alignment_method: SafeStr | None = None
    alignment_agreement: float | None = None


def homography_tag(values: Sequence[float]) -> str:
    """A short, stable digest of a homography (row-major)."""
    text = ",".join(f"{v:.9g}" for v in values)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class PageRegistry:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def register(self, conn: Connection, record: PageRecord) -> PageId:
        """Register a decoded page, or return the page already registered at this position."""
        inserted = conn.execute(
            pg_insert(pipeline_pages)
            .values(
                id=PageId.new(self._clock),
                tenant_id=require_tenant(),
                upload_id=record.upload_id,
                source_index=record.source_index,
                image_key=record.image_key.value,
                sha256=record.sha256,
                width=record.width,
                height=record.height,
                mode=record.mode,
                source_bits=record.source_bits,
                dpi_x=record.dpi_x,
                dpi_y=record.dpi_y,
                created_at=self._clock.now(),
            )
            .on_conflict_do_nothing(index_elements=["upload_id", "source_index"])
            .returning(pipeline_pages.c.id)
        ).scalar_one_or_none()
        if inserted is not None:
            return inserted  # type: ignore[no-any-return]
        return conn.execute(  # type: ignore[no-any-return]
            select(pipeline_pages.c.id).where(
                pipeline_pages.c.upload_id == record.upload_id,
                pipeline_pages.c.source_index == record.source_index,
            )
        ).scalar_one()

    def get(self, conn: Connection, page_id: PageId) -> PageView:
        row = conn.execute(
            select(pipeline_pages).where(pipeline_pages.c.id == page_id)
        ).one_or_none()
        if row is None:
            raise PageNotFoundError("page not found")
        return self._view(row)

    def lock_upload(self, conn: Connection, upload_id: UploadId) -> None:
        """Lock every page of an upload, in a fixed order, for the rest of the transaction.

        Stages that settle a page take this lock first, so the last one to finish sees every other
        page settled and queues assembly exactly once, and concurrent stages never deadlock.
        """
        conn.execute(
            select(pipeline_pages.c.id)
            .where(pipeline_pages.c.upload_id == upload_id)
            .order_by(pipeline_pages.c.id)
            .with_for_update()
        ).all()

    def for_upload(self, conn: Connection, upload_id: UploadId) -> list[PageView]:
        rows = conn.execute(
            select(pipeline_pages)
            .where(pipeline_pages.c.upload_id == upload_id)
            .order_by(pipeline_pages.c.source_index)
        ).all()
        return [self._view(r) for r in rows]

    @staticmethod
    def pending(conn: Connection) -> int:
        """Pages of the tenant still on their way to a document or a final status (quota)."""
        count: int = conn.execute(
            select(func.count())
            .select_from(pipeline_pages)
            .where(pipeline_pages.c.status.in_(PENDING_PAGE_STATES))
        ).scalar_one()
        return count

    def for_document(self, conn: Connection, document_id: DocumentId) -> list[PageView]:
        rows = conn.execute(
            select(pipeline_pages)
            .where(pipeline_pages.c.document_id == document_id)
            .order_by(pipeline_pages.c.upload_id, pipeline_pages.c.source_index)
        ).all()
        return [self._view(r) for r in rows]

    @staticmethod
    def _view(r: Row[Any]) -> PageView:
        record = PageRecord(
            r.upload_id,
            r.source_index,
            ObjectKey(r.image_key),
            r.sha256,
            r.width,
            r.height,
            r.mode,
            r.source_bits,
            r.dpi_x,
            r.dpi_y,
        )
        return PageView(
            r.id,
            record,
            r.document_id,
            PageStatus(r.status),
            None if r.reason is None else SafeStr(r.reason),
            tuple(SafeStr(w) for w in r.qa_warnings or ()),
            r.skew_degrees,
            r.blur_score,
            r.ink_ratio,
            None if r.normalized_key is None else ObjectKey(r.normalized_key),
            None if r.form_id is None else (SafeStr(r.form_id), SafeStr(r.form_version)),
            r.form_page,
            None if r.identify_method is None else SafeStr(r.identify_method),
            r.identify_score,
            None if r.role is None else SafeStr(r.role),
            None if r.homography is None else tuple(r.homography),
            None if r.alignment_method is None else SafeStr(r.alignment_method),
            r.alignment_agreement,
        )
