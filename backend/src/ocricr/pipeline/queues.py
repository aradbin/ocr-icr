"""What waits for a supervisor in the pipeline (Phase 1 plan §5.14; ADR 0040).

Read-only views for the supervisor screens, oldest first: documents the pipeline stopped with a
reason (``in_review`` with ``form_unknown``, ``page_missing``, ``alignment_failed``, ...) or that
failed, and pages waiting for classification. Callers run them in a tenant transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, and_, func, or_, select

from ocricr.core.db import keyset_after
from ocricr.core.ids import DocumentId, PageId, UploadId
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.pipeline.pages import PageStatus
from ocricr.pipeline.tables import pipeline_documents, pipeline_pages

_D = pipeline_documents
_STOPPED = or_(
    and_(_D.c.state == DocumentState.IN_REVIEW.value, _D.c.reason.is_not(None)),
    _D.c.state == DocumentState.FAILED.value,
)


@dataclass(frozen=True, slots=True)
class StoppedDocument:
    document_id: DocumentId
    state: DocumentState
    reason: SafeStr | None
    since: datetime


@dataclass(frozen=True, slots=True)
class StateCount:
    state: DocumentState
    reason: SafeStr | None
    count: int
    oldest: datetime


@dataclass(frozen=True, slots=True)
class WaitingPage:
    page_id: PageId
    upload_id: UploadId
    reason: SafeStr | None
    since: datetime


def stopped_documents(
    conn: Connection, after: tuple[datetime, DocumentId] | None, limit: int
) -> list[StoppedDocument]:
    """Documents the pipeline stopped for a person, or that failed; oldest first."""
    query = select(_D.c.id, _D.c.state, _D.c.reason, _D.c.updated_at).where(_STOPPED)
    if after is not None:
        query = query.where(keyset_after(_D.c.updated_at, _D.c.id, after))
    rows = conn.execute(query.order_by(_D.c.updated_at, _D.c.id).limit(limit)).all()
    return [
        StoppedDocument(
            r.id,
            DocumentState(r.state),
            None if r.reason is None else SafeStr(r.reason),
            r.updated_at,
        )
        for r in rows
    ]


def document_counts(conn: Connection) -> list[StateCount]:
    """Documents per state (and reason, where the pipeline stopped them), with the oldest."""
    rows = conn.execute(
        select(_D.c.state, _D.c.reason, func.count(), func.min(_D.c.updated_at))
        .where(_D.c.state.not_in([DocumentState.EXPORTED.value, DocumentState.REJECTED.value]))
        .group_by(_D.c.state, _D.c.reason)
        .order_by(_D.c.state, _D.c.reason.nulls_first())
    ).all()
    return [
        StateCount(DocumentState(r[0]), SafeStr(r[1]) if r[1] else None, int(r[2]), r[3])
        for r in rows
    ]


def waiting_pages(
    conn: Connection, after: tuple[datetime, PageId] | None, limit: int
) -> list[WaitingPage]:
    """Pages waiting for a supervisor to classify them; oldest first."""
    p = pipeline_pages
    query = select(p.c.id, p.c.upload_id, p.c.reason, p.c.created_at).where(
        p.c.status == PageStatus.NEEDS_CLASSIFICATION.value
    )
    if after is not None:
        query = query.where(keyset_after(p.c.created_at, p.c.id, after))
    rows = conn.execute(query.order_by(p.c.created_at, p.c.id).limit(limit)).all()
    return [
        WaitingPage(
            r.id, r.upload_id, None if r.reason is None else SafeStr(r.reason), r.created_at
        )
        for r in rows
    ]


def waiting_page_count(conn: Connection) -> tuple[int, datetime | None]:
    p = pipeline_pages
    row = conn.execute(
        select(func.count(), func.min(p.c.created_at)).where(
            p.c.status == PageStatus.NEEDS_CLASSIFICATION.value
        )
    ).one()
    return int(row[0]), row[1]
