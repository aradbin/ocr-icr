"""Tables owned by ``ocricr.core`` (ADR 0020). Other modules define theirs in their ``tables``."""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, DateTime, String, Table, func

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import TenantId

core_tenants = Table(
    "core_tenants",
    metadata,
    Column("id", TypedId(TenantId), primary_key=True),
    Column("code", String(64), nullable=False, unique=True),
    Column("display_name", String(200), nullable=False),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("status IN ('active', 'suspended')", name="status"),
    CheckConstraint("code ~ '^[a-z0-9][a-z0-9-]{1,62}$'", name="code_format"),
    comment="Tenant registry. Not tenant-scoped: the application role may only read it.",
)
