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
from pydantic import BaseModel, ConfigDict, Field

from ocricr.admin.api import (
    ChangeError,
    ChangeRequests,
    ChangeStatus,
    ChangeView,
    RoleMappings,
    RoleMappingsPayload,
)
from ocricr.api.auth import require_recent_auth
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.security import Principal, requires
from ocricr.core.ids import ChangeRequestId, UserId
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


def _out(view: ChangeView) -> ChangeRequestOut:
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
    return Page[ChangeRequestOut](items=[_out(v) for v in page.items], next_cursor=page.next_cursor)


@router.get("/change-requests/{change_id}")
def get_change_request(
    request: Request,
    change_id: str,
    principal: Annotated[Principal, requires(Permission.CONFIG_READ)],
) -> ChangeRequestOut:
    view: ChangeView = _run(_service(request).get, principal.tenant, _change_id(change_id))
    return _out(view)


@router.get("/role-mappings")
def list_role_mappings(
    request: Request, principal: Annotated[Principal, requires(Permission.CONFIG_READ)]
) -> list[RoleMappingOut]:
    mappings = RoleMappings(request.app.state.engine).all(principal.tenant)
    return [RoleMappingOut(group=group, role=role) for group, role in mappings]


# ---------------------------------------------------------------- role mappings

_KIND = "role_mappings"


@router.post("/change-requests/role-mappings", status_code=201)
def propose_role_mappings(
    request: Request,
    body: RoleMappingsProposal,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    payload = RoleMappingsPayload(add=body.add, remove=body.remove)
    view: ChangeView = _run(
        _service(request).propose, principal.tenant, _KIND, payload, _user(principal), body.reason
    )
    return _out(view)


@router.post("/change-requests/role-mappings/{change_id}/approve")
def approve_role_mappings(
    request: Request,
    change_id: str,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    _recent(request, principal)
    view: ChangeView = _run(
        _service(request).approve, principal.tenant, _KIND, _change_id(change_id), _user(principal)
    )
    return _out(view)


@router.post("/change-requests/role-mappings/{change_id}/reject")
def reject_role_mappings(
    request: Request,
    change_id: str,
    body: Decision,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    _recent(request, principal)
    view: ChangeView = _run(
        _service(request).reject,
        principal.tenant,
        _KIND,
        _change_id(change_id),
        _user(principal),
        body.note,
    )
    return _out(view)


@router.post("/change-requests/role-mappings/{change_id}/withdraw")
def withdraw_role_mappings(
    request: Request,
    change_id: str,
    principal: Annotated[Principal, requires(Permission.SYSTEM_ADMIN)],
) -> ChangeRequestOut:
    view: ChangeView = _run(
        _service(request).withdraw, principal.tenant, _KIND, _change_id(change_id), _user(principal)
    )
    return _out(view)
