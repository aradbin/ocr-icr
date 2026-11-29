"""The pipeline part of a document's canonical result (Phase 1 plan §7; ADR 0032).

The result is assembled from the tables rather than stored as one blob, so state changes stay
transactional and queryable. This reads what ``pipeline`` owns: the document, its history, pages,
stage runs and field locations. No personal data: page images stay in the object store, by key.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, select

from ocricr.core.ids import DocumentId, PageId
from ocricr.pipeline.documents import DocumentEvent, DocumentLifecycle, DocumentView
from ocricr.pipeline.pages import PageRegistry, PageView
from ocricr.pipeline.tables import pipeline_field_crops, pipeline_stage_runs


@dataclass(frozen=True, slots=True)
class CropLocation:
    page_id: PageId
    quad: tuple[float, ...]
    """Four corners clockwise from top-left in page pixels: x0, y0, ..., x3, y3."""


@dataclass(frozen=True, slots=True)
class StageRunRecord:
    stage: str
    component: str
    component_version: str
    started_at: datetime
    finished_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    document: DocumentView
    events: tuple[DocumentEvent, ...]
    pages: tuple[PageView, ...]
    stage_runs: tuple[StageRunRecord, ...]
    """Successful runs only, in order."""
    crops: dict[str, CropLocation]
    """Field name -> where the field was cropped."""


def document_record(
    conn: Connection, lifecycle: DocumentLifecycle, pages: PageRegistry, document_id: DocumentId
) -> DocumentRecord:
    """Raises ``DocumentNotFoundError``. Run in the tenant's transaction."""
    document = lifecycle.get(conn, document_id)
    runs = tuple(
        StageRunRecord(r.stage, r.component, r.component_version, r.started_at, r.finished_at)
        for r in conn.execute(
            select(pipeline_stage_runs)
            .where(
                pipeline_stage_runs.c.document_id == document_id,
                pipeline_stage_runs.c.outcome == "succeeded",
            )
            .order_by(pipeline_stage_runs.c.started_at, pipeline_stage_runs.c.id)
        ).all()
    )
    crops = {
        r.field_name: CropLocation(r.page_id, tuple(r.quad))
        for r in conn.execute(
            select(
                pipeline_field_crops.c.field_name,
                pipeline_field_crops.c.page_id,
                pipeline_field_crops.c.quad,
            ).where(pipeline_field_crops.c.document_id == document_id)
        ).all()
    }
    return DocumentRecord(
        document,
        tuple(lifecycle.history(conn, document_id)),
        tuple(pages.for_document(conn, document_id)),
        runs,
        crops,
    )
