"""What waits for a supervisor in the pipeline (Phase 1 plan §5.14; ADR 0040).

Read-only views for the supervisor screens, oldest first: documents the pipeline stopped with a
reason (``in_review`` with ``form_unknown``, ``page_missing``, ``alignment_failed``, ...) or that
failed, and pages waiting for classification. Newest first: pages refused (QA: ``bitonal_scan``,
``resolution_too_low``) or failed before they joined a document, which no other queue shows.
``page_outcomes`` tells the person who uploaded a file what became of its pages.
Callers run them in a tenant transaction.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    ColumnElement,
    Connection,
    Select,
    and_,
    any_,
    func,
    literal,
    or_,
    select,
    text,
)

from ocricr.core.db import keyset_after
from ocricr.core.ids import DocumentId, PageId, UploadId
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.pipeline.pages import PageStatus
from ocricr.pipeline.quality import BITONAL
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
class RefusedPage:
    page_id: PageId
    upload_id: UploadId
    status: PageStatus
    reason: SafeStr | None
    since: datetime


_REFUSED_PAGE = and_(
    pipeline_pages.c.status.in_([PageStatus.REJECTED.value, PageStatus.FAILED.value]),
    pipeline_pages.c.document_id.is_(None),  # pages of a document show with their document
)


def refused_pages(
    conn: Connection, since: datetime, after: tuple[datetime, PageId] | None, limit: int
) -> list[RefusedPage]:
    """Pages refused or failed outside any document since ``since``, newest first."""
    p = pipeline_pages
    query = select(p.c.id, p.c.upload_id, p.c.status, p.c.reason, p.c.created_at).where(
        _REFUSED_PAGE, p.c.created_at >= since
    )
    if after is not None:
        query = query.where(keyset_after(p.c.created_at, p.c.id, after, descending=True))
    rows = conn.execute(query.order_by(p.c.created_at.desc(), p.c.id.desc()).limit(limit)).all()
    return [
        RefusedPage(
            r.id,
            r.upload_id,
            PageStatus(r.status),
            None if r.reason is None else SafeStr(r.reason),
            r.created_at,
        )
        for r in rows
    ]


def refused_page_count(conn: Connection, since: datetime) -> tuple[int, datetime | None]:
    p = pipeline_pages
    row = conn.execute(
        select(func.count(), func.min(p.c.created_at)).where(_REFUSED_PAGE, p.c.created_at >= since)
    ).one()
    return int(row[0]), row[1]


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


@dataclass(frozen=True, slots=True)
class ListedDocument:
    document_id: DocumentId
    number: int
    state: DocumentState
    reason: SafeStr | None
    form_id: SafeStr | None
    form_version: SafeStr | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentFilter:
    """Which documents to list: those in ``states``, those the pipeline ``stopped``, or those
    whose ID ``among`` selects (another module's view of them). With none of them: every one."""

    states: Collection[DocumentState] = ()
    stopped: bool = False
    among: Select[tuple[DocumentId]] | None = None
    uploads: Select[tuple[UploadId]] | None = None
    """Only documents made from these uploads, whatever else is asked."""
    number: int | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        anyone: list[ColumnElement[bool]] = []
        if self.states:
            anyone.append(_D.c.state.in_([s.value for s in self.states]))
        if self.stopped:
            anyone.append(_STOPPED)
        if self.among is not None:
            anyone.append(_D.c.id.in_(self.among))
        found = [or_(*anyone)] if anyone else []
        if self.uploads is not None:
            p = pipeline_pages
            found.append(
                _D.c.id.in_(select(p.c.document_id).where(p.c.upload_id.in_(self.uploads)))
            )
        if self.number is not None:
            found.append(_D.c.number == self.number)
        return found

    def ids(self) -> Select[tuple[DocumentId]]:
        """Selects these documents, to limit another module's query to them."""
        return select(_D.c.id).where(*self.conditions())


def list_documents(
    conn: Connection, which: DocumentFilter, after: int | None, limit: int
) -> list[ListedDocument]:
    """Documents, newest (highest number) first; ``after`` is the last number already listed."""
    query = select(_D).where(*which.conditions())
    if after is not None:
        query = query.where(_D.c.number < after)
    rows = conn.execute(query.order_by(_D.c.number.desc()).limit(limit)).all()
    return [
        ListedDocument(
            r.id,
            r.number,
            DocumentState(r.state),
            None if r.reason is None else SafeStr(r.reason),
            None if r.form_id is None else SafeStr(r.form_id),
            None if r.form_version is None else SafeStr(r.form_version),
            r.created_at,
            r.updated_at,
        )
        for r in rows
    ]


def count_documents(conn: Connection, which: DocumentFilter) -> int:
    count: int = conn.execute(
        select(func.count()).select_from(_D).where(*which.conditions())
    ).scalar_one()
    return count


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


class PageOutcome(StrEnum):
    """What became of an uploaded page, for the person who uploaded it."""

    PROCESSING = "processing"
    ACCEPTED = "accepted"
    """On its way as part of a document: being reviewed, or already verified. With the reason
    ``bitonal_scan``, its values are more often read wrongly."""
    SUPERVISOR = "supervisor"
    """Waits for a supervisor's decision."""
    REFUSED = "refused"
    BLANK = "blank"


@dataclass(frozen=True, slots=True)
class PageOutcomeCount:
    outcome: PageOutcome
    reason: SafeStr | None
    count: int


_MOVING_DOCUMENTS = frozenset(
    {DocumentState.RECEIVED, DocumentState.PREPROCESSED, DocumentState.CLASSIFIED}
)


def _outcome(
    status: PageStatus,
    reason: str | None,
    state: DocumentState | None,
    stopped: str | None,
    bitonal: bool,
) -> tuple[PageOutcome, str | None]:
    """``state`` and ``stopped`` are the page's document's state and reason, if it has one."""
    if status is PageStatus.BLANK:
        return PageOutcome.BLANK, None
    if status in (PageStatus.REJECTED, PageStatus.FAILED):
        return PageOutcome.REFUSED, reason
    if status is PageStatus.NEEDS_CLASSIFICATION:
        return PageOutcome.SUPERVISOR, "needs_classification"
    if state is None or state in _MOVING_DOCUMENTS:
        return PageOutcome.PROCESSING, None
    if state is DocumentState.REJECTED:
        return PageOutcome.REFUSED, stopped
    if state is DocumentState.FAILED or (state is DocumentState.IN_REVIEW and stopped is not None):
        return PageOutcome.SUPERVISOR, stopped
    return PageOutcome.ACCEPTED, BITONAL if bitonal else None


def page_outcomes(
    conn: Connection, uploads: Collection[UploadId]
) -> dict[UploadId, list[PageOutcomeCount]]:
    """How many pages of each upload ended how, and why. Uploads without pages are left out."""
    if not uploads:
        return {}
    p = pipeline_pages
    bitonal = func.coalesce(literal(BITONAL) == any_(p.c.qa_warnings), False).label("bitonal")
    rows = conn.execute(
        select(
            p.c.upload_id, p.c.status, p.c.reason, _D.c.state, _D.c.reason, bitonal, func.count()
        )
        .select_from(p.outerjoin(_D, _D.c.id == p.c.document_id))
        .where(p.c.upload_id.in_(uploads))
        .group_by(p.c.upload_id, p.c.status, p.c.reason, _D.c.state, _D.c.reason, text("bitonal"))
    ).all()
    counts: dict[UploadId, Counter[tuple[PageOutcome, str | None]]] = {}
    for upload_id, status, reason, state, stopped, is_bitonal, count in rows:
        outcome = _outcome(
            PageStatus(status),
            reason,
            None if state is None else DocumentState(state),
            stopped,
            is_bitonal,
        )
        counts.setdefault(upload_id, Counter())[outcome] += count
    order = list(PageOutcome)
    return {
        upload_id: [
            PageOutcomeCount(outcome, None if reason is None else SafeStr(reason), count)
            for (outcome, reason), count in sorted(
                found.items(), key=lambda item: (order.index(item[0][0]), item[0][1] or "")
            )
        ]
        for upload_id, found in counts.items()
    }
