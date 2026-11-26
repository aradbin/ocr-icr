"""Route permissions, the authenticated principal and the startup check (plan §5.9; ADR 0037).

Every route declares exactly one requirement: ``requires(Permission.X)`` or ``public()``. The app
refuses to start otherwise (``check_routes``), so a route can't be published unprotected by
forgetting a line. A protected request is authenticated (401), checked against the permission
(403) and rate limited per principal (429), then runs inside the principal's ``tenant_scope``,
which row-level security and tenant-keyed storage rely on.
"""

from __future__ import annotations

import math
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import Depends, FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route

from ocricr.api.problems import ApiError
from ocricr.api.ratelimit import RateLimiter
from ocricr.core.ids import EntityId, TenantId
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import tenant_scope

_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[^}]*)?\}")


@dataclass(frozen=True, slots=True)
class Principal:
    subject: EntityId
    """A user (``UserId``); API clients get their own ID type with step 11."""
    tenant: TenantId
    permissions: frozenset[Permission]


class Authenticator(Protocol):
    def authenticate(self, request: Request) -> Principal | None:
        """The principal behind a request, or None. Runs in a worker thread."""
        ...


class NoAuthenticator:
    """Until sign-in exists (step 10, ADR 0026) every protected route answers 401."""

    def authenticate(self, request: Request) -> Principal | None:
        return None


class UndeclaredPermissionError(RuntimeError):
    pass


class _Requirement:
    """The dependency behind ``requires`` and ``public``; ``check_routes`` looks for it."""

    def __init__(self, permission: Permission | None) -> None:
        self.permission = permission

    def __repr__(self) -> str:
        return f"requires({self.permission})" if self.permission else "public()"

    async def __call__(self, request: Request) -> AsyncIterator[Principal | None]:
        if self.permission is None:
            yield None
            return
        authenticator: Authenticator = request.app.state.authenticator
        limiter: RateLimiter = request.app.state.rate_limiter
        principal = await run_in_threadpool(authenticator.authenticate, request)
        if principal is None:
            raise ApiError(401, "unauthenticated")
        if self.permission not in principal.permissions:
            raise ApiError(403, "forbidden")
        wait = limiter.acquire(str(principal.subject))
        if wait is not None:
            raise ApiError(429, "rate_limited", headers={"Retry-After": str(math.ceil(wait))})
        request.state.principal = principal
        with tenant_scope(principal.tenant):
            yield principal


def requires(permission: Permission) -> Any:
    """``principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)]``, or in a route's
    ``dependencies=[...]`` when the route does not need the principal itself."""
    return Depends(_Requirement(permission))


def public() -> Any:
    """Explicitly no authentication: health checks, and later the sign-in flow."""
    return Depends(_Requirement(None))


def _requirements(dependant: Dependant) -> Iterator[_Requirement]:
    for dependency in dependant.dependencies:
        if isinstance(dependency.call, _Requirement):
            yield dependency.call
        yield from _requirements(dependency)


@dataclass(frozen=True, slots=True)
class RouteRequirement:
    methods: tuple[str, ...]
    path: str
    permission: Permission | None
    """None for ``public()`` routes."""


def _effective_dependant(context: RouteContext, route: APIRoute) -> Dependant:
    """The dependant FastAPI runs: with the including routers' dependencies, if any."""
    dependant = getattr(context, "dependant", None)
    return dependant if isinstance(dependant, Dependant) else route.dependant


def route_requirements(app: FastAPI) -> list[RouteRequirement]:
    """Every API route and what it requires; raises unless each declares exactly one."""
    framework = {app.openapi_url, app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url}
    found: list[RouteRequirement] = []
    problems = []
    for context in iter_route_contexts(app.routes):
        route, path = context.original_route, str(context.path)
        if isinstance(route, APIRoute):
            methods = tuple(sorted(context.methods or ()))
            requirements = list(_requirements(_effective_dependant(context, route)))
            if len(requirements) == 1:
                found.append(RouteRequirement(methods, path, requirements[0].permission))
            else:
                problems.append(
                    f"{','.join(methods)} {path}: {len(requirements)} permission declarations"
                )
        elif not (isinstance(route, Route) and path in framework):
            problems.append(f"{path}: not an API route")
    if problems:
        raise UndeclaredPermissionError("; ".join(problems))
    return found


def route_templates(app: FastAPI) -> dict[int, str]:
    """Full path template of each route object (keyed by ``id``), prefixes included and
    parameters written ``:name`` (``/api/v1/documents/:document_id``): what logs and metrics name
    a request by. A route object may be mounted only once."""
    templates: dict[int, str] = {}
    for context in iter_route_contexts(app.routes):
        key, path = id(context.original_route), _PARAM_RE.sub(r":\1", str(context.path))
        if templates.setdefault(key, path) != path:
            raise UndeclaredPermissionError(f"{path}: the same route is mounted twice")
    return templates


def check_routes(app: FastAPI) -> None:
    """Refuse to start unless every route declares exactly one permission or ``public()``."""
    route_requirements(app)
