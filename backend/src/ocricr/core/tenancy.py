"""Tenant context (BUILD_PLAN §4.2 item 6: tenant is a first-class concept).

Request handlers and job runners enter a tenant scope; code that touches tenant data calls
``require_tenant()``. The structured logger adds the current tenant to every record.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from ocricr.core.ids import TenantId

_current_tenant: ContextVar[TenantId | None] = ContextVar("ocricr_tenant", default=None)


class NoTenantError(RuntimeError):
    """Tenant-scoped code ran outside a tenant scope."""


@contextmanager
def tenant_scope(tenant: TenantId) -> Iterator[TenantId]:
    if not isinstance(tenant, TenantId):
        raise TypeError("tenant_scope needs a TenantId")
    token = _current_tenant.set(tenant)
    try:
        yield tenant
    finally:
        _current_tenant.reset(token)


def current_tenant() -> TenantId | None:
    return _current_tenant.get()


def require_tenant() -> TenantId:
    tenant = _current_tenant.get()
    if tenant is None:
        raise NoTenantError("this operation must run inside tenant_scope()")
    return tenant
