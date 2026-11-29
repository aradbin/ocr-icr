"""Tenants created by the installation's operator (``ocricr-admin tenants``, step 18c)."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text

from ocricr.admin.tenants import TenantRefusedError, create_tenant, list_tenants
from ocricr.core.clock import SystemClock
from ocricr.core.ids import TenantId
from ocricr.core.tables import core_tenants

from ..conftest import PgDatabase


def test_a_tenant_is_created_with_the_first_event_of_its_chain(
    owner_engine: Engine, migrated: PgDatabase
) -> None:
    tenant = create_tenant(owner_engine, SystemClock(), "motijheel-test", " Motijheel Test Bank ")
    (view,) = [v for v in list_tenants(owner_engine) if v.tenant_id == tenant]
    assert (view.code, view.display_name, view.status) == (
        "motijheel-test",
        "Motijheel Test Bank",
        "active",
    )
    with migrated.admin.begin() as conn:
        events = conn.execute(
            text("SELECT seq, event_type FROM core_audit_events WHERE tenant_id = :t"),
            {"t": tenant.uuid},
        ).all()
    assert [(e.seq, e.event_type) for e in events] == [(1, "admin.tenant_created")]


@pytest.mark.parametrize(
    ("code", "name"),
    [("x", "Too short"), ("Upper-Case", "Upper"), ("-dash", "Dash"), ("ok-code", "  "),
     ("ok-code2", "a" * 201), ("ok-code3", "line\nbreak")],
)  # fmt: skip
def test_invalid_codes_and_names_are_refused(owner_engine: Engine, code: str, name: str) -> None:
    with pytest.raises(TenantRefusedError):
        create_tenant(owner_engine, SystemClock(), code, name)


def test_codes_are_unique(owner_engine: Engine) -> None:
    create_tenant(owner_engine, SystemClock(), "unique-code", "First")
    with pytest.raises(TenantRefusedError, match="exists"):
        create_tenant(owner_engine, SystemClock(), "unique-code", "Second")


def test_the_application_role_cannot_create_tenants(app_engine: Engine) -> None:
    with pytest.raises(Exception, match="permission denied"), app_engine.begin() as conn:
        conn.execute(
            core_tenants.insert().values(id=TenantId.new(), code="sneaky", display_name="No")
        )
