"""Page stages end to end: decoded pages → QA → preprocessing → identify jobs (ADR 0035)."""

from __future__ import annotations

import io
import os
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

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
from ocricr.pipeline import registration
from ocricr.pipeline.api import (
    AssembleHandler,
    DirectoryFormCatalog,
    DocumentLifecycle,
    IdentifyHandler,
    PageRegistry,
    PageStatus,
    PageView,
    PreprocessHandler,
    QaHandler,
    RegisterHandler,
)
from ocricr.pipeline.registration import Registration
from ocricr.worker.runner import Worker, WorkerMetrics
from synthgen.pages import attachment
from synthgen.scan import PROFILES, scan

from ..conftest import PgDatabase
from ..ingestion import samples

ACTOR = SafeStr("system:test")
FORMS = Path(__file__).resolve().parents[3] / "forms"
CATALOG = DirectoryFormCatalog(FORMS)


class Env:
    def __init__(self, db: PgDatabase, engine: Engine, clock: FakeClock, root: Path) -> None:
        with db.admin.begin() as conn:
            conn.execute(text("TRUNCATE core_jobs"))
        keys = DataKeyRing(engine, KekRing(AesKek(os.urandom(32))))
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        self.queue = PostgresJobQueue(engine, clock)
        self.intake = Intake(engine, self.store, self.queue, ValueCipher(keys), clock)
        self.engine, self.clock = engine, clock
        self.page_stages: list[JobHandler] = [
            QaHandler(engine, self.store, self.queue, clock),
            PreprocessHandler(engine, self.store, self.queue, clock),
            IdentifyHandler(engine, self.store, self.queue, clock, CATALOG),
        ]
        self.assemble = AssembleHandler(engine, self.queue, clock, CATALOG)
        self.register = RegisterHandler(engine, self.store, self.queue, clock, CATALOG)
        self.handlers: list[JobHandler] = [
            SafetyCheckHandler(self.intake),
            DecodeHandler(self.intake, SandboxDecoder(), PageRegistry(clock)),
            *self.page_stages,
            self.assemble,
            self.register,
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


def test_pages_are_checked_and_preprocessed(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, duplex_tiff())
    env.run_all()
    front, back = env.pages(tenant, upload_id)
    assert front.status is PageStatus.UNIDENTIFIED  # the sample is not one of our forms
    assert back.status is PageStatus.BLANK  # kept, not processed further
    assert front.skew_degrees == pytest.approx(0.0, abs=0.2)
    assert front.normalized_key is not None
    normalized = Image.open(io.BytesIO(env.store.get(tenant, front.normalized_key)))
    assert normalized.mode == "L"
    assert normalized.size == (front.record.width, front.record.height)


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
    assert page.status is PageStatus.UNIDENTIFIED  # went on to identification
    assert page.qa_warnings == ("resolution_low",)


def test_stages_are_idempotent(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, samples.png())
    env.run_all()
    (page,) = env.pages(tenant, upload_id)
    ctx = JobContext(
        JobId.new(), "pipeline.qa", tenant, {"page_id": page.page_id}, 2, env.clock.now()
    )
    with tenant_scope(tenant):
        for handler in env.page_stages:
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
    qa = env.page_stages[0]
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


# ---------------------------------------------------------------- identification and assembly


def scanned_page(image: Image.Image, seed: int) -> Image.Image:
    result = scan(image, 300, PROFILES["typical"], np.random.default_rng(seed), dpi=300)
    return result.image.convert("L")


def batch_file(kinds: list[str], seed: int = 1) -> bytes:
    """A multi-page TIFF of demo-form pages ("p1", "p2"), blank backs and attachments."""
    rng = np.random.default_rng(seed)
    templates = {}
    for n in (1, 2):
        with Image.open(FORMS / "demo-aof" / "template" / f"page-{n}.png") as image:
            templates[n] = image.convert("L")
    size = templates[1].size
    frames = []
    for i, kind in enumerate(kinds):
        if kind in ("p1", "p2"):
            frames.append(scanned_page(templates[int(kind[1])], seed + i))
        elif kind == "blank":
            frames.append(scanned_page(Image.new("L", size, 255), seed + i))
        else:
            frames.append(scanned_page(attachment(size, 300, rng), seed + i))
    return samples.encode(
        frames[0],
        "TIFF",
        save_all=True,
        append_images=frames[1:],
        compression="tiff_lzw",
        dpi=(300, 300),
    )


def documents_of(env: Env, tenant: TenantId, upload_id: UploadId) -> dict[object, list[PageView]]:
    grouped: dict[object, list[PageView]] = {}
    for page in env.pages(tenant, upload_id):
        grouped.setdefault(page.document_id, []).append(page)
    return grouped


def test_a_complete_form_with_attachment_becomes_one_registered_document(
    env: Env, tenant: TenantId
) -> None:
    upload_id = env.upload(tenant, batch_file(["p1", "blank", "p2", "attachment"]))
    env.run_all()
    grouped = documents_of(env, tenant, upload_id)
    blank = grouped.pop(None)
    assert [p.status for p in blank] == [PageStatus.BLANK]
    ((document_id, pages),) = grouped.items()
    assert [(p.form_page, p.role) for p in pages] == [
        (1, "form_page"),
        (2, "form_page"),
        (None, "attachment"),
    ]
    assert pages[0].identify_method == "qr_code"
    with tenant_scope(tenant), tenant_transaction(env.engine) as conn:
        view = DocumentLifecycle(env.queue, env.clock).get(conn, document_id)  # type: ignore[arg-type]
    assert (view.state.value, view.form_id, view.form_version) == (
        "classified",
        "demo_bank.aof_individual",
        "1.0.0",
    )
    for page in pages[:2]:
        assert page.status is PageStatus.REGISTERED
        assert page.alignment_method == "corner_marks"
        assert page.alignment_agreement is not None
        assert page.alignment_agreement >= 0.85
        assert page.homography is not None
        assert len(page.homography) == 9
    assert pages[2].status is PageStatus.UNIDENTIFIED  # attachments are not registered
    crop = env.queue.claim(["pipeline.crop"], lease=timedelta(seconds=30))
    assert crop is not None
    assert crop.spec.payload == {"document_id": document_id}
    assert env.queue.claim(["pipeline.crop"], lease=timedelta(seconds=30)) is None


@pytest.mark.parametrize(
    ("kinds", "problem"),
    [(["p1"], "page_missing"), (["attachment"], "form_unknown"), (["p1", "p1", "p2"], None)],
)
def test_problem_documents_go_to_review_with_a_reason(
    env: Env, tenant: TenantId, kinds: list[str], problem: str | None
) -> None:
    upload_id = env.upload(tenant, batch_file(kinds))
    env.run_all()
    grouped = documents_of(env, tenant, upload_id)
    with tenant_scope(tenant), tenant_transaction(env.engine) as conn:
        views = [DocumentLifecycle(env.queue, env.clock).get(conn, d) for d in grouped]  # type: ignore[arg-type]
    if problem is None:  # p1, p1, p2: the second page 1 starts a document lacking page 2
        assert sorted((v.state.value, v.reason) for v in views) == [
            ("classified", None),
            ("in_review", "page_missing"),
        ]
    else:
        assert [(v.state.value, v.reason) for v in views] == [("in_review", problem)]


def test_assembly_happens_once(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, batch_file(["p1", "p2"]))
    env.run_all()
    before = documents_of(env, tenant, upload_id)
    ctx = JobContext(
        JobId.new(), "pipeline.assemble", tenant, {"upload_id": upload_id}, 2, env.clock.now()
    )
    with tenant_scope(tenant):
        env.assemble.run(ctx)
    assert documents_of(env, tenant, upload_id) == before


def test_a_page_that_fails_registration_sends_its_document_to_review(
    env: Env, tenant: TenantId, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = registration.register

    def misaligned(*args: Any) -> Registration:
        result = real(*args)
        if args[-1].number == 2:  # the template page definition
            return replace(result, accepted=False, agreement=0.5)
        return result

    monkeypatch.setattr("ocricr.pipeline.stages.register", misaligned)
    upload_id = env.upload(tenant, batch_file(["p1", "p2"]))
    env.run_all()
    ((document_id, pages),) = documents_of(env, tenant, upload_id).items()
    assert [(p.status, p.reason) for p in pages] == [
        (PageStatus.REGISTERED, None),
        (PageStatus.ALIGNMENT_FAILED, "alignment_failed"),
    ]
    with tenant_scope(tenant), tenant_transaction(env.engine) as conn:
        view = DocumentLifecycle(env.queue, env.clock).get(conn, document_id)  # type: ignore[arg-type]
    assert (view.state.value, view.reason) == ("in_review", "alignment_failed")
    assert env.queue.claim(["pipeline.crop"], lease=timedelta(seconds=30)) is None


def test_registration_is_idempotent(env: Env, tenant: TenantId) -> None:
    upload_id = env.upload(tenant, batch_file(["p1", "p2"]))
    env.run_all()
    before = env.pages(tenant, upload_id)
    ctx = JobContext(
        JobId.new(),
        "pipeline.register",
        tenant,
        {"page_id": before[0].page_id, "document_id": before[0].document_id},
        2,
        env.clock.now(),
    )
    with tenant_scope(tenant):
        env.register.run(ctx)
    assert env.pages(tenant, upload_id) == before
    assert env.queue.claim(["pipeline.crop"], lease=timedelta(seconds=30)) is not None
    assert env.queue.claim(["pipeline.crop"], lease=timedelta(seconds=30)) is None
