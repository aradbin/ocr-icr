"""Supervision API: queues, exceptions, decisions, reassignment (Phase 1 plan §5.14; ADR 0040).

- ``GET /supervision/overview`` (``queue.manage``): counts and oldest per queue and state.
- ``GET /supervision/exceptions?queue=review|documents|classification|uploads``
  (``exception.handle``): what waits for a person, with its reason; oldest first (uploads: newest
  first, last 30 days). Cursor pagination.
- ``POST /supervision/documents/{id}/decision`` (``exception.handle``): ``rekey``, ``accept`` or
  ``reject`` (with a reason code).
- ``GET /supervision/tasks`` and ``POST /supervision/tasks/{id}/release`` (``queue.manage``):
  live leases, and taking one back; ``POST /supervision/documents/{id}/priority``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import DocumentId, EntityId, PageId, TaskId, UploadId, UserId
from ocricr.core.permissions import Permission
from ocricr.review.api import Decision, RejectReason, ReviewError, Supervision

router = APIRouter(prefix="/supervision", tags=["supervision"])

Queue = Literal["review", "documents", "classification", "uploads"]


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


class ExceptionOut(BaseModel):
    queue: Queue
    id: str
    """A document ID (review, documents), a page ID (classification) or an upload ID (uploads)."""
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
