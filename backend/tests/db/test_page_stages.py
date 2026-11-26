"""Page stages end to end: decoded pages → QA → preprocessing → identify jobs (ADR 0035)."""

from __future__ import annotations

import io
import os
from datetime import timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text

from ocricr.core.clock import FakeClock
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import JobId, TenantId, UploadId
from ocricr.core.jobs import JobContext, JobHandler, PermanentJobError
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import Channel, DecodeHandler, Intake, SafetyCheckHandler, SandboxDecoder
from ocricr.pipeline.api import (
    PageRegistry,
    PageStatus,
    PageView,
    PreprocessHandler,
    QaHandler,
)
from ocricr.worker.runner import Worker, WorkerMetrics

from ..conftest import PgDatabase
from ..ingestion import samples

ACTOR = SafeStr("system:test")


class Env:
    def __init__(self, db: PgDatabase, engine: Engine, clock: FakeClock, root: Path) -> None:
        with db.admin.begin() as conn:
            conn.execute(text("TRUNCATE core_jobs"))
        keys = DataKeyRing(engine, KekRing(AesKek(os.urandom(32))))
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        self.queue = PostgresJobQueue(engine, clock)
        self.intake = Intake(engine, self.store, self.queue, ValueCipher(keys), clock)
        self.engine, self.clock = engine, clock
        self.handlers: list[JobHandler] = [
            SafetyCheckHandler(self.intake),
            DecodeHandler(self.intake, SandboxDecoder(), PageRegistry(clock)),
            QaHandler(engine, self.store, self.queue, clock),
            PreprocessHandler(engine, self.store, self.queue, clock),
        ]
        self.worker = Worker(self.queue, self.handlers, clock, WorkerMetrics(CollectorRegistry()))

    def upload(self, tenant: TenantId, data: bytes) -> UploadId:
        batch = self.intake.create_batch(tenant, Channel.UPLOAD, actor=ACTOR)
        return self.intake.receive(tenant, batch, [data])

    def run_all(self) -> None:
        while self.worker.run_once():
            pass

    def pages(self, tenant: TenantId, upload_id: UploadId) -> list[PageView]:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            return PageRegistry(self.clock).for_upload(conn, upload_id)


@pytest.fixture
def env(migrated: PgDatabase, app_engine: Engine, tmp_path: Path) -> Env:
    return Env(migrated, app_engine, FakeClock(), tmp_path / "objects")


@pytest.fixture
def tenant() -> TenantId:
    return TenantId.new()


def duplex_tiff() -> bytes:
    """A form page followed by its blank back, as a duplex scanner delivers them."""
    form = samples.form_image("L")
    back = Image.new("L", form.size, 247)
    return samples.encode(form, "TIFF", save_all=True, append_images=[back], dpi=(300, 300))


def test_pages_are_checked_preprocessed_and_queued_for_identification(
    env: Env, tenant: TenantId
) -> None:
    upload_id = env.upload(tenant, duplex_tiff())
    env.run_all()
    front, back = env.pages(tenant, upload_id)
    assert front.status is PageStatus.PREPROCESSED
    assert back.status is PageStatus.BLANK  # kept, not processed further
    assert front.skew_degrees == pytest.approx(0.0, abs=0.2)
    assert front.normalized_key is not None
    normalized = Image.open(io.BytesIO(env.store.get(tenant, front.normalized_key)))
    assert normalized.mode == "L"
    assert normalized.size == (front.record.width, front.record.height)
    identify = env.queue.claim(["pipeline.identify"], lease=timedelta(seconds=30))
    assert identify is not None
    assert identify.spec.payload["page_id"] == front.page_id
    assert env.queue.claim(["pipeline.identify"], lease=timedelta(seconds=30)) is None


def test_capture_standard_violations_are_rejected_with_a_reason(env: Env, tenant: TenantId) -> None:
    bitonal = env.upload(tenant, samples.pdf(pages=1, mode="1"))
    low = env.upload(tenant, samples.png("L", dpi=150))
    env.run_all()
    (bitonal_page,) = env.pages(tenant, bitonal)
    (low_page,) = env.pages(tenant, low)
    assert (bitonal_page.status, bitonal_page.reason) == (PageStatus.REJECTED, "bitonal_scan")
    assert (low_page.status, low_page.reason) == (PageStatus.REJECTED, "resolution_too_low")
    assert env.queue.claim(["pipeline.preprocess"], lease=timedelta(seconds=30)) is None


def test_warnings_do_not_stop_a_page(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, samples.png("L", dpi=250))
    env.run_all()
    (page,) = env.pages(tenant, upload_id)
    assert page.status is PageStatus.PREPROCESSED
    assert page.qa_warnings == ("resolution_low",)


def test_stages_are_idempotent(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, samples.png())
    env.run_all()
    (page,) = env.pages(tenant, upload_id)
    ctx = JobContext(
        JobId.new(), "pipeline.qa", tenant, {"page_id": page.page_id}, 2, env.clock.now()
    )
    with tenant_scope(tenant):
        for handler in env.handlers[2:]:
            handler.run(ctx)  # a repeated delivery changes nothing
    (again,) = env.pages(tenant, upload_id)
    assert again == page


class Broken:
    kind = "pipeline.qa"

    def __init__(self, inner: QaHandler) -> None:
        self.inner = inner

    def run(self, ctx: JobContext) -> None:
        raise PermanentJobError(SafeStr("page_unreadable"))

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        self.inner.on_dead_letter(ctx, reason)


def test_a_dead_lettered_page_is_marked_failed(env: Env, tenant: TenantId) -> None:
    qa = env.handlers[2]
    assert isinstance(qa, QaHandler)
    handlers = [*env.handlers[:2], Broken(qa)]
    worker = Worker(env.queue, handlers, env.clock, WorkerMetrics(CollectorRegistry()))
    upload_id = env.upload(tenant, samples.png())
    while worker.run_once():
        pass
    assert worker.route_dead_letters() == 1
    (page,) = env.pages(tenant, upload_id)
    assert (page.status, page.reason) == (PageStatus.FAILED, "page_unreadable")


def test_normalized_page_is_greyscale_and_brighter_paper(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, samples.jpeg("RGB"))
    env.run_all()
    (page,) = env.pages(tenant, upload_id)
    assert page.normalized_key is not None
    flat = np.asarray(Image.open(io.BytesIO(env.store.get(tenant, page.normalized_key))))
    assert np.percentile(flat, 90) >= 250  # paper pushed to white
