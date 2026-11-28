"""Alembic environment (ADR 0020).

Online: connects as the migration (owner) role from ``OCRICR_DATABASE__*`` settings, or uses a
connection passed in ``config.attributes["connection"]`` (tests, the admin CLI). Offline
(``alembic upgrade head --sql``): prints the SQL for a bank DBA to review and run.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

from ocricr.admin import tables as _admin_tables  # noqa: F401 (registers tables)
from ocricr.core import tables as _core_tables  # noqa: F401 (registers tables)
from ocricr.core.config import load_settings
from ocricr.core.db import include_name, make_engine, metadata
from ocricr.ingestion import tables as _ingestion_tables  # noqa: F401 (registers tables)
from ocricr.pipeline import tables as _pipeline_tables  # noqa: F401 (registers tables)
from ocricr.review import tables as _review_tables  # noqa: F401 (registers tables)

# Every module's tables are imported above, so drift checks see them.

config = context.config


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        transaction_per_migration=True,
        compare_type=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=metadata,
        literal_binds=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    settings = load_settings()
    engine = make_engine(settings.database, settings.environment, migration=True)
    try:
        with engine.connect() as conn:
            _run(conn)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
