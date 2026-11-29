"""Change request routes (Phase 1 plan §5.12; ADR 0029).

Every change type gets its own propose, approve, reject and withdraw routes, so each route
declares the one permission it needs (ADR 0037). Approving and rejecting also need a recent
sign-in (``require_recent_auth``); the maker can never decide their own request.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection
from starlette.concurrency import run_in_threadpool

from ocricr.admin.api import (
    MAX_BUNDLE_BYTES,
    ApiClientCreate,
    ApiClientRef,
    ApiClients,
    ApiClientView,
    BundleError,
    ChangeError,
    ChangeRequests,
    ChangeStatus,
    ChangeView,
    FormBundle,
    FormPublishPayload,
    FormRef,
    FormRegistry,
    RegisteredForm,
    RoleMappings,
    RoleMappingsPayload,
    SourceChange,
    SourceRef,
    SourceRegistry,
    SourceSpec,
    SourceView,
    check_bundle,
)
from ocricr.api.auth import require_recent_auth
from ocricr.api.db import transaction
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import ApiClientId, ChangeRequestId, UserId
from ocricr.core.permissions import Permission, Role

router = APIRouter(tags=["change requests"])


class ChangeRequestOut(BaseModel):
    id: str
    kind: str
    status: ChangeStatus
    payload: dict[str, Any]
    diff: dict[str, Any]
    """What the change does to the current configuration, computed when it was proposed."""
    reason: str
    maker: str
    created_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str | None


class RoleMappingsProposal(RoleMappingsPayload):
    model_config = ConfigDict(frozen=True, extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(min_length=1, max_length=500)


class RoleMappingOut(BaseModel):
    group: str
    role: Role


def change_out(view: ChangeView) -> ChangeRequestOut:
    return ChangeRequestOut(
        id=str(view.change_id),
        kind=view.kind,
        status=view.status,
        payload=dict(view.payload),
        diff=dict(view.diff),
        reason=view.reason,
        maker=str(view.maker),
        created_at=view.created_at,
        decided_by=None if view.decided_by is None else str(view.decided_by),
        decided_at=view.decided_at,
        decision_note=view.decision_note,
    )


def _service(request: Request) -> ChangeRequests:
    service: ChangeRequests | None = request.app.state.changes
    if service is None:
        raise ApiError(503, "not_ready")
    return service


def _change_id(text: str) -> ChangeRequestId:
    try:
        return ChangeRequestId.parse(text)
    except ValueError:
        raise ApiError(404, "not_found") from None


def _user(principal: Principal) -> UserId:
    if not isinstance(principal.subject, UserId):
        raise ApiError(403, "forbidden")  # machine clients never make or decide changes
    return principal.subject


def _run[T](call: Callable[..., T], *args: object) -> T:
    try:
        result = call(*args)
    except ChangeError as exc:
        raise ApiError(exc.status, exc.code) from None
    return result


def _recent(request: Request, principal: Principal) -> None:
    require_recent_auth(principal, request.app.state.clock.now(), request.app.state.reauth_window)


# ---------------------------------------------------------------- reading


@router.get("/change-requests")
def list_change_requests(
    request: Request,
    principal: Annotated[Principal, requires(Permission.CONFIG_READ)],
    params: Annotated[PageParams, Depends(page_params)],
    status: Annotated[ChangeStatus | None, Query()] = None,
) -> Page[ChangeRequestOut]:
    """Newest first."""
    after = None
    if params.after is not None:
        if len(params.after) != 2 or not all(isinstance(p, str) for p in params.after):
            raise ApiError(400, "invalid_cursor")
        try:
            after = (
                datetime.fromisoformat(str(params.after[0])),
                ChangeRequestId.parse(str(params.after[1])),
            )
        except ValueError:
            raise ApiError(400, "invalid_cursor") from None
    views = _service(request).list(principal.tenant, status=status, after=after, limit=params.limit)
    page = params.page(views, lambda v: (v.created_at.isoformat(), str(v.change_id)))
    return Page[ChangeRequestOut](
        items=[change_out(v) for v in page.items], next_cursor=page.next_cursor
    )


@router.get("/change-requests/{change_id}")
def get_change_request(
    request: Request,
    change_id: str,
    principal: Annotated[Principal, requires(Permission.CONFIG_READ)],
) -> ChangeRequestOut:
    view: ChangeView = _run(_service(request).get, principal.tenant, _change_id(change_id))
    return change_out(view)


@router.get("/role-mappings")
def list_role_mappings(
    request: Request, principal: Annotated[Principal, requires(Permission.CONFIG_READ)]
) -> list[RoleMappingOut]:
    mappings = RoleMappings(request.app.state.engine).all(principal.tenant)
    return [RoleMappingOut(group=group, role=role) for group, role in mappings]


# ---------------------------------------------------------------- decisions, per change type


def decision_routes(
    kind: str,
    slug: str,
    decide: Permission,
    maker: Permission,
    *,
    router: APIRouter = router,
) -> None:
    """Approve, reject and withdraw routes for one change type: one permission each.

    The permission is declared in the decorator, not as an annotation: annotations are evaluated
    against module globals, where the factory's arguments don't exist, and the startup check
    (ADR 0037) refuses routes whose declaration went missing.
    """

    @router.post(
        f"/change-requests/{slug}/{{change_id}}/approve",
        name=f"approve_{kind}",
        dependencies=[requires(decide)],
    )
    def approve(request: Request, change_id: str) -> ChangeRequestOut:
        principal: Principal = request.state.principal
        _recent(request, principal)
        view: ChangeView = _run(
            _service(request).approve,
            principal.tenant,
            kind,
            _change_id(change_id),
            _user(principal),
        )
        return change_out(view)

    @router.post(
        f"/change-requests/{slug}/{{change_id}}/reject",
        name=f"reject_{kind}",
        dependencies=[requires(decide)],
    )
    def reject(request: Request, change_id: str, body: Decision) -> ChangeRequestOut:
        principal: Principal = request.state.principal
        _recent(request, principal)
        view: ChangeView = _run(
            _service(request).reject,
            principal.tenant,
            kind,
            _change_id(change_id),
            _user(principal),
            body.note,
        )
        return change_out(view)

    @router.post(
        f"/change-requests/{slug}/{{change_id}}/withdraw",
        name=f"withdraw_{kind}",
        dependencies=[requires(maker)],
    )
    def withdraw(request: Request, change_id: str) -> ChangeRequestOut:
        principal: Principal = request.state.principal
        view: ChangeView = _run(
            _service(request).withdraw,
            principal.tenant,
            kind,
            _change_id(change_id),
            _user(principal),
        )
        return change_out(view)


# ---------------------------------------------------------------- role mappings


@router.post("/change-requests/role-mappings", status_code=201)
def propose_role_mappings(
    request: Request,
    body: RoleMappingsProposal,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    payload = RoleMappingsPayload(add=body.add, remove=body.remove)
    view: ChangeView = _run(
        _service(request).propose,
        principal.tenant,
        "role_mappings",
        payload,
        _user(principal),
        body.reason,
    )
    return change_out(view)


decision_routes("role_mappings", "role-mappings", Permission.SYSTEM_ADMIN, Permission.SYSTEM_ADMIN)


# ---------------------------------------------------------------- Form Definitions


class FormOut(BaseModel):
    form_id: str
    version: str
    status: str
    definition_sha256: str
    submitted_by: str
    submitted_at: datetime
    published_at: datetime | None
    retired_at: datetime | None


class FormDetail(FormOut):
    definition_yaml: str


class FormUpload(FormBundle):
    reason: str = Field(min_length=1, max_length=500)


class FormRetireProposal(FormRef):
    reason: str = Field(min_length=1, max_length=500)


def _form_out(form: RegisteredForm, cls: type[FormOut] = FormOut, **extra: Any) -> Any:
    return cls(
        form_id=form.form_id,
        version=form.version,
        status=form.status,
        definition_sha256=form.definition_sha256,
        submitted_by=str(form.submitted_by),
        submitted_at=form.submitted_at,
        published_at=form.published_at,
        retired_at=form.retired_at,
        **extra,
    )


def _registry(request: Request) -> FormRegistry:
    registry: FormRegistry | None = request.app.state.forms
    if registry is None:
        raise ApiError(503, "not_ready")
    return registry


async def _read_capped(request: Request, limit: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise ApiError(413, "content_too_large")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ApiError(413, "content_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


@router.post(
    "/forms",
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": FormUpload.model_json_schema()}},
        }
    },
)
async def submit_form(
    request: Request, principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)]
) -> ChangeRequestOut:
    """Upload a Form Definition bundle (``ocricr-admin formdef bundle``): it is stored as a draft
    and a request to publish it is opened, together."""
    data = await _read_capped(request, MAX_BUNDLE_BYTES)
    try:
        upload = FormUpload.model_validate_json(data)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from None
    try:
        checked = check_bundle(upload)
    except BundleError as exc:
        raise ApiError(422, exc.code) from None
    registry, service, maker = _registry(request), _service(request), _user(principal)
    now = request.app.state.clock.now()
    payload = FormPublishPayload(
        form_id=checked.definition.form_id,
        version=checked.definition.version,
        definition_sha256=checked.definition_sha256,
    )

    def store_draft(conn: Connection) -> None:
        registry.store_draft(conn, checked, maker, now)

    view: ChangeView = await run_in_threadpool(
        _run, service.propose, principal.tenant, "form_publish", payload, maker, upload.reason,
        store_draft,
    )  # fmt: skip
    return change_out(view)


@router.get("/forms")
def list_forms(
    request: Request, principal: Annotated[Principal, requires(Permission.CONFIG_READ)]
) -> list[FormOut]:
    with transaction(request) as conn:
        forms = _registry(request).forms(conn)
    return [_form_out(f) for f in forms]


@router.get("/forms/{form_id}/{version}")
def get_form(
    request: Request,
    form_id: str,
    version: str,
    principal: Annotated[Principal, requires(Permission.CONFIG_READ)],
) -> FormDetail:
    with transaction(request) as conn:
        form, text = _run(_registry(request).get, conn, form_id, version)
    detail: FormDetail = _form_out(form, FormDetail, definition_yaml=text)
    return detail


@router.post("/change-requests/form-retire", status_code=201)
def propose_form_retire(
    request: Request,
    body: FormRetireProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = FormRef(form_id=body.form_id, version=body.version)
    view: ChangeView = _run(
        _service(request).propose,
        principal.tenant,
        "form_retire",
        payload,
        _user(principal),
        body.reason,
    )
    return change_out(view)


decision_routes(
    "form_publish", "form-publish", Permission.CONFIG_APPROVE, Permission.CONFIG_PROPOSE
)
decision_routes("form_retire", "form-retire", Permission.CONFIG_APPROVE, Permission.CONFIG_PROPOSE)


# ---------------------------------------------------------------- API clients (ADR 0038)


class ApiClientOut(BaseModel):
    id: str
    name: str
    status: str
    created_at: datetime
    rotated_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    pickup_pending: bool
    """An issued or rotated token is waiting for its maker to pick it up."""


class ApiClientCreateProposal(ApiClientCreate):
    model_config = ConfigDict(frozen=True, extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class ApiClientProposal(ApiClientRef):
    model_config = ConfigDict(frozen=True, extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class ApiClientToken(BaseModel):
    token: str
    """Shown once. Send it as ``Authorization: Bearer <token>``."""


def _clients(request: Request) -> ApiClients:
    clients: ApiClients | None = request.app.state.api_clients
    if clients is None:
        raise ApiError(503, "not_ready")
    return clients


def _client_out(view: ApiClientView) -> ApiClientOut:
    return ApiClientOut(
        id=str(view.client_id),
        name=view.name,
        status=view.status,
        created_at=view.created_at,
        rotated_at=view.rotated_at,
        revoked_at=view.revoked_at,
        last_used_at=view.last_used_at,
        pickup_pending=view.pickup_pending,
    )


@router.get("/api-clients")
def list_api_clients(
    request: Request,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> list[ApiClientOut]:
    """Every client of the tenant (a handful per installation), never a token or its hash."""
    return [_client_out(v) for v in _clients(request).all(principal.tenant)]


@router.post("/api-clients/{client_id}/token")
def pick_up_api_client_token(
    request: Request,
    client_id: str,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ApiClientToken:
    """The token of a client issued or rotated by a change request: only for the maker of that
    request, once, within 24 hours, after a recent sign-in."""
    user = _user(principal)
    _recent(request, principal)
    try:
        target = ApiClientId.parse(client_id)
    except ValueError:
        raise ApiError(404, "not_found") from None
    token: str = _run(_clients(request).pick_up, principal.tenant, target, user)
    return ApiClientToken(token=token)


@router.post("/change-requests/api-client-create", status_code=201)
def propose_api_client_create(
    request: Request,
    body: ApiClientCreateProposal,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    view: ChangeView = _run(
        _service(request).propose,
        principal.tenant,
        "api_client_create",
        ApiClientCreate(name=body.name),
        _user(principal),
        body.reason,
    )
    return change_out(view)


def _client_proposal(kind: str, slug: str) -> None:
    @router.post(
        f"/change-requests/{slug}",
        status_code=201,
        name=f"propose_{kind}",
        dependencies=[requires(Permission.SYSTEM_ADMIN)],
    )
    def propose(request: Request, body: ApiClientProposal) -> ChangeRequestOut:
        principal: Principal = request.state.principal
        view: ChangeView = _run(
            _service(request).propose,
            principal.tenant,
            kind,
            ApiClientRef(client_id=body.client_id),
            _user(principal),
            body.reason,
        )
        return change_out(view)


_client_proposal("api_client_rotate", "api-client-rotate")
_client_proposal("api_client_revoke", "api-client-revoke")
for _kind, _slug in (
    ("api_client_create", "api-client-create"),
    ("api_client_rotate", "api-client-rotate"),
    ("api_client_revoke", "api-client-revoke"),
):
    decision_routes(_kind, _slug, Permission.SYSTEM_ADMIN, Permission.SYSTEM_ADMIN)


# ---------------------------------------------------------------- ingestion sources (ADR 0039)


class SourceOut(BaseModel):
    id: str
    name: str
    kind: str
    folder: str
    """Below the tenant's directory of the installation's watch root."""
    form_hint: str | None
    max_pending_pages: int
    after_success: str
    status: str
    created_at: datetime
    updated_at: datetime


class SourceCreateProposal(SourceSpec):
    reason: str = Field(min_length=1, max_length=500)


class SourceUpdateProposal(SourceChange):
    reason: str = Field(min_length=1, max_length=500)


class SourceDisableProposal(SourceRef):
    reason: str = Field(min_length=1, max_length=500)


def _source_out(view: SourceView) -> SourceOut:
    return SourceOut(
        id=str(view.source_id),
        name=view.name,
        kind=view.kind,
        folder=view.folder,
        form_hint=view.form_hint,
        max_pending_pages=view.max_pending_pages,
        after_success=view.after_success,
        status=view.status,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


@router.get("/ingestion-sources")
def list_ingestion_sources(
    request: Request,
    principal: Annotated[Principal, requires(Permission.CONFIG_READ)],
) -> list[SourceOut]:
    """Every source of the tenant, active ones first (a handful per installation)."""
    sources: SourceRegistry | None = request.app.state.sources
    if sources is None:
        raise ApiError(503, "not_ready")
    return [_source_out(v) for v in sources.all(principal.tenant)]


def propose(
    request: Request, principal: Principal, kind: str, payload: BaseModel, reason: str
) -> ChangeRequestOut:
    """Propose a change of ``kind`` as the signed-in user (machine clients never may)."""
    view: ChangeView = _run(
        _service(request).propose, principal.tenant, kind, payload, _user(principal), reason
    )
    return change_out(view)


def _spec(body: SourceSpec) -> dict[str, Any]:
    return body.model_dump(include=set(SourceSpec.model_fields))


@router.post("/change-requests/source-create", status_code=201)
def propose_source_create(
    request: Request,
    body: SourceCreateProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    return propose(request, principal, "source_create", SourceSpec(**_spec(body)), body.reason)


@router.post("/change-requests/source-update", status_code=201)
def propose_source_update(
    request: Request,
    body: SourceUpdateProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = SourceChange(source_id=body.source_id, **_spec(body))
    return propose(request, principal, "source_update", payload, body.reason)


@router.post("/change-requests/source-disable", status_code=201)
def propose_source_disable(
    request: Request,
    body: SourceDisableProposal,
    principal: Annotated[Principal, requires(Permission.CONFIG_PROPOSE)],
) -> ChangeRequestOut:
    payload = SourceRef(source_id=body.source_id)
    return propose(request, principal, "source_disable", payload, body.reason)


for _kind, _slug in (
    ("source_create", "source-create"),
    ("source_update", "source-update"),
    ("source_disable", "source-disable"),
):
    decision_routes(_kind, _slug, Permission.CONFIG_APPROVE, Permission.CONFIG_PROPOSE)
