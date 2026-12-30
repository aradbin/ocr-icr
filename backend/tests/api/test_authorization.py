"""Generated authorization tests: every route and every role, and cross-tenant IDs (plan §5.9, T22).

The route list comes from the app itself (``route_requirements``), so a new route is covered the
moment it exists. For each role, a route that requires a permission the role lacks must answer 403
before anything else runs; a route the role may use must never answer 401 or 403. Without a
principal, every non-public route answers 401.

Routes with object IDs in their path must also be listed in ``CROSS_TENANT_CASES`` with a way to
create such an object in another tenant; the test fails for any that are not.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry

from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.api.security import Access, Principal, RouteRequirement, route_requirements
from ocricr.core.ids import SessionId, TenantId, UserId
from ocricr.core.permissions import Role, permissions_for

TENANT = TenantId.new()

CROSS_TENANT_CASES: dict[tuple[str, str], str] = {
    ("GET", "/api/v1/change-requests/{change_id}"): "db/test_change_requests.py",
    ("POST", "/api/v1/change-requests/role-mappings/{change_id}/approve"): (
        "db/test_change_requests.py"
    ),
    ("POST", "/api/v1/change-requests/role-mappings/{change_id}/reject"): (
        "db/test_change_requests.py"
    ),
    ("POST", "/api/v1/change-requests/role-mappings/{change_id}/withdraw"): (
        "db/test_change_requests.py"
    ),
    **{
        ("POST", f"/api/v1/change-requests/{kind}/{{change_id}}/{step}"): "db/test_forms.py"
        for kind in ("form-publish", "form-retire")
        for step in ("approve", "reject", "withdraw")
    },
    ("GET", "/api/v1/forms/{form_id}/{version}"): "db/test_forms.py",
    **{
        ("POST", f"/api/v1/change-requests/{kind}/{{change_id}}/{step}"): (
            "db/test_ingestion_api.py"
        )
        for kind in ("api-client-create", "api-client-rotate", "api-client-revoke")
        for step in ("approve", "reject", "withdraw")
    },
    ("POST", "/api/v1/api-clients/{client_id}/token"): "db/test_ingestion_api.py",
    **{
        ("POST", f"/api/v1/change-requests/{kind}/{{change_id}}/{step}"): "db/test_sources.py"
        for kind in ("source-create", "source-update", "source-disable")
        for step in ("approve", "reject", "withdraw")
    },
    **{
        ("POST", f"/api/v1/change-requests/{kind}/{{change_id}}/{step}"): "db/test_export.py"
        for kind in ("destination-create", "destination-update", "destination-disable")
        for step in ("approve", "reject", "withdraw")
    },
    ("GET", "/api/v1/supervision/documents/{document_id}/deliveries"): "db/test_export.py",
    ("GET", "/api/v1/supervision/documents/{document_id}/history"): "db/test_downloads.py",
    ("POST", "/api/v1/supervision/documents/{document_id}/download"): "db/test_downloads.py",
    **{
        ("POST", f"/api/v1/change-requests/destination-rotate-secret/{{change_id}}/{step}"): (
            "db/test_webhooks.py"
        )
        for step in ("approve", "reject", "withdraw")
    },
    ("POST", "/api/v1/export-destinations/{destination_id}/secret"): "db/test_webhooks.py",
    ("GET", "/api/v1/documents/{document_id}/result"): "db/test_pull.py",
    **{
        ("POST", f"/api/v1/change-requests/bulk-export/{{change_id}}/{step}"): (
            "db/test_bulk_export.py"
        )
        for step in ("approve", "reject", "withdraw")
    },
    ("POST", "/api/v1/auth/sessions/{session_id}/revoke"): "db/test_auth_flow.py",
    ("POST", "/api/v1/auth/users/{user_id}/sessions/revoke"): "db/test_auth_flow.py",
    ("POST", "/api/v1/batches/{batch_id}/files"): "db/test_ingestion_api.py",
    ("POST", "/api/v1/batches/{batch_id}/submit"): "db/test_ingestion_api.py",
    ("GET", "/api/v1/batches/{batch_id}"): "db/test_ingestion_api.py",
    **{
        key: "db/test_review_api.py"
        for key in (
            ("GET", "/api/v1/review/tasks/{task_id}"),
            ("GET", "/api/v1/review/tasks/{task_id}/crop"),
            ("GET", "/api/v1/review/tasks/{task_id}/card"),
            ("POST", "/api/v1/review/tasks/{task_id}"),
            ("POST", "/api/v1/review/tasks/{task_id}/skip"),
            ("POST", "/api/v1/review/tasks/{task_id}/wrong-crop"),
            ("POST", "/api/v1/review/adjudications/{task_id}"),
        )
    },
    ("POST", "/api/v1/supervision/documents/{document_id}/decision"): "db/test_supervision.py",
    ("POST", "/api/v1/supervision/documents/{document_id}/priority"): "db/test_supervision.py",
    ("POST", "/api/v1/supervision/tasks/{task_id}/release"): "db/test_supervision.py",
    **{
        key: "db/test_manual_work.py"
        for key in (
            ("GET", "/api/v1/supervision/pages/{page_id}/image"),
            ("POST", "/api/v1/supervision/pages/{page_id}/classification"),
            ("POST", "/api/v1/supervision/pages/{page_id}/alignment"),
            ("GET", "/api/v1/supervision/documents/{document_id}/pages"),
            ("POST", "/api/v1/supervision/documents/{document_id}/retry"),
        )
    },
    **{
        key: "db/test_document_mode.py"
        for key in (
            ("GET", "/api/v1/supervision/documents/{document_id}"),
            ("POST", "/api/v1/supervision/documents/{document_id}/reveal"),
            ("GET", "/api/v1/review/tasks/{task_id}/document"),
            ("GET", "/api/v1/review/tasks/{task_id}/page"),
            ("GET", "/api/v1/review/tasks/{task_id}/form"),
            ("GET", "/api/v1/review/tasks/{task_id}/form/pages/{number}"),
            ("POST", "/api/v1/review/tasks/{task_id}/correct"),
        )
    },
}
"""(method, path) -> the test module that calls the route with another tenant's object and expects
404 (it checks it covers exactly its entries here)."""

_PARAM = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[^}]*)?\}")


class RoleAuthenticator:
    def __init__(self) -> None:
        self.role: Role | None = None

    def authenticate(self, request: Request) -> Principal | None:
        if self.role is None:
            return None
        return Principal(  # freshly signed in: re-authentication checks pass
            UserId.new(),
            TENANT,
            permissions_for(frozenset({self.role})),
            SessionId.new(),
            datetime.now(UTC),
        )


def app() -> tuple[FastAPI, RoleAuthenticator]:
    authenticator = RoleAuthenticator()
    config = ApiConfig(Unlimited(), CollectorRegistry(), authenticator=authenticator)
    return create_app(config, routers()), authenticator


ROUTES = route_requirements(app()[0])


@pytest.fixture(scope="module")
def shared() -> tuple[FastAPI, RoleAuthenticator]:
    """One app for the generated cases: building it costs about half a second, times every
    route and role. Each case sets the role it needs; the app keeps no state between calls."""
    return app()


def _path(route: RouteRequirement) -> str:
    return _PARAM.sub("x", route.path)


def _id(route: RouteRequirement) -> str:
    return f"{','.join(route.methods)} {route.path}"


def _call(client: TestClient, route: RouteRequirement) -> int:
    method = route.methods[0]
    return client.request(method, _path(route)).status_code


def test_the_generated_list_covers_the_app() -> None:
    assert ROUTES, "no routes found"
    assert {r.access for r in ROUTES} >= {Access.PUBLIC, Access.AUTHENTICATED}


@pytest.mark.parametrize("route", ROUTES, ids=_id)
@pytest.mark.parametrize("role", list(Role))
def test_each_role_gets_exactly_what_its_permissions_allow(
    route: RouteRequirement, role: Role, shared: tuple[FastAPI, RoleAuthenticator]
) -> None:
    application, authenticator = shared
    authenticator.role = role
    status = _call(TestClient(application, raise_server_exceptions=False), route)
    allowed = route.permission is None or route.permission in permissions_for(frozenset({role}))
    if allowed:
        assert status not in (401, 403), f"{role} refused on {_id(route)}"
    else:
        assert status == 403, f"{role} not refused on {_id(route)} ({status})"


@pytest.mark.parametrize(
    "route", [r for r in ROUTES if r.access in (Access.AUTHENTICATED, Access.PERMISSION)], ids=_id
)
def test_without_a_principal_every_protected_route_is_401(
    route: RouteRequirement, shared: tuple[FastAPI, RoleAuthenticator]
) -> None:
    application, authenticator = shared
    authenticator.role = None
    assert _call(TestClient(application, raise_server_exceptions=False), route) == 401


def test_the_path_pattern_finds_parameters() -> None:
    assert _PARAM.findall("/api/v1/change-requests/{change_id}/approve") == ["change_id"]
    assert _path(RouteRequirement(("GET",), "/a/{x_id}/b", Access.PUBLIC, None)) == "/a/x/b"


def test_routes_with_object_ids_have_cross_tenant_cases() -> None:
    missing = [
        _id(r)
        for r in ROUTES
        if _PARAM.search(r.path) and (r.methods[0], r.path) not in CROSS_TENANT_CASES
    ]
    assert not missing, f"add cross-tenant cases for: {missing}"


def test_the_check_itself_catches_a_denied_role() -> None:
    """Until feature routes exist, prove the generated check works on a permission route."""
    from fastapi import APIRouter

    from ocricr.api.security import requires
    from ocricr.core.permissions import Permission

    sample = APIRouter()

    @sample.get("/audit/events", dependencies=[requires(Permission.AUDIT_READ)])
    def events() -> dict[str, str]:
        return {"ok": "yes"}

    authenticator = RoleAuthenticator()
    config = ApiConfig(Unlimited(), CollectorRegistry(), authenticator=authenticator)
    application = create_app(config, [sample])
    (route,) = [r for r in route_requirements(application) if r.permission is not None]
    client = TestClient(application, raise_server_exceptions=False)
    outcomes = {}
    for role in Role:
        authenticator.role = role
        outcomes[role] = _call(client, route)
    assert outcomes == {r: 200 if r is Role.AUDITOR else 403 for r in Role}
