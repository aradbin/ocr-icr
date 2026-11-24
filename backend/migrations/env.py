"""Alembic environment (ADR 0020).

Online: connects as the migration (owner) role from ``OCRICR_DATABASE__*`` settings, or uses a
connection passed in ``config.attributes["connection"]`` (tests, the admin CLI). Offline
(``alembic upgrade head --sql``): prints the SQL for a bank DBA to review and run.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

import ocricr.core.tables  # noqa: F401  (registers core tables on metadata)
from ocricr.core.config import load_settings
from ocricr.core.db import make_engine, metadata

# Feature modules' tables are imported here as they are added, so drift checks see them.

config = context.config


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        transaction_per_migration=True,
        compare_type=True,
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
