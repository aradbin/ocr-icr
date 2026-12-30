"""Supervision API: queues, exceptions, decisions, reassignment (Phase 1 plan §5.14; ADR 0040).

- ``GET /supervision/overview`` (``queue.manage``): counts and oldest per queue and state.
- ``GET /supervision/reading?days=1..7`` (``queue.manage``): how the computer's readings compare
  with the final values, per field type and critical field. Counts only.
- ``GET /supervision/exceptions?queue=review|documents|classification|uploads``
  (``exception.handle``): what waits for a person, with its reason; oldest first (uploads: newest
  first, last 30 days). Cursor pagination.
- ``POST /supervision/documents/{id}/decision`` (``exception.handle``): ``rekey``, ``accept`` or
  ``reject`` (with a reason code).
- ``GET /supervision/tasks`` and ``POST /supervision/tasks/{id}/release`` (``queue.manage``):
  live leases, and taking one back; ``POST /supervision/documents/{id}/priority``.
- ``GET /supervision/documents/{id}``, ``/history`` and ``POST .../reveal``, ``.../download``
  (``document.view``): the document's values, what happened to it, and one finished form as a file
  (ADR 0049).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ocricr.api.auth import require_recent_auth
from ocricr.api.db import transaction
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.review_routes import DocumentOut, document_out
from ocricr.api.security import Principal, requires
from ocricr.core.ids import DocumentId, EntityId, PageId, TaskId, UploadId, UserId
from ocricr.core.permissions import Permission
from ocricr.export.api import DownloadError, DownloadFormat, Downloads, downloads
from ocricr.pipeline.api import Classification, PageKind
from ocricr.review.api import (
    Decision,
    DocumentViews,
    PageWork,
    RejectReason,
    ReviewError,
    Supervision,
)

router = APIRouter(prefix="/supervision", tags=["supervision"])

Queue = Literal["review", "documents", "classification", "uploads", "pages"]


class CountOut(BaseModel):
    queue: str
    state: str | None
    count: int
    oldest: datetime | None


class StateCountOut(BaseModel):
    state: str
    reason: str | None
    count: int
    oldest: datetime


class OverviewOut(BaseModel):
    tasks: list[CountOut]
    review_exceptions: list[CountOut]
    documents: list[StateCountOut]
    classification: CountOut
    refused_uploads: CountOut
    refused_pages: CountOut


class ExceptionOut(BaseModel):
    queue: Queue
    id: str
    """A document ID (review, documents), a page ID (classification, pages) or an upload ID
    (uploads)."""
    state: str | None
    reason: str | None
    since: datetime


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    reason: RejectReason | None = None
    """Required to reject, refused otherwise."""


class DecisionOut(BaseModel):
    status: str


class LeaseOut(BaseModel):
    id: str
    kind: str
    document_id: str
    field_name: str
    holder: str
    leased_at: datetime
    lease_expires_at: datetime


class PriorityIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: int = Field(ge=0, le=9)


class PriorityOut(BaseModel):
    tasks: int


def _service(request: Request) -> Supervision:
    service: Supervision | None = request.app.state.supervision
    if service is None:
        raise ApiError(503, "not_ready")
    return service


def _user(principal: Principal) -> UserId:
    if not isinstance(principal.subject, UserId):
        raise ApiError(403, "forbidden")
    return principal.subject


def _id[T: EntityId](kind: type[T], text: str) -> T:
    try:
        return kind.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


def _after[T: EntityId](params: PageParams, kind: type[T]) -> tuple[datetime, T] | None:
    if params.after is None:
        return None
    if len(params.after) != 2:
        raise ApiError(400, "invalid_cursor")
    try:
        return datetime.fromisoformat(str(params.after[0])), kind.parse(str(params.after[1]))
    except ValueError:
        raise ApiError(400, "invalid_cursor") from None


def _error(exc: ReviewError) -> ApiError:
    return ApiError(exc.status, exc.code)


@router.get("/overview")
def overview(
    request: Request, principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)]
) -> OverviewOut:
    view = _service(request).overview(principal.tenant)

    def count(c: object) -> CountOut:
        return CountOut.model_validate(c, from_attributes=True)

    return OverviewOut(
        tasks=[count(c) for c in view.tasks],
        review_exceptions=[count(c) for c in view.review_exceptions],
        documents=[
            StateCountOut(state=d.state.value, reason=d.reason, count=d.count, oldest=d.oldest)
            for d in view.documents
        ],
        classification=count(view.classification),
        refused_uploads=count(view.refused_uploads),
        refused_pages=count(view.refused_pages),
    )


class ReadingOut(BaseModel):
    fields: int
    """Final values."""
    right: int
    """Read by the computer, equal to the final value."""
    wrong: int
    unread: int
    """The computer read nothing: people entered the value."""


class TypeReadingOut(ReadingOut):
    type: str


class CriticalReadingOut(ReadingOut):
    form_id: str
    label: str
    label_bn: str | None


class ReadingReportOut(BaseModel):
    documents: int
    """Forms finished in the window."""
    types: list[TypeReadingOut]
    critical: list[CriticalReadingOut]


@router.get("/reading")
def reading(
    request: Request,
    principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)],
    days: Annotated[int, Query(ge=1, le=7)] = 1,
) -> ReadingReportOut:
    """How well the computer read the forms finished in the last days: counts, never a value."""
    view = _service(request).reading(principal.tenant, days)

    def counts(a: Any) -> dict[str, int]:
        return {
            "fields": a.fields,
            "right": a.right,
            "wrong": a.read - a.right,
            "unread": a.fields - a.read,
        }

    return ReadingReportOut(
        documents=view.documents,
        types=[TypeReadingOut(type=a.group, **counts(a)) for a in view.by_type],
        critical=[
            CriticalReadingOut(form_id=a.form_id, label=a.label, label_bn=a.label_bn, **counts(a))
            for a in view.critical
        ],
    )


@router.get("/exceptions")
def exceptions(
    request: Request,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
    params: Annotated[PageParams, Depends(page_params)],
    queue: Annotated[Queue, Query()] = "review",
) -> Page[ExceptionOut]:
    service, tenant, limit = _service(request), principal.tenant, params.limit + 1
    items: list[ExceptionOut]
    if queue == "review":
        rows = service.review_exceptions(tenant, _after(params, DocumentId), limit)
        items = [
            ExceptionOut(
                queue=queue, id=str(r.document_id), state=None, reason=r.reason, since=r.since
            )
            for r in rows
        ]
    elif queue == "documents":
        stopped = service.stopped_documents(tenant, _after(params, DocumentId), limit)
        items = [
            ExceptionOut(
                queue=queue,
                id=str(d.document_id),
                state=d.state.value,
                reason=d.reason,
                since=d.since,
            )
            for d in stopped
        ]
    elif queue == "classification":
        pages = service.waiting_pages(tenant, _after(params, PageId), limit)
        items = [
            ExceptionOut(queue=queue, id=str(p.page_id), state=None, reason=p.reason, since=p.since)
            for p in pages
        ]
    elif queue == "pages":
        refused = service.refused_pages(tenant, _after(params, PageId), limit)
        items = [
            ExceptionOut(
                queue=queue, id=str(p.page_id), state=p.status.value, reason=p.reason, since=p.since
            )
            for p in refused
        ]
    else:
        uploads = service.refused_uploads(tenant, _after(params, UploadId), limit)
        items = [
            ExceptionOut(
                queue=queue,
                id=str(u.upload_id),
                state=u.status.value,
                reason=u.reason,
                since=u.since,
            )
            for u in uploads
        ]
    return params.page(items, lambda e: (e.since.isoformat(), e.id))


@router.post("/documents/{document_id}/decision")
def decide(
    request: Request,
    document_id: str,
    body: DecisionIn,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> DecisionOut:
    try:
        status = _service(request).decide(
            principal.tenant,
            _user(principal),
            _id(DocumentId, document_id),
            body.decision,
            body.reason,
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return DecisionOut(status=status)


@router.get("/tasks")
def leased_tasks(
    request: Request,
    principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)],
    params: Annotated[PageParams, Depends(page_params)],
) -> Page[LeaseOut]:
    rows = _service(request).leased_tasks(
        principal.tenant, _after(params, TaskId), params.limit + 1
    )
    items = [
        LeaseOut(
            id=str(r.task_id),
            kind=r.kind,
            document_id=str(r.document_id),
            field_name=r.field_name,
            holder=str(r.holder),
            leased_at=r.leased_at,
            lease_expires_at=r.lease_expires_at,
        )
        for r in rows
    ]
    return params.page(items, lambda t: (t.leased_at.isoformat(), t.id))


@router.post("/tasks/{task_id}/release", status_code=204)
def release(
    request: Request,
    task_id: str,
    principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)],
) -> Response:
    """Take a task back from whoever holds it; it returns to the queue."""
    try:
        _service(request).release(principal.tenant, _user(principal), _id(TaskId, task_id))
    except ReviewError as exc:
        raise _error(exc) from None
    return Response(status_code=204)


@router.post("/documents/{document_id}/priority")
def prioritize(
    request: Request,
    document_id: str,
    body: PriorityIn,
    principal: Annotated[Principal, requires(Permission.QUEUE_MANAGE)],
) -> PriorityOut:
    try:
        changed = _service(request).prioritize(
            principal.tenant, _user(principal), _id(DocumentId, document_id), body.priority
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return PriorityOut(tasks=changed)


# ---------------------------------------------------------------- pages (step 16b)


class FormPageOut(BaseModel):
    number: int
    width_mm: float
    height_mm: float


class FormOut(BaseModel):
    form_id: str
    version: str
    title: str
    pages: list[FormPageOut]


class ClassificationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: PageKind
    form_id: str | None = Field(default=None, max_length=64)
    version: str | None = Field(default=None, max_length=32)
    page: int | None = Field(default=None, ge=1, le=50)
    """For ``form_page``: which published form, version and page this is."""


class ClassificationOut(BaseModel):
    assembly_queued: bool


class DocumentPageOut(BaseModel):
    id: str
    form_page: int | None
    status: str
    reason: str | None
    width_px: int
    height_px: int
    width_mm: float | None
    height_mm: float | None
    alignment_method: str | None
    homography: list[float] | None
    """Template millimetres to page pixels (the page image), row-major 3x3; to draw field
    regions on the page. Null until the page is aligned."""


class AlignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    corners: list[Annotated[list[float], Field(min_length=2, max_length=2)]] = Field(
        min_length=4, max_length=4
    )
    """The form's corners on the page image, in pixels: top-left, top-right, bottom-right,
    bottom-left."""


class AlignmentOut(BaseModel):
    cropping: bool
    """Every form page is aligned: the document is being cropped again."""


class RetryOut(BaseModel):
    state: str


def _pages(request: Request) -> PageWork:
    return PageWork(_service(request))


@router.get("/forms")
def forms(
    request: Request, principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)]
) -> list[FormOut]:
    """Published forms and their pages, to classify pages by hand."""
    return [
        FormOut(
            form_id=f.form_id,
            version=f.version,
            title=f.title,
            pages=[FormPageOut(number=n, width_mm=w, height_mm=h) for n, w, h in f.pages],
        )
        for f in _pages(request).forms(principal.tenant)
    ]


@router.get(
    "/pages/{page_id}/image",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "The normalized page"}},
)
def page_image(
    request: Request,
    page_id: str,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> Response:
    """The whole page, as aligned and cropped (audited)."""
    try:
        image = _pages(request).page_image(principal.tenant, _user(principal), _id(PageId, page_id))
    except ReviewError as exc:
        raise _error(exc) from None
    return Response(image, media_type="image/png")


@router.post("/pages/{page_id}/classification")
def classify(
    request: Request,
    page_id: str,
    body: ClassificationIn,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> ClassificationOut:
    given = (body.form_id, body.version, body.page)
    if body.kind is PageKind.FORM_PAGE and None in given:
        raise ApiError(422, "form_required")
    if body.kind is not PageKind.FORM_PAGE and given != (None, None, None):
        raise ApiError(422, "form_unexpected")
    form = None
    if body.kind is PageKind.FORM_PAGE:
        form = (str(body.form_id), str(body.version), int(body.page or 0))
    try:
        queued = _pages(request).classify(
            principal.tenant,
            _user(principal),
            _id(PageId, page_id),
            Classification(body.kind, form),
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return ClassificationOut(assembly_queued=queued)


@router.get("/documents/{document_id}/pages")
def document_pages(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> list[DocumentPageOut]:
    try:
        pages = _pages(request).document_pages(principal.tenant, _id(DocumentId, document_id))
    except ReviewError as exc:
        raise _error(exc) from None
    return [
        DocumentPageOut(
            id=str(p.page_id),
            form_page=p.form_page,
            status=p.status,
            reason=p.reason,
            width_px=p.width_px,
            height_px=p.height_px,
            width_mm=p.width_mm,
            height_mm=p.height_mm,
            alignment_method=p.alignment_method,
            homography=None if p.homography is None else list(p.homography),
        )
        for p in pages
    ]


@router.post("/pages/{page_id}/alignment")
def align(
    request: Request,
    page_id: str,
    body: AlignmentIn,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> AlignmentOut:
    corners = [(c[0], c[1]) for c in body.corners]
    try:
        cropping = _pages(request).align(
            principal.tenant, _user(principal), _id(PageId, page_id), corners
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return AlignmentOut(cropping=cropping)


@router.post("/documents/{document_id}/retry")
def retry(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> RetryOut:
    """Resume a failed document where it failed."""
    try:
        state = _pages(request).retry(
            principal.tenant, _user(principal), _id(DocumentId, document_id)
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return RetryOut(state=state)


# ---------------------------------------------------------------- document view (16c)


class RevealIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


class RevealOut(BaseModel):
    value: str | bool | None


@router.get("/documents/{document_id}")
def document(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)],
) -> DocumentOut:
    """Every field of a document in form order, values masked by class (audited)."""
    views: DocumentViews | None = request.app.state.documents
    if views is None:
        raise ApiError(503, "not_ready")
    try:
        detail = views.view(principal.tenant, _user(principal), _id(DocumentId, document_id))
    except ReviewError as exc:
        raise _error(exc) from None
    return document_out(detail)


class HistoryOut(BaseModel):
    kind: Literal[
        "received",
        "read",
        "first_check",
        "second_check",
        "settled",
        "finished",
        "exported",
        "stopped",
        "resumed",
        "rejected",
        "downloaded",
    ]
    at: datetime
    reason: str | None
    """Why it stopped or was rejected; the format of a download."""
    user_id: str | None
    """Who downloaded it; null for every other event."""


@router.get("/documents/{document_id}/history")
def history(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)],
) -> list[HistoryOut]:
    """What happened to a document, oldest first, with every download. No values."""
    views: DocumentViews | None = request.app.state.documents
    if views is None:
        raise ApiError(503, "not_ready")
    doc = _id(DocumentId, document_id)
    with transaction(request) as conn:
        try:
            events = [
                HistoryOut(kind=cast(Any, e.kind), at=e.at, reason=e.reason, user_id=None)
                for e in views.history(conn, doc)
            ]
        except ReviewError as exc:
            raise _error(exc) from None
        events += [
            HistoryOut(kind="downloaded", at=d.at, reason=d.format, user_id=str(d.user_id))
            for d in downloads(conn, doc)
        ]
    return sorted(events, key=lambda e: e.at)


class DownloadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: DownloadFormat


@router.post(
    "/documents/{document_id}/download",
    response_class=Response,
    responses={
        200: {
            "description": "The finished form's values as a file: a CSV for spreadsheets, or the "
            "canonical document result (JSON).",
            "content": {"text/csv": {}, "application/json": {}},
        }
    },
)
def download(
    request: Request,
    document_id: str,
    body: DownloadIn,
    principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)],
) -> Response:
    """One finished form with all its values, after a recent sign-in. Who took it and when is
    recorded before the file is sent (ADR 0049)."""
    service: Downloads | None = request.app.state.downloads
    if service is None:
        raise ApiError(503, "not_ready")
    state = request.app.state
    require_recent_auth(principal, state.clock.now(), state.reauth_window)
    try:
        payload, number = service.download(
            principal.tenant, _user(principal), _id(DocumentId, document_id), body.format
        )
    except DownloadError as exc:
        raise ApiError(exc.status, exc.code) from None
    return Response(
        payload.body,
        media_type=payload.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="form-{number}.{payload.extension}"'
        },
    )


@router.post("/documents/{document_id}/reveal")
def reveal(
    request: Request,
    document_id: str,
    body: RevealIn,
    principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)],
) -> RevealOut:
    """One masked value in full (audited with the field's name)."""
    views: DocumentViews | None = request.app.state.documents
    if views is None:
        raise ApiError(503, "not_ready")
    try:
        value = views.reveal(
            principal.tenant, _user(principal), _id(DocumentId, document_id), body.field
        )
    except ReviewError as exc:
        raise _error(exc) from None
    return RevealOut(value=value)
