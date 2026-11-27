"""Monthly partitions of the append-only tables (Phase 1 plan §5.1; ADRs 0028, 0034).

The audit log, document events and stage runs are partitioned by month. Partitions are named
``<table>_yYYYYmMM`` and carry the same forced tenant policy as their parent. There is no default
partition: a row for a month without one fails, so partitions are created ahead of time by
``ocricr-admin partitions`` (migration role), and the worker warns 60 days before they run out.

The partitioned tables are found in the database catalog, so this module needs no list of them.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import Connection, Engine, text

from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr

log = get_logger(__name__)

HORIZON_WARNING: Final = timedelta(days=60)
_NAME: Final = re.compile(r"^(?P<parent>[a-z_]+)_y(?P<year>\d{4})m(?P<month>\d{2})$")
_IDENT: Final = re.compile(r"^[a-z_]+$")
_CONDITION: Final = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def _next(year: int, month: int) -> tuple[int, int]:
    return (year + 1, 1) if month == 12 else (year, month + 1)


def partitioned_tables(conn: Connection) -> list[str]:
    return sorted(
        conn.execute(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind = 'p' AND n.nspname = 'public'"
            )
        ).scalars()
    )


def months(conn: Connection, parent: str) -> list[tuple[int, int]]:
    names = conn.execute(
        text(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = :parent"
        ),
        {"parent": parent},
    ).scalars()
    found = []
    for name in names:
        match = _NAME.fullmatch(name)
        if match and match["parent"] == parent:
            found.append((int(match["year"]), int(match["month"])))
    return sorted(found)


def horizon(engine: Engine, parent: str) -> datetime | None:
    """When the last partition of ``parent`` ends: rows after that fail."""
    with engine.connect() as conn:
        covered = months(conn, parent)
    if not covered:
        return None
    year, month = _next(*covered[-1])
    return datetime(year, month, 1, tzinfo=UTC)


def create(conn: Connection, parent: str, year: int, month: int) -> str:
    """One month's partition, under the tenant policy (needs the owner role)."""
    if not _IDENT.fullmatch(parent):
        raise ValueError("table names are lowercase identifiers")
    end = _next(year, month)
    name = f"{parent}_y{year}m{month:02d}"
    conn.execute(
        text(
            f"CREATE TABLE {name} PARTITION OF {parent} FOR VALUES "
            f"FROM ('{year}-{month:02d}-01 00:00:00+00') "
            f"TO ('{end[0]}-{end[1]:02d}-01 00:00:00+00')"
        )
    )
    conn.execute(text(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY"))
    conn.execute(text(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY"))
    conn.execute(
        text(
            f"CREATE POLICY tenant_isolation ON {name} "
            f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
        )
    )
    return name


def ensure(migration_engine: Engine, today: datetime, months_ahead: int) -> list[str]:
    """Create every partitioned table's partitions from this month to ``months_ahead`` on."""
    created = []
    with migration_engine.begin() as conn:
        for parent in partitioned_tables(conn):
            existing = set(months(conn, parent))
            year, month = today.astimezone(UTC).year, today.astimezone(UTC).month
            for _ in range(months_ahead + 1):
                if (year, month) not in existing:
                    created.append(create(conn, parent, year, month))
                year, month = _next(year, month)
    return created


def check_horizons(engine: Engine, now: datetime) -> bool:
    """Log a warning for tables whose partitions end within 60 days, an error for any that already
    have; False in that case."""
    with engine.connect() as conn:
        parents = partitioned_tables(conn)
    ok = True
    for parent in parents:
        end = horizon(engine, parent)
        if end is None or end <= now:
            log.error("partitions.exhausted", table=SafeStr(parent))
            ok = False
        elif end - now < HORIZON_WARNING:
            log.warning(
                "partitions.ending", table=SafeStr(parent), ends=end, days_left=(end - now).days
            )
    return ok
