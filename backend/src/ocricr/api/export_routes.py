"""Export destinations and delivery receipts (Phase 1 plan §5.15; ADR 0032).

- ``GET /export-destinations`` (``config.read``): every destination of the tenant.
- ``POST /change-requests/destination-create|update|disable`` (``config.propose``), decided with
  ``config.approve`` by another config admin after a recent sign-in (ADR 0029): destinations
  never change by direct writes (T40).
- ``POST /change-requests/destination-rotate-secret``: a new webhook signing secret.
- ``POST /export-destinations/{id}/secret`` (``config.propose``): the new signing secret of a
  webhook, for the maker of the approved request, once, within 24 hours, after a recent sign-in.
- ``GET /bulk-exports`` and ``GET /bulk-exports/destinations`` (``export.request``): bulk export
  requests, newest first, and the destinations a supervisor may choose.
- ``POST /change-requests/bulk-export`` (``export.request``): documents verified in a window, to
  one destination; approved by another supervisor after a recent sign-in (T42).
- ``GET /exports/feed`` and ``GET /documents/{id}/result`` (``export.pull``, API clients named
  by an active pull destination): the deliveries waiting for the client, and one document's
  result in the destination's format, with its receipt stored.
- ``GET /supervision/documents/{id}/deliveries`` (``exception.handle``): the document's delivery
  receipts, for the export exception queue and disputes (T43). Metadata only, no content.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from ocricr.admin.api import (
    ChangeError,
    DestinationChange,
    DestinationRef,
    DestinationRegistry,
    DestinationSpec,
    DestinationView,
    WebhookSecrets,
)
from ocricr.api.auth import require_recent_auth
from ocricr.api.change_routes import ChangeRequestOut, change_out, decision_routes, propose
from ocricr.api.db import transaction
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import (
    ApiClientId,
    ChangeRequestId,
    DeliveryId,
    DestinationId,
    DocumentId,
    UserId,
)
from ocricr.core.permissions import Permission
from ocricr.export.api import (
    BulkExportPayload,
    DeliveryView,
    PullError,
    PullService,
    deliveries,
)
from ocricr.pipeline.api import DocumentLifecycle, DocumentNotFoundError

router = APIRouter(tags=["exports"])


class DestinationOut(BaseModel):
    id: str
    name: str
    kind: str
    format: str
    form_id: str | None
    """Only documents of this form; every form if null."""
    required: bool
    """A document is ``exported`` once every required destination has it."""
    folder: str | None
    """File drop: below the tenant's directory of the installation's drop root."""
    csv_columns: list[str]
    csv_dialect: str
    url: str | None
    """Webhook: the receiver's ``https`` URL."""
    mutual_tls: bool
    secret_pickup_until: datetime | None
    """Webhook: a new signing secret waits for its one pickup by the maker until then."""
    status: str
    created_at: datetime
    updated_at: datetime


class WebhookSecretOut(BaseModel):
    secret: str
    """Shown once. The receiver checks ``X-Ocricr-Signature`` with it (ADR 0032)."""


class DeliveryOut(BaseModel):
    id: str
    destination_id: str
    generation: str
    required: bool
    status: str
    """``pending``, ``delivered``, ``failed`` (with a reason) or ``cancelled``."""
    attempts: int
    format: str | None
    payload_sha256: str | None
    """SHA-256 of the bytes delivered (the receipt)."""
    payload_bytes: int | None
    target: str | None
    response_status: int | None
    reason: str | None
    created_at: datetime
    updated_at: datetime
    delivered_at: datetime | None


class DestinationCreateProposal(DestinationSpec):
    reason: str = Field(min_length=1, max_length=500)


class DestinationUpdateProposal(DestinationChange):
    reason: str = Field(min_length=1, max_length=500)


class DestinationDisableProposal(DestinationRef):
    reason: str = Field(min_length=1, max_length=500)


class DestinationRotateSecretProposal(DestinationRef):
    reason: str = Field(min_length=1, max_length=500)


def _out(view: DestinationView) -> DestinationOut:
    return DestinationOut(
        id=str(view.destination_id),
        name=view.name,
        kind=view.kind,
        format=view.format,
        form_id=view.form_id,
        required=view.required,
        folder=view.folder,
        csv_columns=list(view.csv_columns),
        csv_dialect=view.csv_dialect,
        url=view.url,
        mutual_tls=view.mutual_tls,
        secret_pickup_until=view.secret_pickup_until,
        status=view.status,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


def _delivery_out(view: DeliveryView) -> DeliveryOut:
    return DeliveryOut(
        id=str(view.delivery_id),
        destination_id=str(view.destination_id),
        generation=view.generation,
        required=view.required,
        status=view.status,
        attempts=view.attempts,
        format=view.format,
        payload_sha256=view.payload_sha256,
        payload_bytes=view.payload_bytes,
        target=view.target,
        response_status=view.response_status,
        reason=view.reason,
        created_at=view.created_at,
        updated_at=view.updated_at,
        delivered_at=view.delivered_at,
    )


def _spec(body: DestinationSpec) -> dict[str, Any]:
    return body.model_dump(include=set(DestinationSpec.model_fields))


@router.get("/export-destinations")
def list_export_destinations(
    request: Request, principal: Annotated[Principal, requires(Permission.CONFIG_READ)]
) -> list[DestinationOut]:
    """Active ones first (a handful per installation)."""
    with transaction(request) as conn:
        views = DestinationRegistry.listed(conn)
    return [_out(v) for v in views]


@router.post("/change-requests/destination-create", status_code=201)
def propose_destination_create(
    request: Request,
    body: DestinationCreateProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = DestinationSpec(**_spec(body))
    return propose(request, principal, "destination_create", payload, body.reason)


@router.post("/change-requests/destination-update", status_code=201)
def propose_destination_update(
    request: Request,
    body: DestinationUpdateProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = DestinationChange(destination_id=body.destination_id, **_spec(body))
    return propose(request, principal, "destination_update", payload, body.reason)


@router.post("/change-requests/destination-disable", status_code=201)
def propose_destination_disable(
    request: Request,
    body: DestinationDisableProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = DestinationRef(destination_id=body.destination_id)
    return propose(request, principal, "destination_disable", payload, body.reason)


@router.post("/change-requests/destination-rotate-secret", status_code=201)
def propose_destination_rotate_secret(
    request: Request,
    body: DestinationRotateSecretProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = DestinationRef(destination_id=body.destination_id)
    return propose(request, principal, "destination_rotate_secret", payload, body.reason)


@router.post("/export-destinations/{destination_id}/secret")
def pick_up_webhook_secret(
    request: Request,
    destination_id: str,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> WebhookSecretOut:
    """The signing secret of a webhook created or rotated by a change request: only for the
    maker of that request, once, within 24 hours, after a recent sign-in."""
    if not isinstance(principal.subject, UserId):
        raise ApiError(403, "forbidden")
    require_recent_auth(principal, request.app.state.clock.now(), request.app.state.reauth_window)
    secrets: WebhookSecrets | None = request.app.state.webhook_secrets
    if secrets is None:
        raise ApiError(503, "not_ready")
    try:
        target = DestinationId.parse(destination_id)
        secret = secrets.pick_up(principal.tenant, target, principal.subject)
    except ValueError:
        raise ApiError(404, "not_found") from None
    except ChangeError as exc:
        raise ApiError(exc.status, exc.code) from None
    return WebhookSecretOut(secret=secret)


for _kind, _slug in (
    ("destination_create", "destination-create"),
    ("destination_update", "destination-update"),
    ("destination_disable", "destination-disable"),
    ("destination_rotate_secret", "destination-rotate-secret"),
):
    decision_routes(
        _kind, _slug, Permission.CONFIG_APPROVE, Permission.CONFIG_PROPOSE, router=router
    )


# ---------------------------------------------------------------- bulk exports (T42)


class BulkExportProposal(BulkExportPayload):
    reason: str = Field(min_length=1, max_length=500)


class BulkDestinationOut(BaseModel):
    id: str
    name: str
    kind: str
    format: str
    form_id: str | None


@router.get("/bulk-exports/destinations")
def bulk_export_destinations(
    request: Request, principal: Annotated[Principal, requires(Permission.EXPORT_REQUEST)]
) -> list[BulkDestinationOut]:
    """Active destinations, by name: what a bulk export can be sent to."""
    with transaction(request) as conn:
        views = DestinationRegistry.listed(conn)
    return [
        BulkDestinationOut(
            id=str(v.destination_id), name=v.name, kind=v.kind, format=v.format, form_id=v.form_id
        )
        for v in views
        if v.status == "active"
    ]


@router.get("/bulk-exports")
def list_bulk_exports(
    request: Request,
    principal: Annotated[Principal, requires(Permission.EXPORT_REQUEST)],
    params: Annotated[PageParams, Depends(page_params)],
) -> Page[ChangeRequestOut]:
    """Bulk export requests, newest first, whatever their status."""
    after = None
    if params.after is not None:
        try:
            created, last = params.after
            after = (datetime.fromisoformat(str(created)), ChangeRequestId.parse(str(last)))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_cursor") from None
    service = request.app.state.changes
    if service is None:
        raise ApiError(503, "not_ready")
    views = service.list(
        principal.tenant, status=None, after=after, limit=params.limit, kind="bulk_export"
    )
    page = params.page(views, lambda v: (v.created_at.isoformat(), str(v.change_id)))
    return Page[ChangeRequestOut](
        items=[change_out(v) for v in page.items], next_cursor=page.next_cursor
    )


@router.post("/change-requests/bulk-export", status_code=201)
def propose_bulk_export(
    request: Request,
    body: BulkExportProposal,
    principal: Annotated[Principal, requires(Permission.EXPORT_REQUEST)],
) -> ChangeRequestOut:
    payload = BulkExportPayload(**body.model_dump(include=set(BulkExportPayload.model_fields)))
    return propose(request, principal, "bulk_export", payload, body.reason)


decision_routes(
    "bulk_export",
    "bulk-export",
    Permission.EXPORT_REQUEST,
    Permission.EXPORT_REQUEST,
    router=router,
)


# ---------------------------------------------------------------- the pull API


class FeedItemOut(BaseModel):
    delivery_id: str
    document_id: str
    form_id: str | None
    form_version: str | None
    format: str
    """``json`` or ``csv``: what ``GET /documents/{id}/result`` returns for it."""
    queued_at: datetime


def _pull(request: Request, principal: Principal) -> tuple[PullService, ApiClientId]:
    if not isinstance(principal.subject, ApiClientId):
        raise ApiError(403, "forbidden")  # people never pull; they use document mode
    service: PullService | None = request.app.state.pull
    if service is None:
        raise ApiError(503, "not_ready")
    return service, principal.subject


@router.get("/exports/feed")
def export_feed(
    request: Request,
    principal: Annotated[Principal, requires(Permission.EXPORT_PULL)],
    params: Annotated[PageParams, Depends(page_params)],
) -> Page[FeedItemOut]:
    """Documents waiting for this client, oldest first. A fetched one leaves the feed."""
    service, client = _pull(request, principal)
    after = None
    if params.after is not None:
        try:
            queued, last = params.after
            after = (datetime.fromisoformat(str(queued)), DeliveryId.parse(str(last)))
        except (TypeError, ValueError):
            raise ApiError(400, "invalid_cursor") from None
    items = service.feed(principal.tenant, client, after, params.limit + 1)
    page = params.page(items, lambda i: (i.queued_at.isoformat(), str(i.delivery_id)))
    return Page[FeedItemOut](
        items=[
            FeedItemOut(
                delivery_id=str(i.delivery_id),
                document_id=str(i.document_id),
                form_id=i.form_id,
                form_version=i.form_version,
                format=i.format,
                queued_at=i.queued_at,
            )
            for i in page.items
        ],
        next_cursor=page.next_cursor,
    )


@router.get(
    "/documents/{document_id}/result",
    response_class=Response,
    responses={
        200: {
            "description": "The canonical document result (JSON) or one CSV row, as the pull "
            "destination says. ``X-Ocricr-Delivery`` and ``X-Ocricr-Content-Sha256`` identify "
            "the receipt.",
            "content": {"application/json": {}, "text/csv": {}},
        }
    },
)
def document_result(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.EXPORT_PULL)],
) -> Response:
    """Fetching records the delivery (and may make the document ``exported``)."""
    service, client = _pull(request, principal)
    try:
        doc = DocumentId.parse(document_id)
    except ValueError:
        raise ApiError(404, "not_found") from None
    try:
        payload, delivery_id = service.fetch(principal.tenant, client, doc)
    except PullError as exc:
        raise ApiError(exc.status, exc.code) from None
    return Response(
        content=payload.body,
        media_type=payload.content_type,
        headers={
            "X-Ocricr-Delivery": str(delivery_id),
            "X-Ocricr-Content-Sha256": payload.sha256,
        },
    )


@router.get("/supervision/documents/{document_id}/deliveries")
def document_deliveries(
    request: Request,
    document_id: str,
    principal: Annotated[Principal, requires(Permission.EXCEPTION_HANDLE)],
) -> list[DeliveryOut]:
    """Oldest first. 404 for documents of other tenants."""
    try:
        doc = DocumentId.parse(document_id)
    except ValueError:
        raise ApiError(404, "not_found") from None
    lifecycle = DocumentLifecycle(_NoQueue(), request.app.state.clock)
    with transaction(request) as conn:
        try:
            lifecycle.get(conn, doc)
        except DocumentNotFoundError:
            raise ApiError(404, "not_found") from None
        views = deliveries(conn, doc)
    return [_delivery_out(v) for v in views]


class _NoQueue:
    """Reading a document needs no queue."""

    def enqueue(self, spec: Any, *, conn: Any = None) -> Any:
        raise RuntimeError("read-only")
