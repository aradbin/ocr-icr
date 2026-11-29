"""Intake end to end: receive → safety check → sandboxed decode → pages and QA jobs (step 5b)."""

from __future__ import annotations

import io
import logging
import math
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from PIL import Image
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, select, text

from ocricr.core import log as log_module
from ocricr.core.clock import FakeClock
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import PageId, TenantId, UploadId
from ocricr.core.jobs import JobContext, JobHandler
from ocricr.core.log import configure_logging, is_strict
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import (
    Channel,
    ClamdScanner,
    DecodedPage,
    DecodeHandler,
    Decoder,
    DecodeRejected,
    FileKind,
    Intake,
    IntakeLimits,
    MalwareScanner,
    NoScanner,
    SafetyCheckHandler,
    SandboxDecoder,
    UploadStatus,
)
from ocricr.ingestion.tables import ingestion_uploads
from ocricr.pipeline.api import PageRegistry
from ocricr.worker.runner import Worker, WorkerMetrics

from ..conftest import PgDatabase
from ..ingestion import samples
from ..ingestion.fake_clamd import MARKER, FakeClamd, fake_clamd

ACTOR = SafeStr("system:test")
CUSTOMER_FILE_NAME = "Md Rahim Uddin NID 1990123456789.pdf"


class Unavailable:
    def decode(self, data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
        raise DecodeRejected("decoder_unavailable")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@dataclass
class Harness:
    intake: Intake
    queue: PostgresJobQueue
    worker: Worker
    raw: FilesystemObjectStore
    keys: DataKeyRing


@pytest.fixture
def setup(migrated: PgDatabase, app_engine: Engine, clock: FakeClock, tmp_path: Path) -> Harness:
    with migrated.admin.begin() as conn:
        conn.execute(text("TRUNCATE core_jobs"))
    keys = DataKeyRing(app_engine, KekRing(AesKek(os.urandom(32))))
    raw = FilesystemObjectStore(tmp_path / "objects")
    queue = PostgresJobQueue(app_engine, clock)
    intake = Intake(app_engine, EncryptedObjectStore(raw, keys), queue, ValueCipher(keys), clock)
    return Harness(intake, queue, make_worker(intake, queue, clock), raw, keys)


def make_worker(
    intake: Intake,
    queue: PostgresJobQueue,
    clock: FakeClock,
    decoder: Decoder | None = None,
    scanner: MalwareScanner | None = None,
    registry: CollectorRegistry | None = None,
) -> Worker:
    handlers: list[JobHandler] = [
        SafetyCheckHandler(intake, scanner or NoScanner(), registry),
        DecodeHandler(intake, decoder or SandboxDecoder(), PageRegistry(clock)),
    ]
    return Worker(queue, handlers, clock, WorkerMetrics(CollectorRegistry()))


def drain(worker: Worker) -> int:
    count = 0
    while worker.run_once():
        count += 1
    return count


@pytest.fixture
def tenant() -> TenantId:
    return TenantId.new()


def receive(intake: Intake, tenant: TenantId, data: bytes, name: str | None = None) -> UploadId:
    batch = intake.create_batch(tenant, Channel.UPLOAD, actor=ACTOR)
    chunks = [data[i : i + 70_000] for i in range(0, len(data), 70_000)]
    return intake.receive(tenant, batch, iter(chunks), original_name=name)


def test_a_tiff_becomes_registered_pages_with_qa_jobs(
    setup: Harness, tenant: TenantId, app_engine: Engine, clock: FakeClock
) -> None:
    intake, queue, worker, raw = setup.intake, setup.queue, setup.worker, setup.raw
    upload_id = receive(intake, tenant, samples.tiff(pages=3), CUSTOMER_FILE_NAME)
    assert drain(worker) == 2  # safety, decode
    with tenant_scope(tenant):
        upload = intake.get(upload_id)
        assert (upload.status, upload.kind, upload.page_count) == (
            UploadStatus.DECODED,
            FileKind.TIFF,
            3,
        )
        with tenant_transaction(app_engine) as conn:
            pages = PageRegistry(clock).for_upload(conn, upload_id)
        assert [p.record.source_index for p in pages] == [0, 1, 2]
        image = Image.open(io.BytesIO(intake.store.get(tenant, pages[0].record.image_key)))
        assert image.size == (850, 1100)
        # The original and the pages are encrypted at rest.
        stored = raw.get(tenant, pages[0].record.image_key)
        assert not stored.startswith(b"\x89PNG")
    claimed = [queue.claim(["pipeline.qa"], lease=timedelta(seconds=30)) for _ in range(4)]
    page_ids = {c.spec.payload["page_id"] for c in claimed if c is not None}
    assert page_ids == {p.page_id for p in pages}
    assert all(isinstance(p, PageId) for p in page_ids)


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"GIF89a" + b"\x00" * 100, "file_type_unsupported"),
        (b"<html><body>not a scan</body></html>", "file_type_unsupported"),
    ],
)
def test_unsupported_files_are_rejected_with_a_reason(
    setup: Harness, tenant: TenantId, data: bytes, reason: str
) -> None:
    intake, worker = setup.intake, setup.worker
    upload_id = receive(intake, tenant, data)
    assert drain(worker) == 1  # no decode job is created
    with tenant_scope(tenant):
        upload = intake.get(upload_id)
    assert (upload.status, upload.reason) == (UploadStatus.REJECTED, reason)


def test_decoder_rejections_are_recorded(setup: Harness, tenant: TenantId) -> None:
    intake, worker = setup.intake, setup.worker
    bomb = receive(intake, tenant, samples.png_zlib_bomb())
    locked = receive(intake, tenant, samples.pdf_encrypted("not-a-real-pw"))
    drain(worker)
    with tenant_scope(tenant):
        assert intake.get(bomb).reason == "image_too_large"
        assert intake.get(locked).reason == "pdf_encrypted"
        assert intake.get(locked).status is UploadStatus.REJECTED


def test_too_large_files_are_rejected_while_streaming(
    setup: Harness, tenant: TenantId, app_engine: Engine, clock: FakeClock
) -> None:
    intake, queue, raw = setup.intake, setup.queue, setup.raw
    small = Intake(
        app_engine,
        intake.store,
        queue,
        ValueCipher(setup.keys),
        clock,
        IntakeLimits(max_file_bytes=100_000),
    )
    upload_id = receive(small, tenant, b"\x89PNG\r\n\x1a\n" + os.urandom(300_000))
    with tenant_scope(tenant):
        upload = small.get(upload_id)
    assert (upload.status, upload.reason, upload.object_key) == (
        UploadStatus.REJECTED,
        "file_too_large",
        None,
    )
    assert list(raw.list(tenant)) == []  # nothing stored
    assert queue.claim(["intake.safety"], lease=timedelta(seconds=30)) is None


def test_retried_decode_creates_no_duplicates(
    setup: Harness, tenant: TenantId, app_engine: Engine, clock: FakeClock
) -> None:
    intake, queue, worker = setup.intake, setup.queue, setup.worker
    upload_id = receive(intake, tenant, samples.pdf(pages=2))
    worker.run_once()  # safety
    job = queue.claim(["intake.decode"], lease=timedelta(seconds=30))
    assert job is not None
    handler = DecodeHandler(intake, SandboxDecoder(), PageRegistry(clock))
    ctx = JobContext(job.job_id, job.spec.kind, tenant, job.spec.payload, 1, clock.now())
    with tenant_scope(tenant):
        handler.run(ctx)
        # The same job again, as after a crash before completing it:
        with tenant_transaction(app_engine) as conn:
            conn.execute(
                ingestion_uploads.update()
                .where(ingestion_uploads.c.id == upload_id)
                .values(status="accepted")
            )
        handler.run(ctx)
        with tenant_transaction(app_engine) as conn:
            pages = PageRegistry(clock).for_upload(conn, upload_id)
    assert len(pages) == 2
    claimed = [queue.claim(["pipeline.qa"], lease=timedelta(seconds=30)) for _ in range(4)]
    assert len([c for c in claimed if c is not None]) == 2  # QA jobs are idempotent too


def test_unavailable_decoder_retries_then_marks_the_upload_failed(
    setup: Harness, tenant: TenantId, clock: FakeClock
) -> None:
    intake, queue = setup.intake, setup.queue
    worker = make_worker(intake, queue, clock, decoder=Unavailable())
    upload_id = receive(intake, tenant, samples.png())
    worker.run_once()  # safety
    for _ in range(5):  # default max_attempts
        assert worker.run_once()
        clock.advance(timedelta(minutes=11))
    assert worker.route_dead_letters() == 1
    with tenant_scope(tenant):
        upload = intake.get(upload_id)
    assert (upload.status, upload.reason) == (UploadStatus.FAILED, "decoder_unavailable")


@pytest.fixture
def clamd(tmp_path: Path) -> Iterator[FakeClamd]:
    with fake_clamd(tmp_path) as server:
        yield server


def test_every_upload_is_scanned_before_decoding_and_malware_is_refused(
    setup: Harness, tenant: TenantId, clock: FakeClock, clamd: FakeClamd
) -> None:
    intake, queue = setup.intake, setup.queue
    registry = CollectorRegistry()
    worker = make_worker(intake, queue, clock, scanner=ClamdScanner(clamd.path), registry=registry)
    clean = samples.pdf(pages=1)
    good = receive(intake, tenant, clean)
    bad = receive(intake, tenant, samples.png()[:-12] + MARKER + samples.png()[-12:])
    assert drain(worker) == 3  # two safety checks, one decode
    with tenant_scope(tenant):
        assert intake.get(good).status is UploadStatus.DECODED
        refused = intake.get(bad)
    assert (refused.status, refused.reason) == (UploadStatus.REJECTED, "malware_found")
    assert clean in clamd.scanned  # the whole original, decrypted, before any decode
    age = registry.get_sample_value("ocricr_malware_signatures_age_seconds")
    assert age is not None
    assert age >= 0


def test_without_official_signatures_the_scanner_reads_as_infinitely_stale(
    setup: Harness, tenant: TenantId, clock: FakeClock, clamd: FakeClamd
) -> None:
    clamd.version = "ClamAV 1.5.5"  # only the synthetic test pattern is loaded
    registry = CollectorRegistry()
    scanner = ClamdScanner(clamd.path)
    worker = make_worker(setup.intake, setup.queue, clock, scanner=scanner, registry=registry)
    receive(setup.intake, tenant, samples.png())
    drain(worker)
    age = registry.get_sample_value("ocricr_malware_signatures_age_seconds")
    assert age == math.inf


def test_files_the_scanner_cannot_finish_are_refused(
    setup: Harness, tenant: TenantId, clock: FakeClock, clamd: FakeClamd
) -> None:
    clamd.reply = "stream: Heuristics.Limits.Exceeded.MaxRecursion FOUND"
    worker = make_worker(setup.intake, setup.queue, clock, scanner=ClamdScanner(clamd.path))
    upload_id = receive(setup.intake, tenant, samples.pdf(pages=1))
    assert drain(worker) == 1  # no decode job
    with tenant_scope(tenant):
        upload = setup.intake.get(upload_id)
    assert (upload.status, upload.reason) == (UploadStatus.REJECTED, "malware_scan_failed")


def test_an_unreachable_scanner_never_lets_a_file_through(
    setup: Harness, tenant: TenantId, clock: FakeClock, tmp_path: Path
) -> None:
    intake, queue = setup.intake, setup.queue
    scanner = ClamdScanner(tmp_path / "no-clamd.sock", timeout=1)
    worker = make_worker(intake, queue, clock, scanner=scanner)
    upload_id = receive(intake, tenant, samples.png())
    for _ in range(5):  # default max_attempts
        assert worker.run_once()
        clock.advance(timedelta(minutes=11))
    assert worker.route_dead_letters() == 1
    with tenant_scope(tenant):
        upload = intake.get(upload_id)
    assert (upload.status, upload.reason) == (UploadStatus.FAILED, "malware_scanner_unavailable")
    assert queue.claim(["intake.decode"], lease=timedelta(seconds=30)) is None


def test_original_name_is_sealed_and_never_logged(
    setup: Harness, tenant: TenantId, migrated: PgDatabase
) -> None:
    intake, worker = setup.intake, setup.worker
    root = logging.getLogger()
    saved_handlers, saved_level, saved_strict = list(root.handlers), root.level, is_strict()
    buffer = io.StringIO()
    configure_logging(level="INFO", strict=True, stream=buffer)
    try:
        upload_id = receive(intake, tenant, samples.png(), CUSTOMER_FILE_NAME)
        drain(worker)
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        log_module.set_strict(saved_strict)
    assert "intake.decoded" in buffer.getvalue()
    assert "Rahim" not in buffer.getvalue()
    with migrated.admin.connect() as conn:
        stored = conn.execute(
            select(ingestion_uploads.c.original_name).where(ingestion_uploads.c.id == upload_id)
        ).scalar_one()
    assert b"Rahim" not in bytes(stored)
    with tenant_scope(tenant):
        assert intake.original_name(upload_id) == CUSTOMER_FILE_NAME


def test_uploads_and_pages_are_tenant_isolated(
    setup: Harness, tenant: TenantId, app_engine: Engine, clock: FakeClock
) -> None:
    intake, worker = setup.intake, setup.worker
    upload_id = receive(intake, tenant, samples.png())
    drain(worker)
    with tenant_scope(TenantId.new()), tenant_transaction(app_engine) as conn:
        assert PageRegistry(clock).for_upload(conn, upload_id) == []
        assert conn.execute(select(ingestion_uploads)).all() == []


def test_page_rows_cannot_be_rewritten(
    setup: Harness, tenant: TenantId, app_engine: Engine
) -> None:
    intake, worker = setup.intake, setup.worker
    receive(intake, tenant, samples.png())
    drain(worker)
    with (
        pytest.raises(Exception, match="permission denied"),
        tenant_scope(tenant),
        tenant_transaction(app_engine) as conn,
    ):
        conn.execute(text("UPDATE pipeline_pages SET image_key = 'elsewhere'"))
