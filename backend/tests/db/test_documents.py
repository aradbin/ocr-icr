"""Document lifecycle on PostgreSQL and the worker end to end (ADR 0034)."""

from __future__ import annotations

import base64
import os
from datetime import timedelta
from pathlib import Path

import pytest
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.core.clock import FakeClock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.jobs import JobContext, PermanentJobError
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState, InvalidTransitionError
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import DocumentFailureRouting, DocumentLifecycle, DocumentNotFoundError
from ocricr.worker.runner import Worker, WorkerMetrics

from ..conftest import PgDatabase

D = DocumentState
SYSTEM = SafeStr("system:intake")
STAGE = "pipeline.test_stage"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def queue(migrated: PgDatabase, app_engine: Engine, clock: FakeClock) -> PostgresJobQueue:
    with migrated.admin.begin() as conn:
        conn.execute(text("TRUNCATE core_jobs"))
    return PostgresJobQueue(app_engine, clock)


@pytest.fixture
def lifecycle(queue: PostgresJobQueue, clock: FakeClock) -> DocumentLifecycle:
    return DocumentLifecycle(queue, clock)


@pytest.fixture
def tenant() -> TenantId:
    return TenantId.new()


def stage_job(tenant: TenantId, doc: DocumentId, max_attempts: int = 3) -> JobSpec:
    return JobSpec(STAGE, tenant, f"stage:{doc}", {"document_id": doc}, max_attempts)


def test_transitions_are_checked_and_logged_in_order(
    app_engine: Engine, lifecycle: DocumentLifecycle, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM)
        assert lifecycle.transition(conn, doc, D.PREPROCESSED, actor=SafeStr("job:pipeline.qa"))
        assert not lifecycle.transition(conn, doc, D.PREPROCESSED, actor=SYSTEM)  # retry: no-op
        assert lifecycle.transition(
            conn,
            doc,
            D.CLASSIFIED,
            actor=SYSTEM,
            form=(SafeStr("demo-aof"), SafeStr("1.0.0")),
        )
        with pytest.raises(InvalidTransitionError):
            lifecycle.transition(conn, doc, D.EXPORTED, actor=SYSTEM)
        view = lifecycle.get(conn, doc)
        history = lifecycle.history(conn, doc)
    assert (view.state, view.form_id, view.form_version) == (D.CLASSIFIED, "demo-aof", "1.0.0")
    assert [(e.from_state, e.to_state) for e in history] == [
        (None, D.RECEIVED),
        (D.RECEIVED, D.PREPROCESSED),
        (D.PREPROCESSED, D.CLASSIFIED),
    ]
    assert history[1].actor == "job:pipeline.qa"


def test_state_change_and_next_job_commit_or_roll_back_together(
    app_engine: Engine, lifecycle: DocumentLifecycle, queue: PostgresJobQueue, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM)
    with tenant_scope(tenant):
        conn = app_engine.connect()
        transaction = conn.begin()
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant.uuid)})
        lifecycle.transition(
            conn, doc, D.PREPROCESSED, actor=SYSTEM, next_jobs=[stage_job(tenant, doc)]
        )
        transaction.rollback()
        conn.close()
        with tenant_transaction(app_engine) as conn2:
            assert lifecycle.get(conn2, doc).state is D.RECEIVED
    assert queue.claim([STAGE], lease=timedelta(seconds=30)) is None


def test_jobs_must_belong_to_the_documents_tenant(
    app_engine: Engine, lifecycle: DocumentLifecycle, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with (
        pytest.raises(ValueError, match="tenant"),
        tenant_scope(tenant),
        tenant_transaction(app_engine) as conn,
    ):
        lifecycle.create(conn, doc, actor=SYSTEM, next_jobs=[stage_job(TenantId.new(), doc)])


def test_documents_are_tenant_isolated(
    app_engine: Engine, lifecycle: DocumentLifecycle, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM)
    with (
        pytest.raises(DocumentNotFoundError),
        tenant_scope(TenantId.new()),
        tenant_transaction(app_engine) as conn,
    ):
        lifecycle.get(conn, doc)


def test_history_and_stage_runs_are_append_only(
    app_engine: Engine, lifecycle: DocumentLifecycle, clock: FakeClock, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM)
        lifecycle.record_stage_run(
            conn,
            doc,
            stage=SafeStr("pipeline.qa"),
            component=SafeStr("qa"),
            component_version=SafeStr("0.1.0"),
            attempt=1,
            outcome=SafeStr("succeeded"),
            started_at=clock.now(),
            finished_at=clock.now() + timedelta(milliseconds=40),
        )
    for table in ("pipeline_document_events", "pipeline_stage_runs"):
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            tenant_scope(tenant),
            tenant_transaction(app_engine) as conn,
        ):
            conn.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed table names


class FailingStage(DocumentFailureRouting):
    kind = STAGE

    def __init__(self, engine: Engine, lifecycle: DocumentLifecycle) -> None:
        self.engine = engine
        self.lifecycle = lifecycle

    def run(self, ctx: JobContext) -> None:
        raise PermanentJobError(SafeStr("decode_failed"))


def test_dead_lettered_job_moves_its_document_to_failed_with_the_reason(
    app_engine: Engine,
    lifecycle: DocumentLifecycle,
    queue: PostgresJobQueue,
    clock: FakeClock,
    tenant: TenantId,
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM, next_jobs=[stage_job(tenant, doc)])
    worker = Worker(
        queue, [FailingStage(app_engine, lifecycle)], clock, WorkerMetrics(CollectorRegistry())
    )
    assert worker.run_once()
    assert worker.route_dead_letters() == 1
    assert worker.route_dead_letters() == 0
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        view = lifecycle.get(conn, doc)
        last = lifecycle.history(conn, doc)[-1]
    assert (view.state, view.reason) == (D.FAILED, "decode_failed")
    assert (last.to_state, last.actor) == (D.FAILED, f"job:{STAGE}")


def test_worker_that_died_on_the_last_attempt_still_gets_its_document_routed(
    app_engine: Engine,
    lifecycle: DocumentLifecycle,
    queue: PostgresJobQueue,
    clock: FakeClock,
    tenant: TenantId,
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM, next_jobs=[stage_job(tenant, doc, 1)])
    assert queue.claim([STAGE], lease=timedelta(seconds=30)) is not None  # then "dies"
    clock.advance(timedelta(seconds=31))
    worker = Worker(
        queue, [FailingStage(app_engine, lifecycle)], clock, WorkerMetrics(CollectorRegistry())
    )
    assert worker.run_once() is False  # the expired last attempt is dead-lettered here
    assert worker.route_dead_letters() == 1
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        assert lifecycle.get(conn, doc).reason == "lease_expired"
    assert queue.unrouted_dead_letters([STAGE]) == []


def test_routing_leaves_ended_documents_alone(
    app_engine: Engine, lifecycle: DocumentLifecycle, tenant: TenantId
) -> None:
    doc = DocumentId.new()
    with tenant_scope(tenant), tenant_transaction(app_engine) as conn:
        lifecycle.create(conn, doc, actor=SYSTEM)
        lifecycle.transition(conn, doc, D.REJECTED, actor=SYSTEM, reason=SafeStr("bitonal_scan"))
        assert not lifecycle.route_failure(conn, doc, reason=SafeStr("decode_failed"), actor=SYSTEM)
        assert lifecycle.get(conn, doc).reason == "bitonal_scan"


def test_worker_startup_checks_and_queue_metrics(
    migrated: PgDatabase,
    queue: PostgresJobQueue,
    clock: FakeClock,
    tenant: TenantId,
    tmp_path: Path,
) -> None:
    from ocricr.core.config import (
        Environment,
        IngestionSettings,
        KeySettings,
        Settings,
        StorageSettings,
    )
    from ocricr.worker.main import build_worker
    from ocricr.worker.wiring import WiringError, build_decoder

    kek = tmp_path / "kek"
    kek.write_text(base64.b64encode(os.urandom(32)).decode(), encoding="utf-8")
    settings = Settings(
        environment=Environment.TEST,
        database=migrated.settings,
        keys=KeySettings(kek_file=kek),
        storage=StorageSettings(filesystem_root=tmp_path / "objects"),
        ingestion=IngestionSettings(decoder="local"),
    )
    registry = CollectorRegistry()
    worker, engine = build_worker(settings, registry)
    try:
        assert list(worker.kinds) == [
            "export.deliver",
            "intake.decode",
            "intake.safety",
            "pipeline.assemble",
            "pipeline.crop",
            "pipeline.identify",
            "pipeline.preprocess",
            "pipeline.qa",
            "pipeline.register",
            "review.route",
        ]
        queue.enqueue(stage_job(tenant, DocumentId.new()))
        assert (
            registry.get_sample_value("ocricr_queue_jobs", {"kind": STAGE, "state": "queued"}) == 1
        )
        assert (
            registry.get_sample_value("ocricr_queue_oldest_queued_seconds", {"kind": STAGE})
            is not None
        )
    finally:
        engine.dispose()
    owner = migrated.settings.model_copy(
        update={
            "user": migrated.settings.migration_user,
            "password_file": migrated.settings.migration_password_file,
        }
    )
    with pytest.raises(Exception, match="must not be a superuser"):
        build_worker(settings.model_copy(update={"database": owner}), CollectorRegistry())
    prod = settings.model_copy(update={"environment": Environment.PROD})
    with pytest.raises(WiringError, match="refused in production"):
        build_decoder(prod)
