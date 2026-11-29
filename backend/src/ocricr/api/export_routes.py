"""Export destinations and delivery receipts (Phase 1 plan §5.15; ADR 0032).

- ``GET /export-destinations`` (``config.read``): every destination of the tenant.
- ``POST /change-requests/destination-create|update|disable`` (``config.propose``), decided with
  ``config.approve`` by another config admin after a recent sign-in (ADR 0029): destinations
  never change by direct writes (T40).
- ``GET /supervision/documents/{id}/deliveries`` (``exception.handle``): the document's delivery
  receipts, for the export exception queue and disputes (T43). Metadata only, no content.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from ocricr.admin.api import (
    DestinationChange,
    DestinationRef,
    DestinationRegistry,
    DestinationSpec,
    DestinationView,
)
from ocricr.api.change_routes import ChangeRequestOut, decision_routes, propose
from ocricr.api.db import transaction
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import DocumentId
from ocricr.core.permissions import Permission
from ocricr.export.api import DeliveryView, deliveries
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
    status: str
    created_at: datetime
    updated_at: datetime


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


for _kind, _slug in (
    ("destination_create", "destination-create"),
    ("destination_update", "destination-update"),
    ("destination_disable", "destination-disable"),
):
    decision_routes(
        _kind, _slug, Permission.CONFIG_APPROVE, Permission.CONFIG_PROPOSE, router=router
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
