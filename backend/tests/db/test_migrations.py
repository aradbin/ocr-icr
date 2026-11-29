"""Migrations are reversible and match the table definitions (ADR 0020, CLAUDE.md)."""

from __future__ import annotations

import uuid

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text

from ocricr.admin import tables as _admin_tables  # noqa: F401 (registers tables)
from ocricr.core import tables as _core_tables  # noqa: F401 (registers tables)
from ocricr.core.db import include_name, metadata
from ocricr.export import tables as _export_tables  # noqa: F401 (registers tables)
from ocricr.ingestion import tables as _ingestion_tables  # noqa: F401 (registers tables)
from ocricr.pipeline import tables as _pipeline_tables  # noqa: F401 (registers tables)
from ocricr.review import tables as _review_tables  # noqa: F401 (registers tables)

from ..conftest import PgDatabase, alembic_config, migrate


def test_single_linear_history() -> None:
    script = ScriptDirectory.from_config(alembic_config())
    assert len(script.get_heads()) == 1
    for revision in script.walk_revisions():
        assert revision.module.downgrade.__code__.co_code != (lambda: None).__code__.co_code, (
            f"migration {revision.revision} has an empty downgrade"
        )


def test_upgrade_downgrade_upgrade(migrated: PgDatabase, owner_engine: Engine) -> None:
    migrate(owner_engine, "base", down=True)
    tables = set(inspect(owner_engine).get_table_names()) - {"alembic_version"}
    assert tables == set()
    migrate(owner_engine, "head")
    assert {"core_tenants"} <= set(inspect(owner_engine).get_table_names())


def test_tables_match_migrations(migrated: PgDatabase, owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        context = MigrationContext.configure(
            conn, opts={"compare_type": True, "include_name": include_name}
        )
        diff = compare_metadata(context, metadata)
    assert diff == []


def test_constraints_match_definitions(migrated: PgDatabase, owner_engine: Engine) -> None:
    """Autogenerate ignores check constraints; this compares every constraint name and definition.

    The table definitions are created in a scratch schema and compared with what migrations built.
    """
    query = text(
        "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
        "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = :schema AND c.relname <> 'alembic_version' AND NOT c.relispartition"
    )
    with owner_engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA drift_check"))
        try:
            metadata.create_all(conn.execution_options(schema_translate_map={None: "drift_check"}))
            expected = {tuple(r) for r in conn.execute(query, {"schema": "drift_check"})}
            actual = {tuple(r) for r in conn.execute(query, {"schema": "public"})}
        finally:
            conn.execute(text("DROP SCHEMA drift_check CASCADE"))
    assert expected
    assert actual == expected


def test_partitioning_the_pipeline_history_keeps_its_rows(
    migrated: PgDatabase, owner_engine: Engine
) -> None:
    """Migration 0013 rebuilds two tables as partitioned ones: rows, IDs and the identity
    survive the upgrade and the downgrade, for every tenant."""
    migrate(owner_engine, "0012", down=True)
    tenants = [uuid.uuid4(), uuid.uuid4()]
    try:
        with migrated.admin.begin() as conn:
            for i, tenant in enumerate(tenants):
                conn.execute(
                    text(
                        "INSERT INTO pipeline_document_events "
                        "(tenant_id, document_id, to_state, actor, at) "
                        "VALUES (:t, :d, 'received', 'system:test', :at)"
                    ),
                    {"t": tenant, "d": uuid.uuid4(), "at": f"2026-0{i + 3}-15T10:00:00+00:00"},
                )
                conn.execute(
                    text(
                        "INSERT INTO pipeline_stage_runs (tenant_id, document_id, stage, "
                        "component, component_version, attempt, outcome, started_at, finished_at) "
                        "VALUES (:t, :d, 'pipeline.qa', 'qa', '1', 1, 'succeeded', :at, :at)"
                    ),
                    {"t": tenant, "d": uuid.uuid4(), "at": "2026-05-01T00:00:00+00:00"},
                )
        query = text(
            "SELECT id, tenant_id, at FROM pipeline_document_events "
            "WHERE tenant_id = ANY(:t) ORDER BY id"
        )
        with migrated.admin.begin() as conn:
            before = conn.execute(query, {"t": tenants}).all()
        migrate(owner_engine, "0013")
        with migrated.admin.begin() as conn:
            assert conn.execute(query, {"t": tenants}).all() == before
            kind = conn.execute(
                text("SELECT relkind FROM pg_class WHERE relname = 'pipeline_document_events'")
            ).scalar_one()
            assert kind == "p"
            new_id = conn.execute(
                text(
                    "INSERT INTO pipeline_document_events "
                    "(tenant_id, document_id, to_state, actor, at) "
                    "VALUES (:t, :d, 'received', 'system:test', now()) RETURNING id"
                ),
                {"t": tenants[0], "d": uuid.uuid4()},
            ).scalar_one()
            assert new_id > max(r.id for r in before)
            runs = conn.execute(
                text("SELECT count(*) FROM pipeline_stage_runs WHERE tenant_id = ANY(:t)"),
                {"t": tenants},
            ).scalar_one()
            assert runs == 2
        migrate(owner_engine, "0012", down=True)
        with migrated.admin.begin() as conn:
            after = conn.execute(query, {"t": tenants}).all()
            assert after[: len(before)] == before
            kind = conn.execute(
                text("SELECT relkind FROM pg_class WHERE relname = 'pipeline_document_events'")
            ).scalar_one()
            assert kind == "r"
    finally:
        migrate(owner_engine, "head")
