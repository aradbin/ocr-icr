"""Batch upload API (Phase 1 plan §5.4, §5.9; ADR 0038).

``POST /batches``, then each file with ``POST /batches/{id}/files`` (the raw file as the body, its
name, if any, in the ``X-File-Name`` header, percent-encoded), then ``POST /batches/{id}/submit``.
For people (upload screen, step 14) and API clients alike: both need ``batch.upload``.

- Bodies are streamed into the encrypted store, never held whole in memory; files over the size
  limit are refused while streaming. Nothing is decoded here (ADR 0022).
- The file name is never logged or returned; it is stored sealed with the upload (T06). It travels
  in a header, not the URL, so proxies don't log it either.
- Quotas (T29): uploads per user or client per minute, and pending pages per tenant.
"""

from __future__ import annotations

import math
import re
from collections.abc import AsyncIterator, Iterable, Iterator
from datetime import datetime
from typing import Annotated, Final
from urllib.parse import unquote

import anyio.from_thread
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection
from starlette.concurrency import run_in_threadpool

from ocricr.api.db import transaction
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.ratelimit import RateLimiter
from ocricr.api.security import Principal, requires
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.ids import ApiClientId, BatchId, UploadId
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import (
    BatchClosedError,
    BatchNotFoundError,
    BatchStatus,
    BatchView,
    Channel,
    Intake,
    UploadStatus,
    UploadView,
)
from ocricr.pipeline.api import PageOutcome, PageOutcomeCount, PageRegistry, page_outcomes

router = APIRouter(prefix="/batches", tags=["batches"])

MAX_NAME: Final = 255
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")


class BatchCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    form_hint: str | None = Field(default=None, max_length=64, pattern=r"^[a-z][a-z0-9_.\-]*$")
    """The form this batch probably holds (a Form Definition ID); identification still decides."""


class BatchOut(BaseModel):
    id: str
    channel: Channel
    status: BatchStatus
    form_hint: str | None
    created_at: datetime
    submitted_at: datetime | None


class PagesOut(BaseModel):
    outcome: PageOutcome
    reason: str | None
    """Why the pages were refused or wait for a supervisor, as a code (``bitonal_scan``, ...).
    Accepted pages have one only as a caution: ``bitonal_scan``, read less reliably."""
    count: int


class UploadOut(BaseModel):
    id: str
    status: UploadStatus
    reason: str | None
    """Why a file was refused, as a code (``file_too_large``, ``file_type_unsupported``, ...)."""
    size: int
    page_count: int | None
    pages: list[PagesOut]
    """What became of the pages once the file was decoded. A decoded file is not yet a good one:
    its pages can still be refused."""


class BatchDetail(BatchOut):
    uploads: list[UploadOut]


def _batch_out(view: BatchView) -> BatchOut:
    return BatchOut(
        id=str(view.batch_id),
        channel=view.channel,
        status=view.status,
        form_hint=view.form_hint,
        created_at=view.created_at,
        submitted_at=view.submitted_at,
    )


def _upload_out(view: UploadView, pages: Iterable[PageOutcomeCount] = ()) -> UploadOut:
    return UploadOut(
        id=str(view.upload_id),
        status=view.status,
        reason=None if view.reason is None else str(view.reason),
        size=view.size,
        page_count=view.page_count,
        pages=[
            PagesOut(
                outcome=p.outcome, reason=None if p.reason is None else str(p.reason), count=p.count
            )
            for p in pages
        ],
    )


def _details(
    request: Request, batches: Iterable[tuple[BatchView, list[UploadView]]]
) -> list[BatchDetail]:
    found = list(batches)
    with transaction(request) as conn:
        pages = page_outcomes(conn, [u.upload_id for _, uploads in found for u in uploads])
    return [
        BatchDetail(
            **_batch_out(view).model_dump(),
            uploads=[_upload_out(u, pages.get(u.upload_id, ())) for u in uploads],
        )
        for view, uploads in found
    ]


def _batch_key(params: PageParams) -> tuple[datetime, BatchId] | None:
    if params.after is None:
        return None
    try:
        at, batch_id = params.after
        return datetime.fromisoformat(str(at)), BatchId.parse(str(batch_id))
    except ValueError:
        raise ApiError(400, "invalid_cursor") from None


def _intake(request: Request) -> Intake:
    intake: Intake | None = request.app.state.intake
    if intake is None:
        raise ApiError(503, "not_ready")
    return intake


def _batch_id(text: str) -> BatchId:
    try:
        return BatchId.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


def _actor(principal: Principal) -> tuple[ActorKind, Channel]:
    if isinstance(principal.subject, ApiClientId):
        return ActorKind.API_CLIENT, Channel.API
    return ActorKind.USER, Channel.UPLOAD


def file_name(header: str | None) -> str | None:
    """The client's file name: percent-decoded, without directories or control characters."""
    if header is None:
        return None
    name = unquote(header, errors="replace").replace("\\", "/").rsplit("/", 1)[-1]
    name = _CONTROL.sub("", name).strip()
    if not name:
        return None
    return name[:MAX_NAME]


def _sync(stream: AsyncIterator[bytes]) -> Iterator[bytes]:
    """Read the request body from a worker thread, chunk by chunk, without buffering it."""

    async def next_chunk() -> bytes | None:
        try:
            return await anext(stream)
        except StopAsyncIteration:
            return None

    while (chunk := anyio.from_thread.run(next_chunk)) is not None:
        if chunk:
            yield chunk


@router.post("", status_code=201)
def create_batch(
    request: Request,
    body: BatchCreate,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
) -> BatchOut:
    _, channel = _actor(principal)
    intake = _intake(request)
    batch_id = intake.create_batch(
        principal.tenant, channel, actor=principal.subject, form_hint=body.form_hint
    )
    view, _ = intake.batch(principal.tenant, batch_id, owner=principal.subject)
    return _batch_out(view)


@router.post(
    "/{batch_id}/files",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        },
        "parameters": [
            {
                "name": "X-File-Name",
                "in": "header",
                "required": False,
                "description": "The file's name, percent-encoded. Stored sealed, never logged.",
                "schema": {"type": "string", "maxLength": 1024},
            }
        ],
    },
)
async def upload_file(
    request: Request,
    batch_id: str,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
) -> UploadOut:
    """One file of the batch, as the raw request body. Refused files still get an upload record
    with the reason (``file_too_large``); type and content checks follow asynchronously."""
    intake = _intake(request)
    target = _batch_id(batch_id)
    limiter: RateLimiter = request.app.state.upload_limiter
    wait = limiter.acquire(f"upload:{principal.subject}")
    if wait is not None:
        raise ApiError(429, "rate_limited", headers={"Retry-After": str(math.ceil(wait))})
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > intake.limits.max_file_bytes:
        raise ApiError(413, "content_too_large")

    def quota() -> int:
        with transaction(request) as conn:
            return PageRegistry.pending(conn) + intake.pending_uploads(conn)

    if await run_in_threadpool(quota) >= request.app.state.max_pending_pages:
        raise ApiError(429, "quota_exceeded", headers={"Retry-After": "300"})
    kind, _ = _actor(principal)
    audit: AuditLog = request.app.state.audit

    def record(conn: Connection, upload_id: UploadId) -> None:
        audit.append(
            conn,
            AuditEvent(
                AuditType.UPLOAD_RECEIVED,
                kind,
                actor=principal.subject,
                targets={"batch": target, "upload": upload_id},
            ),
        )

    def receive() -> UploadView:
        upload_id = intake.receive(
            principal.tenant,
            target,
            _sync(request.stream()),
            original_name=file_name(request.headers.get("x-file-name")),
            on_received=record,
            owner=principal.subject,
        )
        with tenant_scope(principal.tenant):
            return intake.get(upload_id)

    try:
        view = await run_in_threadpool(receive)
    except BatchNotFoundError:
        raise ApiError(404, "not_found") from None
    except BatchClosedError:
        raise ApiError(409, "batch_closed") from None
    return _upload_out(view)


@router.post("/{batch_id}/submit")
def submit_batch(
    request: Request,
    batch_id: str,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
) -> BatchOut:
    """Every file has been sent; the batch takes no more."""
    intake = _intake(request)
    target = _batch_id(batch_id)
    kind, _ = _actor(principal)
    audit: AuditLog = request.app.state.audit

    def record(conn: Connection) -> None:
        audit.append(
            conn,
            AuditEvent(
                AuditType.BATCH_SUBMITTED, kind, actor=principal.subject, targets={"batch": target}
            ),
        )

    try:
        view = intake.submit_batch(principal.tenant, target, record, owner=principal.subject)
    except BatchNotFoundError:
        raise ApiError(404, "not_found") from None
    except BatchClosedError:
        raise ApiError(409, "batch_closed") from None
    return _batch_out(view)


class FormHintOut(BaseModel):
    form_id: str
    version: str
    title: str


@router.get("/forms")
def form_hints(
    request: Request,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
) -> list[FormHintOut]:
    """Published forms, to offer as a batch's form hint (titles only, no layout)."""
    review = request.app.state.review
    if review is None:
        raise ApiError(503, "not_ready")
    return [
        FormHintOut(form_id=d.form_id, version=d.version, title=d.title.en)
        for d in review.definitions.published(principal.tenant)
    ]


@router.get("")
def list_batches(
    request: Request,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
    params: Annotated[PageParams, Depends(page_params)],
) -> Page[BatchDetail]:
    """The caller's own batches, newest first, with what became of each file; no file names."""
    batches = _intake(request).recent_batches(
        principal.tenant, principal.subject, _batch_key(params), params.limit + 1
    )
    return params.page(_details(request, batches), lambda b: (b.created_at.isoformat(), b.id))


@router.get("/{batch_id}")
def get_batch(
    request: Request,
    batch_id: str,
    principal: Annotated[Principal, requires(Permission.BATCH_UPLOAD)],
) -> BatchDetail:
    """The batch and each upload's status; no file names."""
    try:
        found = _intake(request).batch(
            principal.tenant, _batch_id(batch_id), owner=principal.subject
        )
    except BatchNotFoundError:
        raise ApiError(404, "not_found") from None
    return _details(request, [found])[0]
