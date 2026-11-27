"""Role mapping changes through maker-checker (Phase 1 plan §5.11, §5.12; ADRs 0027, 0029; T23).

A request adds and/or removes (IdP group, role) pairs. It must change something, may not add a
pair that exists or remove one that doesn't, and may never leave the tenant without a
``system_admin`` mapping: nobody could propose the next change.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import Connection, delete, select

from ocricr.admin.changes import ChangeError
from ocricr.admin.tables import admin_role_mappings
from ocricr.core.ids import ChangeRequestId
from ocricr.core.permissions import Permission, Role
from ocricr.core.tenancy import require_tenant

MAX_ITEMS: Final = 100

GroupName = Annotated[str, StringConstraints(min_length=1, max_length=255, strip_whitespace=True)]


class Mapping(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    group: GroupName
    role: Role


class RoleMappingsPayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    add: list[Mapping] = Field(default_factory=list, max_length=MAX_ITEMS)
    remove: list[Mapping] = Field(default_factory=list, max_length=MAX_ITEMS)


def _current(conn: Connection) -> set[tuple[str, Role]]:
    rows = conn.execute(select(admin_role_mappings.c.idp_group, admin_role_mappings.c.role))
    return {(r.idp_group, Role(r.role)) for r in rows}


class RoleMappingsChange:
    name: str = "role_mappings"
    payload_model: type[BaseModel] = RoleMappingsPayload
    propose_permission: Permission = Permission.SYSTEM_ADMIN
    approve_permission: Permission = Permission.SYSTEM_ADMIN

    def fingerprint(self, conn: Connection, payload: BaseModel) -> str:
        """All of the tenant's mappings: any change to them makes a pending request stale."""
        lines = sorted(f"{group}\t{role.value}" for group, role in _current(conn))
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()

    def validate(self, conn: Connection, payload: BaseModel) -> dict[str, Any]:
        if not isinstance(payload, RoleMappingsPayload):
            raise ChangeError(422, "payload_invalid")
        add = {(m.group, m.role) for m in payload.add}
        remove = {(m.group, m.role) for m in payload.remove}
        if not add and not remove:
            raise ChangeError(422, "change_empty")
        if add & remove:
            raise ChangeError(422, "change_contradictory")
        current = _current(conn)
        if add & current:
            raise ChangeError(422, "mapping_exists")
        if remove - current:
            raise ChangeError(422, "mapping_missing")
        after = (current | add) - remove
        if not any(role is Role.SYSTEM_ADMIN for _, role in after):
            raise ChangeError(422, "would_remove_last_system_admin")
        return {
            "add": [{"group": g, "role": r.value} for g, r in sorted(add)],
            "remove": [{"group": g, "role": r.value} for g, r in sorted(remove)],
        }

    def apply(
        self, conn: Connection, payload: BaseModel, change_id: ChangeRequestId, now: datetime
    ) -> None:
        if not isinstance(payload, RoleMappingsPayload):
            raise ChangeError(422, "payload_invalid")
        tenant = require_tenant()
        for item in payload.remove:
            conn.execute(
                delete(admin_role_mappings).where(
                    admin_role_mappings.c.idp_group == item.group,
                    admin_role_mappings.c.role == item.role.value,
                )
            )
        if payload.add:
            conn.execute(
                admin_role_mappings.insert(),
                [
                    {
                        "tenant_id": tenant,
                        "idp_group": item.group,
                        "role": item.role.value,
                        "created_at": now,
                        "created_by": f"change:{change_id}",
                    }
                    for item in payload.add
                ],
            )
