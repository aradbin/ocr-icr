"""Engines, tenant isolation, role safety and PII-safe errors (ADR 0020)."""

from __future__ import annotations

import io
import logging
import secrets
import ssl
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Column, Engine, String, Table, create_engine, insert, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from ocricr.core.config import DatabaseSettings, Environment
from ocricr.core.db import (
    DatabaseConfigError,
    TypedId,
    UnsafeDatabaseRoleError,
    check_app_role,
    check_database_encoding,
    connect_args,
    drop_tenant_isolation_sql,
    grant_sql,
    make_engine,
    metadata,
    system_transaction,
    tenant_isolation_sql,
    tenant_transaction,
)
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.log import configure_logging, get_logger, is_strict, set_strict
from ocricr.core.tables import RLS_EXEMPT, core_tenants
from ocricr.core.tenancy import NoTenantError, tenant_scope

from ..conftest import PgDatabase

CANARY = "CANARY-1234567890-PII"

# A tenant-scoped table that exists only in tests, to exercise the RLS helpers.
probe = Table(
    "test_probe",
    metadata.__class__(),  # not registered on the real metadata
    Column("id", TypedId(DocumentId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("note", String(100)),
)


@pytest.fixture
def probe_table(migrated: PgDatabase, owner_engine: Engine) -> Iterator[Table]:
    with owner_engine.begin() as conn:
        probe.create(conn)
        for statement in tenant_isolation_sql("test_probe"):
            conn.execute(text(statement))
        conn.execute(text(grant_sql("test_probe", ("SELECT", "INSERT"))))
    yield probe
    with owner_engine.begin() as conn:
        for statement in drop_tenant_isolation_sql("test_probe"):
            conn.execute(text(statement))
        probe.drop(conn)


# ---------------------------------------------------------------- settings and engines


def test_password_comes_from_file_and_never_from_url(test_db: PgDatabase) -> None:
    engine = test_db.engine()
    try:
        assert engine.url.password is None
        with engine.connect() as conn:
            assert conn.execute(text("SELECT current_user")).scalar_one() == test_db.settings.user
    finally:
        engine.dispose()


def test_tls_cannot_be_disabled_in_production() -> None:
    with pytest.raises(DatabaseConfigError, match="production"):
        make_engine(DatabaseSettings(tls="disable"), Environment.PROD)


def test_tls_requires_the_bank_ca(tmp_path: Path) -> None:
    with pytest.raises(DatabaseConfigError, match="ca_file"):
        make_engine(DatabaseSettings(), Environment.PROD)


def test_tls_disable_means_plaintext_not_unverified_tls(app_engine: Engine) -> None:
    with app_engine.connect() as conn:
        ssl_in_use = conn.execute(
            text("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")
        ).scalar_one()
    assert ssl_in_use is False


def test_tls_require_verifies_certificate_and_host_name() -> None:
    ca = Path(ssl.get_default_verify_paths().openssl_cafile or "")
    if not ca.is_file():
        pytest.skip("no CA file on this machine to build a context from")
    args = connect_args(DatabaseSettings(ca_file=ca), Environment.PROD)
    context = args["ssl_context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_empty_password_file_rejected(tmp_path: Path) -> None:
    empty = tmp_path / "pw"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(DatabaseConfigError, match="empty"):
        make_engine(DatabaseSettings(tls="disable", password_file=empty), Environment.TEST)


def test_statement_timeout_applied(app_engine: Engine, migrated: PgDatabase) -> None:
    with app_engine.connect() as conn:
        timeout = conn.execute(text("SHOW statement_timeout")).scalar_one()
    assert timeout == "30s"


def test_utf8_database_accepted_and_others_refused(app_engine: Engine, pg_server: Engine) -> None:
    check_database_encoding(app_engine)
    name = f"ocricr_ascii_{secrets.token_hex(4)}"
    with pg_server.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {name} ENCODING 'SQL_ASCII' TEMPLATE template0"))
    engine = create_engine(pg_server.url.set(database=name))
    try:
        with pytest.raises(DatabaseConfigError, match="UTF8"):
            check_database_encoding(engine)
    finally:
        engine.dispose()
        with pg_server.connect() as conn:
            conn.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))


# ---------------------------------------------------------------- role safety


def test_app_role_passes_safety_check(app_engine: Engine) -> None:
    check_app_role(app_engine)


def test_owner_and_superuser_fail_safety_check(owner_engine: Engine, migrated: PgDatabase) -> None:
    with pytest.raises(UnsafeDatabaseRoleError):
        check_app_role(owner_engine)
    with pytest.raises(UnsafeDatabaseRoleError):
        check_app_role(migrated.admin)


def test_app_role_cannot_change_schema_or_registry(app_engine: Engine) -> None:
    with pytest.raises(ProgrammingError), app_engine.begin() as conn:
        conn.execute(text("CREATE TABLE sneaky (id int)"))
    with pytest.raises(ProgrammingError), system_transaction(app_engine) as conn:
        conn.execute(insert(core_tenants).values(id=TenantId.new(), code="x1", display_name="X"))


# ---------------------------------------------------------------- tenant isolation


def _seed_two_tenants(admin: Engine) -> tuple[TenantId, TenantId]:
    a, b = TenantId.new(), TenantId.new()
    with admin.begin() as conn:
        for tenant in (a, b):
            for note in ("one", "two"):
                conn.execute(insert(probe).values(id=DocumentId.new(), tenant_id=tenant, note=note))
    return a, b


def test_rls_confines_reads_and_writes_to_the_scoped_tenant(
    probe_table: Table, app_engine: Engine, migrated: PgDatabase
) -> None:
    a, b = _seed_two_tenants(migrated.admin)

    with tenant_scope(a), tenant_transaction(app_engine) as conn:
        tenants = set(conn.execute(select(probe_table.c.tenant_id)).scalars())
        assert tenants == {a}
        conn.execute(insert(probe_table).values(id=DocumentId.new(), tenant_id=a, note="new"))

    with (
        pytest.raises(ProgrammingError, match="row-level security"),
        tenant_scope(a),
        tenant_transaction(app_engine) as conn,
    ):
        conn.execute(insert(probe_table).values(id=DocumentId.new(), tenant_id=b, note="x"))


def test_without_tenant_setting_tables_look_empty(probe_table: Table, app_engine: Engine) -> None:
    with system_transaction(app_engine) as conn:
        assert conn.execute(select(probe_table)).all() == []


def test_tenant_setting_does_not_leak_to_the_next_transaction(
    probe_table: Table, migrated: PgDatabase
) -> None:
    a, _ = _seed_two_tenants(migrated.admin)
    settings = migrated.settings.model_copy(update={"pool_size": 1})
    engine = make_engine(settings, Environment.TEST)
    try:
        with tenant_scope(a), tenant_transaction(engine) as conn:
            assert conn.execute(select(probe_table)).all()
        with system_transaction(engine) as conn:  # same pooled connection
            assert conn.execute(select(probe_table)).all() == []
    finally:
        engine.dispose()


def test_tenant_transaction_needs_a_tenant_scope(app_engine: Engine) -> None:
    with pytest.raises(NoTenantError), tenant_transaction(app_engine):
        pass


def test_every_tenant_scoped_table_has_forced_rls(probe_table: Table, owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
                "EXISTS (SELECT FROM pg_policy p WHERE p.polrelid = c.oid) "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
            )
        ).all()
    assert rows, "the probe table at least must be found"
    exempt = {name for name, table in metadata.tables.items() if RLS_EXEMPT in table.info}
    unprotected = [r[0] for r in rows if not (r[1] and r[2] and r[3]) and r[0] not in exempt]
    assert unprotected == []
    for name in exempt:  # an exemption must say why
        assert len(metadata.tables[name].info[RLS_EXEMPT]) > 20


# ---------------------------------------------------------------- typed IDs and PII-safe errors


def test_typed_ids_round_trip_and_reject_wrong_types(
    migrated: PgDatabase, app_engine: Engine
) -> None:
    tenant = TenantId.new()
    with migrated.admin.begin() as conn:
        conn.execute(insert(core_tenants).values(id=tenant, code="demo-bank", display_name="Demo"))
    with system_transaction(app_engine) as conn:
        found = conn.execute(select(core_tenants.c.id).where(core_tenants.c.code == "demo-bank"))
        assert found.scalar_one() == tenant
    with pytest.raises(Exception, match="expected a TenantId"), system_transaction(app_engine) as c:
        c.execute(select(core_tenants).where(core_tenants.c.id == DocumentId.new()))


def test_bound_values_are_hidden_from_sqlalchemy_errors(
    probe_table: Table, app_engine: Engine
) -> None:
    tenant = TenantId.new()
    with (
        pytest.raises(DBAPIError) as excinfo,
        tenant_scope(tenant),
        tenant_transaction(app_engine) as conn,
    ):
        conn.execute(
            insert(probe_table).values(id=DocumentId.new(), tenant_id=tenant, note=CANARY * 9)
        )
    assert "parameters hidden" in str(excinfo.value)
    assert CANARY not in str(excinfo.value)


def test_server_error_text_can_echo_values_but_never_reaches_logs(app_engine: Engine) -> None:
    """PostgreSQL's own messages may quote values ('invalid input syntax ... "<value>"').

    So database exceptions are only ever logged through the safe logger, which keeps exception
    types and frames but drops messages (ADR 0012).
    """
    with pytest.raises(DBAPIError) as excinfo, app_engine.connect() as conn:
        conn.execute(text("SELECT CAST(:v AS integer)"), {"v": CANARY})
    assert CANARY in str(excinfo.value)  # the risk this test guards against

    root = logging.getLogger()
    saved_handlers, saved_level, saved_strict = list(root.handlers), root.level, is_strict()
    buffer = io.StringIO()
    try:
        configure_logging(level="INFO", strict=True, stream=buffer)
        get_logger("ocricr.test").error("db.query_failed", exc=excinfo.value)
        logging.getLogger("sqlalchemy.engine").error("failed: %s", excinfo.value)
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        set_strict(saved_strict)
    output = buffer.getvalue()
    assert "db.query_failed" in output
    assert CANARY not in output
