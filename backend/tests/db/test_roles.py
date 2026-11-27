"""Role mappings in PostgreSQL, their bootstrap and their effect on sign-in (ADR 0027)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.admin import cli
from ocricr.admin.api import BootstrapRefusedError, RoleMappings, bootstrap
from ocricr.admin.tables import admin_role_mappings
from ocricr.core.clock import FakeClock
from ocricr.core.config import Environment, Settings
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import TenantId
from ocricr.core.permissions import Role
from ocricr.core.tenancy import tenant_scope

from ..conftest import PgDatabase
from .test_auth_flow import Env

CLOCK = FakeClock(datetime(2026, 11, 27, tzinfo=UTC))
ADMINS = ("ocr-admins", Role.SYSTEM_ADMIN)


@pytest.fixture
def owner(migrated: PgDatabase) -> Iterator[Engine]:
    engine = migrated.engine(migration=True)
    yield engine
    engine.dispose()


def test_bootstrap_maps_groups_once(owner: Engine, app_engine: Engine) -> None:
    tenant = TenantId.new()
    bootstrap(owner, CLOCK, tenant, [ADMINS, ("ocr-operators", Role.OPERATOR)])
    mappings = RoleMappings(app_engine)
    assert mappings.all(tenant) == [
        ("ocr-admins", Role.SYSTEM_ADMIN),
        ("ocr-operators", Role.OPERATOR),
    ]
    assert mappings.roles_for(tenant, ["ocr-operators", "unrelated"]) == {Role.OPERATOR}
    assert mappings.roles_for(tenant, []) == frozenset()
    with pytest.raises(BootstrapRefusedError, match="maker-checker"):
        bootstrap(owner, CLOCK, tenant, [ADMINS])


def test_bootstrap_needs_a_system_admin(owner: Engine) -> None:
    with pytest.raises(BootstrapRefusedError, match="system_admin"):
        bootstrap(owner, CLOCK, TenantId.new(), [("ocr-operators", Role.OPERATOR)])


def test_mappings_are_tenant_scoped(owner: Engine, app_engine: Engine) -> None:
    one, two = TenantId.new(), TenantId.new()
    bootstrap(owner, CLOCK, one, [ADMINS])
    assert RoleMappings(app_engine).roles_for(two, ["ocr-admins"]) == frozenset()
    bootstrap(owner, CLOCK, two, [("other-admins", Role.SYSTEM_ADMIN)])  # its own first install
    assert RoleMappings(app_engine).all(two) == [("other-admins", Role.SYSTEM_ADMIN)]


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE admin_role_mappings SET role = 'system_admin'",
        "TRUNCATE admin_role_mappings",
    ],
)
def test_the_application_role_cannot_rewrite_mappings(app_engine: Engine, statement: str) -> None:
    """Insert and delete are granted for approved change requests only (ADR 0029); nothing
    rewrites a mapping in place, and nothing empties the table."""
    tenant = TenantId.new()
    with (
        pytest.raises(DBAPIError) as caught,
        tenant_scope(tenant),
        tenant_transaction(app_engine) as conn,
    ):
        conn.execute(text(statement), {"t": tenant.uuid})
    assert "permission denied" in str(caught.value.orig)


def test_roles_come_from_the_session_groups_on_every_request(
    app_engine: Engine, owner: Engine
) -> None:
    env = Env(app_engine)
    bootstrap(owner, CLOCK, env.tenant, [ADMINS, ("ocr-operators", Role.OPERATOR)])
    browser = env.browser()
    env.sign_in(browser)  # the test IdP puts the user in "ocr-operators"
    info = browser.get("/api/v1/auth/session").json()
    assert info["roles"] == ["operator"]
    assert info["permissions"] == ["batch.upload", "task.work"]
    with tenant_scope(env.tenant), tenant_transaction(owner) as conn:
        conn.execute(
            admin_role_mappings.delete().where(admin_role_mappings.c.idp_group == "ocr-operators")
        )
    info = browser.get("/api/v1/auth/session").json()
    assert (info["roles"], info["permissions"]) == ([], [])  # at once, not at the next sign-in


def test_the_cli_bootstraps_and_lists(
    migrated: PgDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tenant = TenantId.new()
    settings = Settings(environment=Environment.TEST, database=migrated.settings)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda **_: None)
    args = ["roles", "bootstrap", "--tenant", str(tenant), "--map", "ocr-admins=system_admin"]
    assert cli.main(args) == 0
    assert cli.main(args) == 2  # once only
    assert "refused" in capsys.readouterr().err
    assert cli.main(["roles", "list", "--tenant", str(tenant)]) == 0
    assert capsys.readouterr().out == "ocr-admins\tsystem_admin\n"
    with pytest.raises(SystemExit):
        cli.main(["roles", "bootstrap", "--tenant", str(tenant), "--map", "g=superuser"])
