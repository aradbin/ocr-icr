"""Maker-checker change requests through the API and PostgreSQL (ADR 0029)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.admin.api import RoleMappings, bootstrap
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.api.security import Principal
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, SessionId, TenantId, UserId
from ocricr.core.permissions import Role, permissions_for
from ocricr.core.tenancy import tenant_scope

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase

ADMINS = ("ocr-admins", Role.SYSTEM_ADMIN)


class People:
    """Signs requests in as a chosen person: (tenant, user, role, minutes since sign-in)."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.who: tuple[TenantId, UserId, Role, int] | None = None

    def authenticate(self, request: Request) -> Principal | None:
        if self.who is None:
            return None
        tenant, user, role, minutes = self.who
        signed_in = self.clock.now() - timedelta(minutes=minutes)
        return Principal(
            user, tenant, permissions_for(frozenset({role})), SessionId.new(), signed_in
        )


class Env:
    def __init__(self, app_engine: Engine, owner: Engine) -> None:
        self.clock = FakeClock(datetime(2026, 11, 27, 9, 0, tzinfo=UTC))
        self.people = People(self.clock)
        self.tenant = TenantId.new()
        self.engine = app_engine
        bootstrap(owner, self.clock, self.tenant, [ADMINS, ("ocr-operators", Role.OPERATOR)])
        config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=self.people,
            engine=app_engine,
            audit=AuditLog(self.clock),
            clock=self.clock,
        )
        self.client = TestClient(create_app(config, routers()), raise_server_exceptions=False)
        self.alice, self.bob = UserId.new(), UserId.new()

    def as_(self, user: UserId, role: Role = Role.SYSTEM_ADMIN, minutes: int = 1) -> TestClient:
        self.people.who = (self.tenant, user, role, minutes)
        return self.client

    def propose(self, **body: Any) -> dict[str, Any]:
        body.setdefault("reason", "Supervisors of the new branch")
        response = self.as_(self.alice).post("/api/v1/change-requests/role-mappings", json=body)
        assert response.status_code == 201, response.text
        result: dict[str, Any] = response.json()
        return result

    def mappings(self) -> list[tuple[str, Role]]:
        return RoleMappings(self.engine).all(self.tenant)

    def audit(self) -> list[tuple[str, str]]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                text("SELECT event_type, outcome FROM core_audit_events ORDER BY seq")
            ).all()
        return [(r.event_type, r.outcome) for r in rows if r.event_type.startswith("change.")]


@pytest.fixture
def owner(migrated: PgDatabase) -> Iterator[Engine]:
    engine = migrated.engine(migration=True)
    yield engine
    engine.dispose()


@pytest.fixture
def env(app_engine: Engine, owner: Engine) -> Env:
    return Env(app_engine, owner)


ADD_SUPERVISORS = {"add": [{"group": "ocr-supervisors", "role": "supervisor"}]}


def test_a_change_is_proposed_then_approved_by_someone_else(env: Env) -> None:
    proposed = env.propose(**ADD_SUPERVISORS)
    assert proposed["status"] == "pending"
    assert proposed["diff"] == {
        "add": [{"group": "ocr-supervisors", "role": "supervisor"}],
        "remove": [],
    }
    assert ("ocr-supervisors", Role.SUPERVISOR) not in env.mappings()  # nothing happens yet
    path = f"/api/v1/change-requests/role-mappings/{proposed['id']}/approve"
    own = env.as_(env.alice).post(path)
    assert (own.status_code, own.json()["code"]) == (403, "maker_cannot_decide")
    approved = env.as_(env.bob).post(path)
    assert approved.status_code == 200
    assert (approved.json()["status"], approved.json()["decided_by"]) == ("approved", str(env.bob))
    assert ("ocr-supervisors", Role.SUPERVISOR) in env.mappings()
    assert env.audit() == [("change.proposed", "success"), ("change.approved", "success")]
    again = env.as_(env.bob).post(path)
    assert (again.status_code, again.json()["code"]) == (409, "change_request_closed")


def test_approving_needs_a_recent_sign_in(env: Env) -> None:
    proposed = env.propose(**ADD_SUPERVISORS)
    path = f"/api/v1/change-requests/role-mappings/{proposed['id']}/approve"
    stale = env.as_(env.bob, minutes=10).post(path)
    assert (stale.status_code, stale.json()["code"]) == (401, "reauthentication_required")
    assert env.as_(env.bob, minutes=2).post(path).status_code == 200


def test_a_request_based_on_an_old_state_goes_stale(env: Env) -> None:
    first = env.propose(**ADD_SUPERVISORS)
    second = env.propose(add=[{"group": "ocr-auditors", "role": "auditor"}])
    base = "/api/v1/change-requests/role-mappings"
    assert env.as_(env.bob).post(f"{base}/{first['id']}/approve").status_code == 200
    response = env.as_(env.bob).post(f"{base}/{second['id']}/approve")
    assert (response.status_code, response.json()["code"]) == (409, "change_request_stale")
    assert env.as_(env.bob).get(f"/api/v1/change-requests/{second['id']}").json()["status"] == (
        "stale"
    )
    assert ("ocr-auditors", Role.AUDITOR) not in env.mappings()
    assert ("change.stale", "denied") in env.audit()


def test_reject_and_withdraw(env: Env) -> None:
    base = "/api/v1/change-requests/role-mappings"
    rejected = env.propose(**ADD_SUPERVISORS)
    own = env.as_(env.alice).post(f"{base}/{rejected['id']}/reject", json={"note": "no"})
    assert own.json()["code"] == "maker_cannot_decide"
    done = env.as_(env.bob).post(f"{base}/{rejected['id']}/reject", json={"note": "Not this week"})
    assert (done.json()["status"], done.json()["decision_note"]) == ("rejected", "Not this week")
    withdrawn = env.propose(**ADD_SUPERVISORS)
    other = env.as_(env.bob).post(f"{base}/{withdrawn['id']}/withdraw")
    assert other.json()["code"] == "only_maker_can_withdraw"
    assert env.as_(env.alice).post(f"{base}/{withdrawn['id']}/withdraw").json()["status"] == (
        "withdrawn"
    )
    assert ("ocr-supervisors", Role.SUPERVISOR) not in env.mappings()


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({}, "change_empty"),
        ({"add": [{"group": "ocr-admins", "role": "system_admin"}]}, "mapping_exists"),
        ({"remove": [{"group": "ghosts", "role": "auditor"}]}, "mapping_missing"),
        (
            {"remove": [{"group": "ocr-admins", "role": "system_admin"}]},
            "would_remove_last_system_admin",
        ),
        (
            {
                "add": [{"group": "g", "role": "auditor"}],
                "remove": [{"group": "g", "role": "auditor"}],
            },
            "change_contradictory",
        ),
    ],
)
def test_invalid_changes_are_refused_when_proposed(
    env: Env, body: dict[str, Any], code: str
) -> None:
    response = env.as_(env.alice).post(
        "/api/v1/change-requests/role-mappings", json={**body, "reason": "test"}
    )
    assert (response.status_code, response.json()["code"]) == (422, code)


def test_only_system_admins_propose_and_decide_role_changes(env: Env) -> None:
    response = env.as_(env.alice, Role.CONFIG_ADMIN).post(
        "/api/v1/change-requests/role-mappings", json={**ADD_SUPERVISORS, "reason": "x"}
    )
    assert response.status_code == 403
    proposed = env.propose(**ADD_SUPERVISORS)
    auditor = env.as_(env.bob, Role.AUDITOR)
    assert auditor.get(f"/api/v1/change-requests/{proposed['id']}").status_code == 200  # may read
    path = f"/api/v1/change-requests/role-mappings/{proposed['id']}/approve"
    assert auditor.post(path).status_code == 403


def test_another_tenant_sees_and_decides_nothing(env: Env, owner: Engine) -> None:
    proposed = env.propose(**ADD_SUPERVISORS)
    other = TenantId.new()
    bootstrap(owner, env.clock, other, [ADMINS])
    env.people.who = (other, UserId.new(), Role.SYSTEM_ADMIN, 1)
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == "db/test_change_requests.py"}
    called = set()
    for method, path in sorted(covered):
        url = path.replace("{change_id}", proposed["id"])
        body = {"note": "x"} if path.endswith("/reject") else None
        response = env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
        called.add((method, path))
    assert called == covered
    assert env.as_(env.bob).get(f"/api/v1/change-requests/{proposed['id']}").json()["status"] == (
        "pending"
    )


def test_listing_pages_newest_first(env: Env) -> None:
    ids = []
    for _ in range(5):
        env.clock.advance(timedelta(seconds=1))
        ids.append(env.propose(**ADD_SUPERVISORS)["id"])
    client = env.as_(env.bob, Role.AUDITOR)
    seen, cursor = [], None
    while True:
        params: dict[str, Any] = {"limit": 2, "status": "pending"}
        if cursor:
            params["cursor"] = cursor
        page = client.get("/api/v1/change-requests", params=params).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == list(reversed(ids))
    mappings = client.get("/api/v1/role-mappings").json()
    assert {"group": "ocr-admins", "role": "system_admin"} in mappings


def test_the_database_itself_refuses_self_approval(env: Env, migrated: PgDatabase) -> None:
    proposed = env.propose(**ADD_SUPERVISORS)
    with pytest.raises(DBAPIError, match="four_eyes"), migrated.admin.begin() as conn:
        conn.execute(
            text(
                "UPDATE admin_change_requests SET status = 'approved', decided_by = maker, "
                "decided_at = now() WHERE id = :id"
            ),
            {"id": ChangeRequestId.parse(proposed["id"]).uuid},
        )
