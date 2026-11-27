"""Roles from IdP groups (Phase 1 plan §5.11; ADR 0027).

A user's roles are looked up on every request from the groups their IdP put in the ID token, so a
mapping change or a group removed at the IdP takes effect at the next request, not the next sign-in.

The application role can only read mappings. A fresh installation gets its first mappings from
``ocricr-admin roles bootstrap`` (run with the migration role, refused once any mapping exists);
every later change goes through maker-checker (step 12, plan §5.12; threat T23).
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import Engine, func, select

from ocricr.admin.tables import admin_role_mappings
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import TenantId
from ocricr.core.log import get_logger
from ocricr.core.permissions import Role
from ocricr.core.tenancy import tenant_scope

log = get_logger(__name__)


class BootstrapRefusedError(RuntimeError):
    pass


class RoleMappings:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def roles_for(self, tenant: TenantId, groups: Sequence[str]) -> frozenset[Role]:
        if not groups:
            return frozenset()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            found = conn.execute(
                select(admin_role_mappings.c.role)
                .where(admin_role_mappings.c.idp_group.in_(list(groups)))
                .distinct()
            ).scalars()
            return frozenset(Role(r) for r in found)

    def all(self, tenant: TenantId) -> list[tuple[str, Role]]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                select(admin_role_mappings.c.idp_group, admin_role_mappings.c.role).order_by(
                    admin_role_mappings.c.idp_group, admin_role_mappings.c.role
                )
            ).all()
        return [(r.idp_group, Role(r.role)) for r in rows]


def bootstrap(
    migration_engine: Engine, clock: Clock, tenant: TenantId, mappings: Sequence[tuple[str, Role]]
) -> None:
    """First mappings of a fresh tenant. Refused if the tenant has any mapping already, or if no
    system admin would be mapped (someone must be able to propose the next change)."""
    if not any(role is Role.SYSTEM_ADMIN for _, role in mappings):
        raise BootstrapRefusedError("the bootstrap must map at least one group to system_admin")
    if any(not group or len(group) > 255 for group, _ in mappings):
        raise BootstrapRefusedError("IdP group names are 1-255 characters")
    with tenant_scope(tenant), tenant_transaction(migration_engine) as conn:
        existing = conn.execute(select(func.count()).select_from(admin_role_mappings)).scalar_one()
        if existing:
            raise BootstrapRefusedError(
                "the tenant already has role mappings; changes go through maker-checker"
            )
        now = clock.now()
        conn.execute(
            admin_role_mappings.insert(),
            [
                {
                    "tenant_id": tenant,
                    "idp_group": group,
                    "role": role.value,
                    "created_at": now,
                    "created_by": "bootstrap",
                }
                for group, role in dict.fromkeys(mappings)
            ],
        )
        AuditLog(clock).append(
            conn,
            AuditEvent(AuditType.ROLES_BOOTSTRAPPED, ActorKind.SYSTEM, actor="ocricr-admin"),
        )
    log.info("admin.roles_bootstrapped", tenant=tenant, mappings=len(set(mappings)))
