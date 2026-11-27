"""Tables owned by ``ocricr.core`` (ADR 0020). Other modules define theirs in their ``tables``."""

from __future__ import annotations

from typing import Final

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import JobId, TenantId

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

RLS_EXEMPT: Final = "rls_exempt"
"""``Table.info`` key: why a table with ``tenant_id`` is not confined by row-level security."""

core_jobs = Table(
    "core_jobs",
    metadata,
    Column("id", TypedId(JobId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("kind", String(100), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("max_attempts", SmallInteger, nullable=False),
    Column("state", String(16), nullable=False),
    Column("attempts", SmallInteger, nullable=False),
    Column("available_at", DateTime(timezone=True), nullable=False),
    Column("enqueued_at", DateTime(timezone=True), nullable=False),
    Column("lease_token", String(64)),
    Column("lease_expires_at", DateTime(timezone=True)),
    Column("last_reason", String(128)),
    Column("finished_at", DateTime(timezone=True)),
    Column("routed_at", DateTime(timezone=True)),
    CheckConstraint("state IN ('queued', 'running', 'succeeded', 'dead')", name="state"),
    CheckConstraint("attempts >= 0 AND attempts <= max_attempts", name="attempts"),
    Index("uq_core_jobs_tenant_key", "tenant_id", "idempotency_key", unique=True),
    Index(
        "ix_core_jobs_claim",
        "kind",
        "available_at",
        "enqueued_at",
        postgresql_where=text("state IN ('queued', 'running')"),
    ),
    Index("ix_core_jobs_dead", "tenant_id", postgresql_where=text("state = 'dead'")),
    Index(
        "ix_core_jobs_unrouted",
        "kind",
        "enqueued_at",
        postgresql_where=text("state = 'dead' AND routed_at IS NULL"),
    ),
    comment="Job queue (ADR 0005). References only, never document content.",
    info={
        RLS_EXEMPT: "workers claim jobs across tenants before entering a tenant scope; payloads "
        "hold references only (T13)"
    },
)

core_data_keys = Table(
    "core_data_keys",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("purpose", String(32), nullable=False),
    Column("version", Integer, nullable=False),
    Column("kek_id", String(64), nullable=False),
    Column("wrapped_key", LargeBinary, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("tenant_id", "purpose", "version"),
    CheckConstraint("purpose IN ('objects', 'field_values')", name="purpose"),
    CheckConstraint("version >= 1", name="version"),
    comment="Wrapped data-encryption keys (ADR 0021). Insert-only for the application role.",
)

core_audit_events = Table(
    "core_audit_events",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("seq", BigInteger, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("actor_kind", String(16), nullable=False),
    Column("actor", String(64)),
    Column("targets", JSONB, nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("reason", String(64)),
    Column("request_id", String(32)),
    Column("client_ip", String(45)),
    Column("hash", LargeBinary(32), nullable=False),
    PrimaryKeyConstraint("tenant_id", "at", "seq"),
    CheckConstraint("seq >= 1", name="seq"),
    CheckConstraint("actor_kind IN ('user', 'api_client', 'system', 'anonymous')", name="actor"),
    CheckConstraint("outcome IN ('success', 'failure', 'denied')", name="outcome"),
    Index("ix_core_audit_events_seq", "tenant_id", "seq"),
    postgresql_partition_by="RANGE (at)",
    comment=(
        "Append-only audit log, partitioned by month, hash-chained per tenant (ADR 0028). "
        "No field values. The application role may only insert and select."
    ),
)

core_audit_chain_heads = Table(
    "core_audit_chain_heads",
    metadata,
    Column("tenant_id", TypedId(TenantId), primary_key=True),
    Column("seq", BigInteger, nullable=False),
    Column("hash", LargeBinary(32), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("seq >= 0", name="seq"),
    comment="Last sequence number and hash of each tenant's audit chain; locked on append.",
)
