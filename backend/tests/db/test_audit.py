"""The audit log in PostgreSQL: chain, tamper detection, permissions, partitions (ADR 0028)."""

from __future__ import annotations

import io
import json
import logging
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, insert, text
from sqlalchemy.exc import DBAPIError

from ocricr.admin import cli
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.auth import CSRF_HEADER
from ocricr.api.ratelimit import Unlimited
from ocricr.core import log as log_module
from ocricr.core import partitions
from ocricr.core.audit import (
    ActorKind,
    AuditEvent,
    AuditLog,
    AuditType,
    Outcome,
    anchor_all,
    chain,
    client_scope,
    verify,
)
from ocricr.core.clock import FakeClock
from ocricr.core.config import Environment, Settings
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import TenantId, UserId
from ocricr.core.log import configure_logging, new_request_id, request_scope
from ocricr.core.permissions import Role
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import tenant_scope

from ..api.test_authorization import RoleAuthenticator
from ..conftest import PgDatabase
from .test_auth_flow import Env

NOW = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
LOGIN = AuditEvent(AuditType.LOGIN, ActorKind.USER, actor=UserId.new())


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def tenant(migrated: PgDatabase) -> TenantId:
    tenant = TenantId.new()
    with migrated.admin.begin() as conn:
        conn.execute(
            insert(core_tenants).values(
                id=tenant, code=f"a-{tenant.uuid.hex[-12:]}", display_name="A"
            )
        )
    return tenant


def write(engine: Engine, clock: FakeClock, tenant: TenantId, count: int) -> None:
    audit = AuditLog(clock)
    for i in range(count):
        clock.advance(timedelta(seconds=1))
        audit.record(
            engine,
            tenant,
            AuditEvent(
                AuditType.LOGIN_FAILED, ActorKind.ANONYMOUS, Outcome.FAILURE, reason=f"r{i}"
            ),
        )


def as_superuser(db: PgDatabase, sql: str, **params: object) -> None:
    """Tampering as someone with full database access, bypassing the app role's limits."""
    with db.admin.begin() as conn:
        conn.execute(text(sql), params)


def rows(db: PgDatabase, tenant: TenantId) -> list[dict[str, object]]:
    with db.admin.begin() as conn:
        result = conn.execute(
            text("SELECT * FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
            {"t": tenant.uuid},
        )
        return [dict(r) for r in result.mappings()]


# ------------------------------------------------------------------ the chain


def test_events_chain_and_verify(app_engine: Engine, clock: FakeClock, tenant: TenantId) -> None:
    write(app_engine, clock, tenant, 5)
    result = verify(app_engine, tenant)
    assert (result.ok, result.events, result.head_seq) == (True, 5, 5)
    other = TenantId.new()
    write(app_engine, clock, other, 2)
    assert verify(app_engine, other).events == 2  # its own chain, from 1
    assert verify(app_engine, tenant).events == 5  # and not visible to the first


def test_events_carry_request_and_client_but_no_values(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    request_id = new_request_id()
    with request_scope(request_id), client_scope("10.1.2.3"):
        AuditLog(clock).record(app_engine, tenant, LOGIN)
    with client_scope("not-an-ip"):
        AuditLog(clock).record(app_engine, tenant, LOGIN)
    first, second = rows(migrated, tenant)
    assert (first["request_id"], first["client_ip"]) == (request_id, "10.1.2.3")
    assert second["client_ip"] is None
    assert first["targets"] == {}
    assert set(first) == {
        "tenant_id", "seq", "at", "event_type", "actor_kind", "actor", "targets", "outcome",
        "reason", "request_id", "client_ip", "hash",
    }  # fmt: skip


def test_concurrent_appends_form_one_chain(
    app_engine: Engine, clock: FakeClock, tenant: TenantId
) -> None:
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(25):
                AuditLog(clock).record(app_engine, tenant, LOGIN)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    result = verify(app_engine, tenant)
    assert (result.ok, result.events) == (True, 200)


# ------------------------------------------------------------------ tampering


def test_an_edited_event_is_detected(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    write(app_engine, clock, tenant, 5)
    as_superuser(
        migrated,
        "UPDATE core_audit_events SET reason = 'nothing' WHERE tenant_id = :t AND seq = 3",
        t=tenant.uuid,
    )
    result = verify(app_engine, tenant)
    assert (result.ok, result.problem, result.at_seq) == (False, "hash_mismatch", 3)


def test_a_deleted_event_is_detected(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    write(app_engine, clock, tenant, 5)
    as_superuser(
        migrated, "DELETE FROM core_audit_events WHERE tenant_id = :t AND seq = 2", t=tenant.uuid
    )
    assert verify(app_engine, tenant).problem == "sequence_gap"


def test_a_truncated_chain_with_a_forged_head_is_caught_by_the_anchors(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    write(app_engine, clock, tenant, 5)
    anchors = {5: verify(app_engine, tenant).head_hash}  # what the SIEM received
    four = rows(migrated, tenant)[3]
    as_superuser(
        migrated, "DELETE FROM core_audit_events WHERE tenant_id = :t AND seq = 5", t=tenant.uuid
    )
    as_superuser(
        migrated,
        "UPDATE core_audit_chain_heads SET seq = 4, hash = :h WHERE tenant_id = :t",
        t=tenant.uuid,
        h=four["hash"],
    )
    assert verify(app_engine, tenant).ok  # internally consistent again...
    result = verify(app_engine, tenant, anchors)
    assert (result.ok, result.problem) == (False, "anchor_mismatch")  # ...but not with the SIEM


def test_a_consistently_rewritten_chain_is_caught_by_the_anchors(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    write(app_engine, clock, tenant, 4)
    anchors = {4: verify(app_engine, tenant).head_hash}
    events = rows(migrated, tenant)
    previous = events[1]["hash"]
    assert isinstance(previous, bytes)
    for event in events[2:]:  # rewrite 3 and 4 and recompute their hashes, like an insider would
        event["reason"] = "rewritten"
        event["tenant_id"] = tenant  # as the application reads it (typed ID)
        new = chain(previous, event)
        as_superuser(
            migrated,
            "UPDATE core_audit_events SET reason = 'rewritten', hash = :h "
            "WHERE tenant_id = :t AND seq = :s",
            h=new,
            t=tenant.uuid,
            s=event["seq"],
        )
        previous = new
    as_superuser(
        migrated, "UPDATE core_audit_chain_heads SET hash = :h WHERE tenant_id = :t",
        h=previous, t=tenant.uuid,
    )  # fmt: skip
    assert verify(app_engine, tenant).ok
    assert verify(app_engine, tenant, anchors).problem == "anchor_mismatch"


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE core_audit_events SET reason = 'x'",
        "DELETE FROM core_audit_events",
        "TRUNCATE core_audit_events",
        "INSERT INTO core_audit_events_y2026m11 SELECT * FROM core_audit_events LIMIT 0",
        "UPDATE core_audit_chain_heads SET tenant_id = tenant_id",
    ],
)
def test_the_application_role_can_only_append_and_read(app_engine: Engine, statement: str) -> None:
    tenant = TenantId.new()
    with (
        pytest.raises(DBAPIError) as caught,
        tenant_scope(tenant),
        tenant_transaction(app_engine) as conn,
    ):
        conn.execute(text(statement))
    assert "permission denied" in str(caught.value.orig)


# ------------------------------------------------------------------ partitions


def test_partitions_fail_closed_and_can_be_extended(
    app_engine: Engine, owner_engine: Engine, migrated: PgDatabase
) -> None:
    horizon = partitions.horizon(app_engine, "core_audit_events")
    assert horizon == datetime(2028, 11, 1, tzinfo=UTC)
    with owner_engine.connect() as conn:
        tables = partitions.partitioned_tables(conn)
    assert tables == [
        "core_audit_events",
        "pipeline_document_events",
        "pipeline_stage_runs",
        "review_actions",
    ]
    assert {partitions.horizon(app_engine, t) for t in tables} == {horizon}
    late = FakeClock(horizon + timedelta(days=40))
    with pytest.raises(DBAPIError):  # no partition: the action fails rather than go unaudited
        AuditLog(late).record(app_engine, TenantId.new(), LOGIN)
    created = partitions.ensure(owner_engine, horizon, 2)
    assert created == [
        f"{t}_y{y}m{m:02d}" for t in tables for y, m in ((2028, 11), (2028, 12), (2029, 1))
    ]
    assert partitions.ensure(owner_engine, horizon, 2) == []  # idempotent
    tenant = TenantId.new()
    AuditLog(late).record(app_engine, tenant, LOGIN)
    assert verify(app_engine, tenant).ok
    with migrated.admin.begin() as conn:
        forced = conn.execute(
            text("SELECT bool_and(relforcerowsecurity) FROM pg_class WHERE relname = ANY(:names)"),
            {"names": created},
        ).scalar_one()
    assert forced
    with owner_engine.begin() as conn:
        for name in created:
            conn.execute(text(f"DROP TABLE {name}"))


def test_the_horizon_check_warns_ahead(app_engine: Engine, logs: io.StringIO) -> None:
    horizon = partitions.horizon(app_engine, "core_audit_events")
    assert horizon is not None
    assert partitions.check_horizons(app_engine, horizon - timedelta(days=200))
    assert "partitions.ending" not in logs.getvalue()
    assert partitions.check_horizons(app_engine, horizon - timedelta(days=30))
    assert logs.getvalue().count("partitions.ending") == 4  # every partitioned table
    assert not partitions.check_horizons(app_engine, horizon + timedelta(days=1))
    assert "partitions.exhausted" in logs.getvalue()


# ------------------------------------------------------------------ anchors and the CLI


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved, level, strict = list(root.handlers), root.level, log_module.is_strict()
    buffer = io.StringIO()
    configure_logging(level="INFO", strict=True, stream=buffer)
    yield buffer
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved:
        root.addHandler(handler)
    root.setLevel(level)
    log_module.set_strict(strict)


def test_anchors_go_to_the_log_and_the_cli_checks_them(
    app_engine: Engine,
    migrated: PgDatabase,
    clock: FakeClock,
    tenant: TenantId,
    logs: io.StringIO,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write(app_engine, clock, tenant, 3)
    assert anchor_all(app_engine) >= 1
    records = [json.loads(line) for line in logs.getvalue().splitlines()]
    (anchor,) = [
        r for r in records if r["event"] == "audit.anchor" and r["fields"]["tenant"] == str(tenant)
    ]
    assert anchor["fields"]["seq"] == 3
    assert anchor["fields"]["hash"] == verify(app_engine, tenant).head_hash
    export = tmp_path / "siem.jsonl"
    export.write_text(logs.getvalue())

    settings = Settings(environment=Environment.TEST, database=migrated.settings)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda **_: None)
    assert cli.main(["audit", "verify", "--tenant", str(tenant), "--anchors", str(export)]) == 0
    assert "1 anchor(s) matched" in capsys.readouterr().out
    as_superuser(
        migrated,
        "UPDATE core_audit_events SET reason = 'x' WHERE tenant_id = :t AND seq = 2",
        t=tenant.uuid,
    )
    assert cli.main(["audit", "verify", "--tenant", str(tenant)]) == 1
    assert "hash_mismatch at sequence 2" in capsys.readouterr().out
    verified = [r for r in rows(migrated, tenant) if r["event_type"] == "audit.verified"]
    assert [r["outcome"] for r in verified] == ["success", "failure"]  # verification is audited


# ------------------------------------------------------------------ what gets audited


def test_sign_in_sign_out_failures_and_expiry_are_audited(
    app_engine: Engine, migrated: PgDatabase
) -> None:
    env = Env(app_engine)
    browser = env.browser()
    with client_scope("192.0.2.7"):
        env.sign_in(browser)
    token = browser.get("/api/v1/auth/session").json()["csrf_token"]
    browser.post("/api/v1/auth/logout", headers={CSRF_HEADER: token})
    env.idp.acr, env.idp.amr = None, ["pwd"]
    env.sign_in(env.browser())  # refused: no MFA
    env.idp.acr = "mfa"
    idle = env.browser()
    env.sign_in(idle)
    env.clock.advance(timedelta(minutes=16))
    idle.get("/api/v1/auth/session")
    events = [(r["event_type"], r["outcome"], r["reason"]) for r in rows(migrated, env.tenant)]
    assert events == [
        ("auth.login", "success", None),
        ("auth.logout", "success", "signed_out"),
        ("auth.login_failed", "failure", "mfa_missing"),
        ("auth.login", "success", None),
        ("auth.session_expired", "success", "idle_timeout"),
    ]
    assert verify(app_engine, env.tenant).ok


def test_the_auditor_route_verifies_and_is_audited(
    app_engine: Engine, migrated: PgDatabase, clock: FakeClock, tenant: TenantId
) -> None:
    write(app_engine, clock, tenant, 2)
    authenticator = RoleAuthenticator()
    authenticator.role = Role.AUDITOR
    config = ApiConfig(
        Unlimited(), CollectorRegistry(), authenticator=authenticator, engine=app_engine,
        audit=AuditLog(clock),
    )  # fmt: skip
    from ..api import test_authorization

    test_authorization_tenant = test_authorization.TENANT
    client = TestClient(create_app(config, routers()))
    write(app_engine, clock, test_authorization_tenant, 1)
    body = client.get("/api/v1/audit/verify").json()
    assert (body["ok"], body["events"]) == (True, 1)
    last = rows(migrated, test_authorization_tenant)[-1]
    assert (last["event_type"], last["actor_kind"]) == ("audit.verified", "user")
    authenticator.role = Role.SYSTEM_ADMIN
    assert client.get("/api/v1/audit/verify").status_code == 403
