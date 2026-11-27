"""Audit log: monthly-partitioned, hash-chained per tenant (Phase 1 step 11b, ADR 0028).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_FIRST_MONTH = (2026, 11)
_MONTHS = 24


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def _months() -> list[tuple[int, int]]:
    year, month = _FIRST_MONTH
    out = []
    for _ in range(_MONTHS):
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def upgrade() -> None:
    op.create_table(
        "core_audit_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor", sa.String(64), nullable=True),
        sa.Column("targets", postgresql.JSONB(), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("request_id", sa.String(32), nullable=True),
        sa.Column("client_ip", sa.String(45), nullable=True),
        sa.Column("hash", sa.LargeBinary(32), nullable=False),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_core_audit_events_seq")),
        sa.CheckConstraint(
            "actor_kind IN ('user', 'api_client', 'system', 'anonymous')",
            name=op.f("ck_core_audit_events_actor"),
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure', 'denied')",
            name=op.f("ck_core_audit_events_outcome"),
        ),
        sa.PrimaryKeyConstraint("tenant_id", "at", "seq", name=op.f("pk_core_audit_events")),
        postgresql_partition_by="RANGE (at)",
        comment=(
            "Append-only audit log, partitioned by month, hash-chained per tenant (ADR 0028). "
            "No field values. The application role may only insert and select."
        ),
    )
    op.create_index("ix_core_audit_events_seq", "core_audit_events", ["tenant_id", "seq"])
    _isolate("core_audit_events")
    for year, month in _months():
        end = (year + 1, 1) if month == 12 else (year, month + 1)
        name = f"core_audit_events_y{year}m{month:02d}"
        op.execute(
            f"CREATE TABLE {name} PARTITION OF core_audit_events FOR VALUES "
            f"FROM ('{year}-{month:02d}-01 00:00:00+00') "
            f"TO ('{end[0]}-{end[1]:02d}-01 00:00:00+00')"
        )
        _isolate(name)
    op.create_table(
        "core_audit_chain_heads",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("hash", sa.LargeBinary(32), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("seq >= 0", name=op.f("ck_core_audit_chain_heads_seq")),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_core_audit_chain_heads")),
        comment="Last sequence number and hash of each tenant's audit chain; locked on append.",
    )
    _isolate("core_audit_chain_heads")
    # Insert and select only: no update, delete or truncate on events (T33). Partitions get no
    # grants at all; the application reaches them only through the parent and its policy.
    op.execute("REVOKE ALL ON core_audit_events FROM ocricr_app")
    op.execute("GRANT SELECT, INSERT ON core_audit_events TO ocricr_app")
    op.execute("GRANT SELECT, INSERT ON core_audit_chain_heads TO ocricr_app")
    op.execute("GRANT UPDATE (seq, hash, updated_at) ON core_audit_chain_heads TO ocricr_app")


def downgrade() -> None:
    op.drop_table("core_audit_chain_heads")
    op.drop_table("core_audit_events")  # with its partitions
