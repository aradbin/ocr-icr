"""Tenants of an installation (Phase 1 plan §5.17; ADR 0033 addendum, step 18c).

A tenant is created by the installation's operator with ``ocricr-admin tenants create`` as the
migration role: the application role may only read ``core_tenants`` (ADR 0020). The creation is
the first event of the new tenant's audit chain. Then ``roles bootstrap`` maps its first IdP
groups, and everything after that goes through maker-checker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.db import system_transaction, tenant_transaction
from ocricr.core.ids import TenantId
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import tenant_scope

CODE: Final = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
MAX_NAME: Final = 200


class TenantRefusedError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class TenantView:
    tenant_id: TenantId
    code: str
    display_name: str
    status: str
    created_at: datetime


def create_tenant(migration_engine: Engine, clock: Clock, code: str, name: str) -> TenantId:
    """Raises ``TenantRefusedError`` for an invalid or taken code, or an invalid name."""
    if not CODE.fullmatch(code):
        raise TenantRefusedError("codes are 2-63 lower-case letters, digits and hyphens")
    name = name.strip()
    if not name or len(name) > MAX_NAME or any(ord(c) < 32 for c in name):
        raise TenantRefusedError(f"names are 1-{MAX_NAME} printable characters")
    tenant = TenantId.new()
    try:
        with system_transaction(migration_engine) as conn:
            conn.execute(
                insert(core_tenants).values(
                    id=tenant, code=code, display_name=name, created_at=clock.now()
                )
            )
    except IntegrityError:
        raise TenantRefusedError("a tenant with this code exists") from None
    with tenant_scope(tenant), tenant_transaction(migration_engine) as conn:
        AuditLog(clock).append(
            conn,
            AuditEvent(
                AuditType.TENANT_CREATED,
                ActorKind.SYSTEM,
                actor="ocricr-admin",
                targets={"tenant": tenant},
            ),
        )
    return tenant


def list_tenants(engine: Engine) -> list[TenantView]:
    with system_transaction(engine) as conn:
        rows = conn.execute(select(core_tenants).order_by(core_tenants.c.code)).all()
    return [TenantView(r.id, r.code, r.display_name, r.status, r.created_at) for r in rows]
