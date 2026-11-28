"""PostgreSQL access: engines, tenant-scoped transactions, typed ID columns and RLS DDL (ADR 0020).

Conventions:

- SQLAlchemy Core, not the ORM. Each module defines its tables on ``metadata`` in its own
  ``tables`` module, with table names prefixed by the module (``review_tasks``). Other modules never
  touch them.
- Tenant-scoped tables have a ``tenant_id`` column and row-level security
  (``tenant_isolation_sql``). Code reaches them only through ``tenant_transaction()``, which sets
  ``app.tenant_id`` for the current transaction from ``tenant_scope()``. Without it, a
  tenant-scoped table looks empty rather than showing every tenant.
- The application's login role is a member of ``ocricr_app``, owns nothing and cannot bypass RLS
  (``check_app_role``). Migrations run as a separate owner role.
- Bound parameters never appear in exception messages (``hide_parameters``), because they may hold
  personal data.
"""

from __future__ import annotations

import re
import ssl
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from sqlalchemy import (
    URL,
    ColumnElement,
    Connection,
    Dialect,
    Engine,
    MetaData,
    Uuid,
    and_,
    or_,
    text,
)
from sqlalchemy import create_engine as _sa_create_engine
from sqlalchemy.types import TypeDecorator

from ocricr.core.config import DatabaseSettings, Environment
from ocricr.core.ids import EntityId
from ocricr.core.tenancy import require_tenant

APP_GROUP_ROLE: Final = "ocricr_app"
"""Group role that holds the application's privileges. Login roles are made members of it."""
TENANT_SETTING: Final = "app.tenant_id"
"""Transaction-local setting read by the row-level security policies."""

NAMING_CONVENTION: Final = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
metadata = MetaData(naming_convention=NAMING_CONVENTION)
"""All tables of all modules. Migrations are checked against it (no drift)."""

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class DatabaseConfigError(ValueError):
    """The database settings are unsafe or incomplete."""


class UnsafeDatabaseRoleError(RuntimeError):
    """The application's login role could bypass row-level security."""


def _read_secret(path: Path | None) -> str | None:
    if path is None:
        return None
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        raise DatabaseConfigError("database password file is empty")
    return value


def connect_args(
    settings: DatabaseSettings, environment: Environment, *, migration: bool = False
) -> dict[str, Any]:
    """pg8000 connection arguments: TLS context, password, timeouts.

    TLS verifies the server certificate and host name against ``settings.ca_file`` only: the
    bank's CA, never a public trust store (ADR 0019). Disabling TLS is refused in production.
    """
    # pg8000 treats None as "try TLS without verifying the certificate, else plaintext", so
    # "disable" must pass False explicitly (ADR 0020).
    ssl_context: ssl.SSLContext | bool = False
    if settings.tls == "require":
        if settings.ca_file is None:
            raise DatabaseConfigError("database.ca_file is required when database.tls is 'require'")
        ssl_context = ssl.create_default_context(cafile=str(settings.ca_file))
        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
    elif environment is Environment.PROD:
        raise DatabaseConfigError("database.tls cannot be 'disable' in production")

    password = _read_secret(
        settings.migration_password_file if migration else settings.password_file
    )
    args: dict[str, Any] = {
        "ssl_context": ssl_context,
        "application_name": "ocricr-migrate" if migration else "ocricr",
        "startup_params": {"statement_timeout": str(settings.statement_timeout_ms)},
        "timeout": 10,
    }
    if password is not None:
        args["password"] = password
    return args


def make_engine(
    settings: DatabaseSettings, environment: Environment, *, migration: bool = False
) -> Engine:
    """Engine for the application role, or for the migration (owner) role (see ``connect_args``)."""
    url = URL.create(
        "postgresql+pg8000",
        username=settings.migration_user if migration else settings.user,
        host=settings.host,
        port=settings.port,
        database=settings.name,
    )
    return _sa_create_engine(
        url,
        connect_args=connect_args(settings, environment, migration=migration),
        pool_size=settings.pool_size,
        pool_pre_ping=True,
        hide_parameters=True,
    )


def check_app_role(engine: Engine) -> None:
    """Refuse to run if the login role could see other tenants' rows.

    A superuser, a role with BYPASSRLS, or the owner of tables would not be confined by
    row-level security. Called at startup of the api and worker processes.
    """
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).one()
        owned = conn.execute(
            text(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) "
                "AND n.nspname = current_schema()"
            )
        ).scalar_one()
    if row.rolsuper or row.rolbypassrls or owned:
        raise UnsafeDatabaseRoleError(
            "the application's database role must not be a superuser, bypass RLS or own tables"
        )


def check_database_encoding(engine: Engine) -> None:
    """Refuse a database that is not UTF-8 (BUILD_PLAN §4.3: Unicode from day one).

    ``SQL_ASCII`` (the default of clusters created with the C locale) stores bytes unchecked.
    """
    with engine.connect() as conn:
        encoding = conn.execute(
            text(
                "SELECT pg_encoding_to_char(encoding) FROM pg_database "
                "WHERE datname = current_database()"
            )
        ).scalar_one()
    if encoding != "UTF8":
        raise DatabaseConfigError("the database must use UTF8 encoding")


@contextmanager
def tenant_transaction(engine: Engine) -> Iterator[Connection]:
    """A transaction confined by RLS to the tenant of the enclosing ``tenant_scope()``.

    The setting is transaction-local, so it never leaks to the next user of a pooled connection.
    """
    tenant = require_tenant()
    with engine.begin() as conn:
        conn.execute(
            text("SELECT set_config(:name, :value, true)"),
            {"name": TENANT_SETTING, "value": str(tenant.uuid)},
        )
        yield conn


@contextmanager
def system_transaction(engine: Engine) -> Iterator[Connection]:
    """A transaction without a tenant, for registries such as ``core_tenants``.

    Tenant-scoped tables appear empty in it.
    """
    with engine.begin() as conn:
        yield conn


class TypedId[T: EntityId](TypeDecorator[T]):
    """A UUID column that reads and writes one typed ID class (``TypedId(TenantId)``)."""

    impl = Uuid
    cache_ok = True

    def __init__(self, id_type: type[T]) -> None:
        super().__init__(as_uuid=True)
        self.id_type = id_type

    def process_bind_param(self, value: T | None, dialect: Dialect) -> uuid.UUID | None:
        if value is None:
            return None
        if type(value) is not self.id_type:
            raise TypeError(f"expected a {self.id_type.__name__}")
        return value.uuid

    def process_result_value(self, value: Any | None, dialect: Dialect) -> T | None:
        if value is None:
            return None
        if not isinstance(value, uuid.UUID):
            raise TypeError("expected a UUID from the database")
        return self.id_type(value)


def _identifier(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError("not a valid lowercase SQL identifier")
    return name


def tenant_isolation_sql(table: str) -> list[str]:
    """DDL that confines a tenant-scoped table to the current tenant, owner included.

    Used by migrations, so its output must never change: add a new function instead.
    """
    t = _identifier(table)
    condition = f"tenant_id = NULLIF(current_setting('{TENANT_SETTING}', true), '')::uuid"
    return [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {t} USING ({condition}) WITH CHECK ({condition})",
    ]


def drop_tenant_isolation_sql(table: str) -> list[str]:
    """Reverse of ``tenant_isolation_sql`` for downgrades."""
    t = _identifier(table)
    return [
        f"DROP POLICY tenant_isolation ON {t}",
        f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY",
        f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY",
    ]


def grant_sql(table: str, privileges: tuple[str, ...]) -> str:
    """GRANT to the application group role. ``privileges`` from SELECT, INSERT, UPDATE, DELETE."""
    allowed = {"SELECT", "INSERT", "UPDATE", "DELETE"}
    if not privileges or not set(privileges) <= allowed:
        raise ValueError("privileges must be a non-empty subset of SELECT, INSERT, UPDATE, DELETE")
    return f"GRANT {', '.join(privileges)} ON {_identifier(table)} TO {APP_GROUP_ROLE}"


_PARTITION_NAME: Final = re.compile(r"^[a-z_]+_y\d{4}m\d{2}$")


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    """Alembic filter: monthly partitions (``<table>_yYYYYmMM``) are made by migrations and
    maintenance commands, not declared in the metadata."""
    return not (type_ == "table" and name is not None and _PARTITION_NAME.fullmatch(name))


def keyset_after(
    first: ColumnElement[Any],
    second: ColumnElement[Any],
    after: tuple[Any, Any],
    *,
    descending: bool = False,
) -> ColumnElement[bool]:
    """Rows after ``after`` in ``(first, second)`` order, for keyset pagination.

    Spelled out column by column, not as a row comparison, so each value is bound with its
    column's type (typed IDs, for one).
    """
    a, b = after
    if descending:
        return or_(first < a, and_(first == a, second < b))
    return or_(first > a, and_(first == a, second > b))
