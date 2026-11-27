"""Partition document events and stage runs by month (Phase 1 step 11c; ADRs 0028, 0034).

Both tables are rebuilt as partitioned tables and their rows copied, keeping IDs. Partitions run
from 2026-01 to 2028-10 (the audit log's horizon); ``ocricr-admin partitions`` adds more. The
downgrade rebuilds the plain tables with their rows.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-27
"""

from collections.abc import Callable, Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_FIRST = (2026, 1)
_LAST = (2028, 10)


def _isolate(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )


def _months() -> list[tuple[int, int]]:
    year, month = _FIRST
    out = []
    while (year, month) <= _LAST:
        out.append((year, month))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return out


def _events_columns() -> list[sa.schema.SchemaItem]:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("from_state", sa.String(16), nullable=True),
        sa.Column("to_state", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(128), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    ]


def _runs_columns() -> list[sa.schema.SchemaItem]:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("component", sa.String(64), nullable=False),
        sa.Column("component_version", sa.String(64), nullable=False),
        sa.Column("attempt", sa.SmallInteger(), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'retry', 'dead')", name=op.f("ck_pipeline_stage_runs_outcome")
        ),
        sa.CheckConstraint("finished_at >= started_at", name=op.f("ck_pipeline_stage_runs_timing")),
    ]


_TABLES: dict[str, tuple[str, Callable[[], list[sa.schema.SchemaItem]], str]] = {
    "pipeline_document_events": (
        "at",
        _events_columns,
        "Every document state transition, in order (BUILD_PLAN 2.5).",
    ),
    "pipeline_stage_runs": (
        "started_at",
        _runs_columns,
        "Timing of every stage run per document (StageRun in results; BUILD_PLAN 6.2).",
    ),
}


def _copy(source: str, target: str, items: list[sa.schema.SchemaItem]) -> None:
    """All rows of every tenant, keeping IDs; the identity continues after the largest. Table
    names are this module's constants, never input."""
    names = ", ".join(c.name for c in items if isinstance(c, sa.Column))
    for table in (source, target):  # the owner sees every tenant only while not forced
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        f"INSERT INTO {target} ({names}) OVERRIDING SYSTEM VALUE "  # noqa: S608 - constants
        f"SELECT {names} FROM {source}"
    )
    op.execute(
        f"SELECT setval(pg_get_serial_sequence('{target}', 'id'), "  # noqa: S608 - constants
        f"COALESCE((SELECT max(id) FROM {target}), 0) + 1, false)"
    )
    for table in (source, target):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def _restore_not_null_names(table: str) -> None:
    """PostgreSQL 18 names NOT NULL constraints; while the old table existed, the new one's got a
    ``1`` suffix. Give them their usual names back (renames recurse to partitions)."""
    op.execute(
        "DO $$ DECLARE r record; BEGIN "  # noqa: S608 - table names are module constants
        "FOR r IN SELECT conname FROM pg_constraint "
        f"WHERE conrelid = '{table}'::regclass AND contype = 'n' AND conname ~ '_not_null1$' "
        f"LOOP EXECUTE format('ALTER TABLE {table} RENAME CONSTRAINT %I TO %I', "
        "r.conname, left(r.conname, -1)); END LOOP; END $$"
    )


def _set_aside(table: str, suffix: str) -> str:
    aside = f"{table}_{suffix}"
    op.execute(f"ALTER TABLE {table} RENAME TO {aside}")
    op.execute(f"ALTER INDEX pk_{table} RENAME TO pk_{aside}")
    op.execute(f"ALTER INDEX ix_{table}_document RENAME TO ix_{aside}_document")
    return aside


def upgrade() -> None:
    for table, (column, columns, comment) in _TABLES.items():
        old = _set_aside(table, "unpartitioned")
        op.create_table(
            table,
            *columns(),
            sa.PrimaryKeyConstraint("id", column, name=op.f(f"pk_{table}")),
            postgresql_partition_by=f"RANGE ({column})",
            comment=comment,
        )
        op.create_index(f"ix_{table}_document", table, ["document_id", "id"])
        _isolate(table)
        for year, month in _months():
            end = (year + 1, 1) if month == 12 else (year, month + 1)
            name = f"{table}_y{year}m{month:02d}"
            op.execute(
                f"CREATE TABLE {name} PARTITION OF {table} FOR VALUES "
                f"FROM ('{year}-{month:02d}-01 00:00:00+00') "
                f"TO ('{end[0]}-{end[1]:02d}-01 00:00:00+00')"
            )
            _isolate(name)
        _copy(old, table, columns())
        op.drop_table(old)
        _restore_not_null_names(table)
        # History: insert-only for the application; no grants on the partitions themselves.
        op.execute(f"GRANT SELECT, INSERT ON {table} TO ocricr_app")


def downgrade() -> None:
    for table, (_, columns, comment) in _TABLES.items():
        partitioned = _set_aside(table, "partitioned")
        op.create_table(
            table,
            *columns(),
            sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
            comment=comment,
        )
        op.create_index(f"ix_{table}_document", table, ["document_id", "id"])
        _isolate(table)
        _copy(partitioned, table, columns())
        op.drop_table(partitioned)  # with its partitions
        _restore_not_null_names(table)
        op.execute(f"GRANT SELECT, INSERT ON {table} TO ocricr_app")
