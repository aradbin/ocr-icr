"""PostgreSQL and S3 fixtures (ADRs 0004, 0020).

Needs ``OCRICR_TEST_PG``: an SQLAlchemy URL of a role that may create databases and roles, e.g.
``postgresql+pg8000://postgres@localhost:5432/postgres``. Without it these tests are skipped,
unless ``OCRICR_TEST_PG_REQUIRED=1`` (set in CI), which turns the skip into a failure.

Each test session gets a fresh database and two fresh login roles: a migrator that owns the schema
and an application role that is a member of ``ocricr_app``. Passwords go through files, as in
production (ADR 0009).
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text

from ocricr.core.config import DatabaseSettings, Environment, S3Settings
from ocricr.core.db import make_engine
from ocricr.core.s3store import make_s3_client

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@dataclass(frozen=True)
class PgDatabase:
    admin: Engine
    """Superuser on the test database (for setting up cases the app role can't)."""
    settings: DatabaseSettings

    def engine(self, *, migration: bool = False) -> Engine:
        return make_engine(self.settings, Environment.TEST, migration=migration)


def alembic_config() -> Config:
    return Config(str(ALEMBIC_INI))


def migrate(engine: Engine, revision: str = "head", *, down: bool = False) -> None:
    cfg = alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        if down:
            command.downgrade(cfg, revision)
        else:
            command.upgrade(cfg, revision)


@pytest.fixture(scope="session")
def pg_server() -> Iterator[Engine]:
    url = os.environ.get("OCRICR_TEST_PG")
    if not url:
        if os.environ.get("OCRICR_TEST_PG_REQUIRED") == "1":
            pytest.fail("OCRICR_TEST_PG is not set but database tests are required")
        pytest.skip("OCRICR_TEST_PG not set: PostgreSQL tests skipped")
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def test_db(pg_server: Engine, tmp_path_factory: pytest.TempPathFactory) -> Iterator[PgDatabase]:
    suffix = secrets.token_hex(4)
    name, migrator, app = f"ocricr_test_{suffix}", f"ocricr_mig_{suffix}", f"ocricr_app_{suffix}"
    secret_dir = tmp_path_factory.mktemp("secrets")
    passwords = {role: secrets.token_urlsafe(24) for role in (migrator, app)}
    for role, password in passwords.items():
        (secret_dir / role).write_text(password + "\n", encoding="utf-8")

    with pg_server.connect() as conn:
        conn.execute(
            text(
                "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'ocricr_app') "
                "THEN CREATE ROLE ocricr_app NOLOGIN NOBYPASSRLS; END IF; END $$"
            )
        )
        # Identifiers are generated above, never user input; passwords can't be bound in DDL.
        conn.execute(text(f"CREATE ROLE {migrator} LOGIN PASSWORD '{passwords[migrator]}'"))
        conn.execute(
            text(
                f"CREATE ROLE {app} LOGIN NOBYPASSRLS PASSWORD '{passwords[app]}' "
                "IN ROLE ocricr_app"
            )
        )
        conn.execute(
            text(f"CREATE DATABASE {name} OWNER {migrator} ENCODING 'UTF8' TEMPLATE template0")
        )

    server_url = pg_server.url
    admin = create_engine(server_url.set(database=name), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f"ALTER SCHEMA public OWNER TO {migrator}"))
    settings = DatabaseSettings(
        host=server_url.host or "localhost",
        port=server_url.port or 5432,
        name=name,
        user=app,
        password_file=secret_dir / app,
        migration_user=migrator,
        migration_password_file=secret_dir / migrator,
        tls="disable",
        pool_size=2,
    )
    try:
        yield PgDatabase(admin=admin, settings=settings)
    finally:
        admin.dispose()
        with pg_server.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
            conn.execute(text(f"DROP ROLE IF EXISTS {app}"))
            conn.execute(text(f"DROP ROLE IF EXISTS {migrator}"))


@pytest.fixture(scope="session")
def migrated(test_db: PgDatabase) -> PgDatabase:
    """The test database migrated to head (once per session)."""
    engine = test_db.engine(migration=True)
    migrate(engine)
    engine.dispose()
    return test_db


@pytest.fixture
def app_engine(migrated: PgDatabase) -> Iterator[Engine]:
    engine = migrated.engine()
    yield engine
    engine.dispose()


@pytest.fixture
def owner_engine(migrated: PgDatabase) -> Iterator[Engine]:
    engine = migrated.engine(migration=True)
    yield engine
    engine.dispose()


# ---------------------------------------------------------------- S3 (SeaweedFS in CI, ADR 0004)


@dataclass(frozen=True)
class S3Target:
    settings: S3Settings


@pytest.fixture(scope="session")
def s3_target(tmp_path_factory: pytest.TempPathFactory) -> Iterator[S3Target]:
    """A fresh bucket on the S3 server named by ``OCRICR_TEST_S3`` (endpoint URL).

    Credentials come from ``OCRICR_TEST_S3_ACCESS_KEY`` and ``OCRICR_TEST_S3_SECRET_KEY``. Skipped
    without them, unless ``OCRICR_TEST_S3_REQUIRED=1`` (set in CI).
    """
    endpoint = os.environ.get("OCRICR_TEST_S3")
    access = os.environ.get("OCRICR_TEST_S3_ACCESS_KEY")
    secret = os.environ.get("OCRICR_TEST_S3_SECRET_KEY")
    if not (endpoint and access and secret):
        if os.environ.get("OCRICR_TEST_S3_REQUIRED") == "1":
            pytest.fail("OCRICR_TEST_S3* are not set but S3 tests are required")
        pytest.skip("OCRICR_TEST_S3 not set: S3 tests skipped")
    secret_dir = tmp_path_factory.mktemp("s3secrets")
    (secret_dir / "access").write_text(access + "\n", encoding="utf-8")
    (secret_dir / "secret").write_text(secret + "\n", encoding="utf-8")
    settings = S3Settings(
        endpoint_url=endpoint,
        bucket=f"ocricr-test-{secrets.token_hex(4)}",
        access_key_file=secret_dir / "access",
        secret_key_file=secret_dir / "secret",
        part_size_mb=5,
    )
    client = make_s3_client(settings, Environment.TEST)
    client.create_bucket(Bucket=settings.bucket)
    try:
        yield S3Target(settings)
    finally:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=settings.bucket):
            for item in page.get("Contents", []):
                client.delete_object(Bucket=settings.bucket, Key=item["Key"])
        client.delete_bucket(Bucket=settings.bucket)
