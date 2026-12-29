"""Receiving files and turning them into pages (Phase 1 plan §4.3, §5.4; ADRs 0022, 0034).

``Intake.receive`` stores the original, encrypted and write-once, and records the upload. It then
enqueues the two intake stages:

1. ``intake.safety``: type by content, size limit. Unsupported files are rejected with a reason.
2. ``intake.decode``: the sandboxed decoder turns the file into pages. Each page is stored
   encrypted, registered with ``pipeline``, and gets a ``pipeline.qa`` job. Rejections (bombs,
   encrypted PDFs, broken files) are recorded on the upload with their reason.

Every upload ends ``decoded``, ``rejected`` (a property of the file, with a reason) or ``failed``
(the system gave up, with the job's reason): never silently.

Original file names are personal data on scanned forms (people name files after customers). They
are sealed with ``ValueCipher`` and never logged (threat T06).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from prometheus_client import CollectorRegistry, Gauge
from sqlalchemy import Connection, Engine, Select, func, insert, select, update

from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import keyset_after, tenant_transaction
from ocricr.core.ids import BatchId, EntityId, PageId, SourceId, TenantId, UploadId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import get_logger
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.core.tenancy import require_tenant, tenant_scope
from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.limits import DEFAULT_LIMITS, IntakeLimits
from ocricr.ingestion.malware import MalwareScanner, ScannerUnavailable, ScanOutcome
from ocricr.ingestion.sandbox import Decoder
from ocricr.ingestion.sniff import SNIFF_BYTES, FileKind, detect_kind
from ocricr.ingestion.tables import ingestion_batches, ingestion_uploads
from ocricr.pipeline.api import PageRecord, PageRegistry, TransactionalQueue

log = get_logger(__name__)

SAFETY_JOB: Final = "intake.safety"
DECODE_JOB: Final = "intake.decode"
QA_JOB: Final = "pipeline.qa"
ORIGINAL_CONTENT_TYPE: Final = "application/octet-stream"
"""The original is stored as opaque bytes: its declared type is never trusted."""


class Channel(StrEnum):
    UPLOAD = "upload"
    API = "api"
    WATCHED_FOLDER = "watched_folder"


class UploadStatus(StrEnum):
    RECEIVED = "received"
    ACCEPTED = "accepted"
    DECODED = "decoded"
    REJECTED = "rejected"
    FAILED = "failed"


class UploadNotFoundError(LookupError):
    pass


class BatchNotFoundError(LookupError):
    pass


class BatchClosedError(RuntimeError):
    """The batch was submitted: no more files."""


class BatchStatus(StrEnum):
    OPEN = "open"
    SUBMITTED = "submitted"


def _owned(owner: EntityId | None) -> tuple[Any, ...]:
    """The extra condition that limits a batch to its creator (people and API clients see only
    their own batches; the system channels pass no owner)."""
    return () if owner is None else (ingestion_batches.c.created_by == str(owner),)


@dataclass(frozen=True, slots=True)
class BatchView:
    batch_id: BatchId
    channel: Channel
    status: BatchStatus
    form_hint: str | None
    created_at: datetime
    submitted_at: datetime | None


@dataclass(frozen=True, slots=True)
class RefusedUpload:
    upload_id: UploadId
    batch_id: BatchId
    status: UploadStatus
    reason: SafeStr
    since: datetime


@dataclass(frozen=True, slots=True)
class UploadView:
    upload_id: UploadId
    batch_id: BatchId
    status: UploadStatus
    reason: SafeStr | None
    kind: FileKind | None
    size: int
    sha256: str | None
    object_key: ObjectKey | None
    page_count: int | None


class _TooLarge(Exception):  # noqa: N818 - internal signal
    pass


def batch_provenance(conn: Connection, batch_id: BatchId) -> tuple[Channel, SourceId | None] | None:
    """(channel, watched-folder source) of a batch, for results (ADR 0006 1.0)."""
    row = conn.execute(
        select(ingestion_batches.c.channel, ingestion_batches.c.source_id).where(
            ingestion_batches.c.id == batch_id
        )
    ).one_or_none()
    return None if row is None else (Channel(row.channel), row.source_id)


def _name_context(upload_id: UploadId) -> str:
    return f"ingestion_uploads:{upload_id}:original_name"


def original_key(upload_id: UploadId) -> ObjectKey:
    return ObjectKey.of("uploads", upload_id, "original")


def page_key(upload_id: UploadId, index: int) -> ObjectKey:
    return ObjectKey.of("uploads", upload_id, "pages", f"{index:04d}.png")


def _upload_view(row: Any) -> UploadView:
    return UploadView(
        row.id,
        row.batch_id,
        UploadStatus(row.status),
        None if row.reason is None else SafeStr(row.reason),
        None if row.kind is None else FileKind(row.kind),
        row.size,
        row.sha256,
        None if row.object_key is None else ObjectKey(row.object_key),
        row.page_count,
    )


def _batch_view(row: Any) -> BatchView:
    return BatchView(
        row.id,
        Channel(row.channel),
        BatchStatus(row.status),
        row.form_hint,
        row.created_at,
        row.submitted_at,
    )


class Intake:
    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        queue: TransactionalQueue,
        names: ValueCipher,
        clock: Clock,
        limits: IntakeLimits = DEFAULT_LIMITS,
    ) -> None:
        self.engine = engine
        self.store = store
        self.queue = queue
        self._names = names
        self.clock = clock
        self.limits = limits

    # ---------------------------------------------------------------- receiving

    def create_batch(
        self,
        tenant: TenantId,
        channel: Channel,
        *,
        actor: EntityId | SafeStr,
        form_hint: str | None = None,
        source_id: SourceId | None = None,
    ) -> BatchId:
        """``actor`` is the user or API client, or a constant name for system channels."""
        batch_id = BatchId.new(self.clock)
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            conn.execute(
                insert(ingestion_batches).values(
                    id=batch_id,
                    tenant_id=tenant,
                    channel=channel.value,
                    created_by=str(actor),
                    created_at=self.clock.now(),
                    status=BatchStatus.OPEN.value,
                    form_hint=form_hint,
                    source_id=source_id,
                )
            )
        return batch_id

    def submit_batch(
        self,
        tenant: TenantId,
        batch_id: BatchId,
        on_submitted: Callable[[Connection], None] | None = None,
        *,
        owner: EntityId | None = None,
    ) -> BatchView:
        """Close the batch: every file of it has been sent. ``on_submitted`` runs in the same
        transaction (for the audit event). With ``owner``, only that creator's batch is found."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                update(ingestion_batches)
                .where(
                    ingestion_batches.c.id == batch_id,
                    ingestion_batches.c.status == BatchStatus.OPEN.value,
                    *_owned(owner),
                )
                .values(status=BatchStatus.SUBMITTED.value, submitted_at=self.clock.now())
                .returning(ingestion_batches)
            ).one_or_none()
            if row is None:
                self._batch_row(conn, batch_id, owner)  # not found, or:
                raise BatchClosedError("batch already submitted")
            if on_submitted is not None:
                on_submitted(conn)
        return _batch_view(row)

    @staticmethod
    def _batch_row(conn: Connection, batch_id: BatchId, owner: EntityId | None = None) -> Any:
        row = conn.execute(
            select(ingestion_batches).where(ingestion_batches.c.id == batch_id, *_owned(owner))
        ).one_or_none()
        if row is None:
            raise BatchNotFoundError("batch not found")
        return row

    def batch(
        self, tenant: TenantId, batch_id: BatchId, *, owner: EntityId | None = None
    ) -> tuple[BatchView, list[UploadView]]:
        """With ``owner``, another creator's batch is not found (ASVS V8.2.2)."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._batch_row(conn, batch_id, owner)
            uploads = conn.execute(
                select(ingestion_uploads)
                .where(ingestion_uploads.c.batch_id == batch_id)
                .order_by(ingestion_uploads.c.created_at, ingestion_uploads.c.id)
            ).all()
        return _batch_view(row), [_upload_view(u) for u in uploads]

    def recent_batches(
        self,
        tenant: TenantId,
        owner: EntityId,
        after: tuple[datetime, BatchId] | None,
        limit: int,
    ) -> list[tuple[BatchView, list[UploadView]]]:
        """``owner``'s own batches with their uploads, newest first."""
        b, u = ingestion_batches, ingestion_uploads
        query = select(b).where(*_owned(owner))
        if after is not None:
            query = query.where(keyset_after(b.c.created_at, b.c.id, after, descending=True))
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            batches = [
                _batch_view(row)
                for row in conn.execute(
                    query.order_by(b.c.created_at.desc(), b.c.id.desc()).limit(limit)
                )
            ]
            uploads: dict[BatchId, list[UploadView]] = {view.batch_id: [] for view in batches}
            for row in conn.execute(
                select(u).where(u.c.batch_id.in_(list(uploads))).order_by(u.c.created_at, u.c.id)
            ):
                uploads[row.batch_id].append(_upload_view(row))
        return [(view, uploads[view.batch_id]) for view in batches]

    def pending_uploads(self, conn: Connection) -> int:
        """Uploads received but not decoded yet (their pages are not counted anywhere else)."""
        count: int = conn.execute(
            select(func.count())
            .select_from(ingestion_uploads)
            .where(
                ingestion_uploads.c.status.in_(
                    [UploadStatus.RECEIVED.value, UploadStatus.ACCEPTED.value]
                )
            )
        ).scalar_one()
        return count

    def receive(
        self,
        tenant: TenantId,
        batch_id: BatchId,
        chunks: Iterable[bytes],
        *,
        original_name: str | None = None,
        on_received: Callable[[Connection, UploadId], None] | None = None,
        source_ref: str | None = None,
        owner: EntityId | None = None,
    ) -> UploadId:
        """Store one file and queue its intake. Too-large files are rejected while streaming.
        Raises ``BatchNotFoundError`` (also for another creator's batch, with ``owner``) or
        ``BatchClosedError`` before reading anything. ``on_received`` runs in the transaction
        that records the upload (for the audit event)."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            if self._batch_row(conn, batch_id, owner).status != BatchStatus.OPEN.value:
                raise BatchClosedError("batch already submitted")
        upload_id = UploadId.new(self.clock)
        key = original_key(upload_id)
        received = 0

        def guarded() -> Iterator[bytes]:
            nonlocal received
            for chunk in chunks:
                received += len(chunk)
                if received > self.limits.max_file_bytes:
                    raise _TooLarge
                yield chunk

        stored: tuple[ObjectKey, str] | None = None
        try:
            info = self.store.put_stream(tenant, key, guarded(), content_type=ORIGINAL_CONTENT_TYPE)
            stored = (key, info.sha256)
            received = info.size
        except _TooLarge:
            pass
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            conn.execute(
                insert(ingestion_uploads).values(
                    id=upload_id,
                    tenant_id=tenant,
                    batch_id=batch_id,
                    object_key=None if stored is None else stored[0].value,
                    size=received,
                    sha256=None if stored is None else stored[1],
                    status=(UploadStatus.RECEIVED if stored else UploadStatus.REJECTED).value,
                    reason=None if stored else "file_too_large",
                    original_name=(
                        None
                        if original_name is None
                        else self._names.seal(
                            tenant, _name_context(upload_id), original_name.encode()
                        )
                    ),
                    source_ref=source_ref,
                    created_at=now,
                    updated_at=now,
                )
            )
            if stored is not None:
                self.queue.enqueue(_job(SAFETY_JOB, tenant, upload_id), conn=conn)
            if on_received is not None:
                on_received(conn, upload_id)
        log.info(
            "intake.received",
            upload_id=upload_id,
            batch_id=batch_id,
            size_mb=round(received / 1_048_576, 2),
            accepted_for_checks=stored is not None,
        )
        return upload_id

    # ---------------------------------------------------------------- reading

    def get(self, upload_id: UploadId) -> UploadView:
        """Inside ``tenant_scope``."""
        with tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(ingestion_uploads).where(ingestion_uploads.c.id == upload_id)
            ).one_or_none()
        if row is None:
            raise UploadNotFoundError("upload not found")
        return _upload_view(row)

    @staticmethod
    def refused(
        conn: Connection, since: datetime, after: tuple[datetime, UploadId] | None, limit: int
    ) -> list[RefusedUpload]:
        """Uploads refused (or failed) since ``since``, newest first, for supervisors. In a tenant
        transaction."""
        u = ingestion_uploads
        query = select(u.c.id, u.c.batch_id, u.c.status, u.c.reason, u.c.updated_at).where(
            u.c.status.in_([UploadStatus.REJECTED.value, UploadStatus.FAILED.value]),
            u.c.updated_at >= since,
        )
        if after is not None:
            query = query.where(keyset_after(u.c.updated_at, u.c.id, after, descending=True))
        rows = conn.execute(query.order_by(u.c.updated_at.desc(), u.c.id.desc()).limit(limit))
        return [
            RefusedUpload(r.id, r.batch_id, UploadStatus(r.status), SafeStr(r.reason), r.updated_at)
            for r in rows
        ]

    @staticmethod
    def refused_count(conn: Connection, since: datetime) -> int:
        u = ingestion_uploads
        count: int = conn.execute(
            select(func.count())
            .select_from(u)
            .where(
                u.c.status.in_([UploadStatus.REJECTED.value, UploadStatus.FAILED.value]),
                u.c.updated_at >= since,
            )
        ).scalar_one()
        return count

    @staticmethod
    def owned_uploads(owner: EntityId) -> Select[tuple[UploadId]]:
        """Selects the uploads of one person's (or API client's) own batches, to limit another
        list to them. Run it in a tenant transaction."""
        u, b = ingestion_uploads, ingestion_batches
        return select(u.c.id).join(b, b.c.id == u.c.batch_id).where(*_owned(owner))

    def by_source_ref(self, tenant: TenantId, source_ref: str) -> UploadView | None:
        """The upload a watched-folder file became, if it was received (ADR 0039)."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = conn.execute(
                select(ingestion_uploads).where(ingestion_uploads.c.source_ref == source_ref)
            ).one_or_none()
        return None if row is None else _upload_view(row)

    def original_name(self, upload_id: UploadId) -> str | None:
        """For supervisors matching an exception to a paper batch. Inside ``tenant_scope``."""
        with tenant_transaction(self.engine) as conn:
            sealed = conn.execute(
                select(ingestion_uploads.c.original_name).where(ingestion_uploads.c.id == upload_id)
            ).scalar_one_or_none()
        if sealed is None:
            return None
        return self._names.open(require_tenant(), _name_context(upload_id), sealed).decode()

    def finish(
        self,
        upload_id: UploadId,
        status: UploadStatus,
        *,
        reason: str | None = None,
        expected: UploadStatus | None = None,
    ) -> bool:
        """Set a final status. With ``expected``, only from that status (idempotent retries)."""
        with tenant_transaction(self.engine) as conn:
            statement = update(ingestion_uploads).where(ingestion_uploads.c.id == upload_id)
            if expected is not None:
                statement = statement.where(ingestion_uploads.c.status == expected.value)
            result = conn.execute(
                statement.values(status=status.value, reason=reason, updated_at=self.clock.now())
            )
        return bool(result.rowcount)


def _job(kind: str, tenant: TenantId, upload_id: UploadId) -> JobSpec:
    return JobSpec(kind, tenant, f"{kind}:{upload_id}", {"upload_id": upload_id})


def _upload_id(ctx: JobContext) -> UploadId:
    value = ctx.payload.get("upload_id")
    if not isinstance(value, UploadId):
        raise PermanentJobError(SafeStr("bad_payload"))
    return value


class _UploadFailureRouting:
    intake: Intake

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        upload_id = _upload_id(ctx)
        upload = self.intake.get(upload_id)
        if upload.status in (UploadStatus.RECEIVED, UploadStatus.ACCEPTED):
            self.intake.finish(upload_id, UploadStatus.FAILED, reason=reason)
            log.info("intake.failed", upload_id=upload_id, reason=reason)


class SafetyCheckHandler(_UploadFailureRouting):
    """``intake.safety``: decide the type from content, enforce the size limit, and scan for
    malware before anything decodes the file (ADR 0041). Never accepts a file unscanned."""

    kind = SAFETY_JOB

    def __init__(
        self,
        intake: Intake,
        scanner: MalwareScanner,
        registry: CollectorRegistry | None = None,
    ) -> None:
        self.intake = intake
        self._scanner = scanner
        self._age = Gauge(
            "ocricr_malware_signatures_age_seconds",
            "Age of the malware signatures the scanner has loaded (ADR 0041)",
            registry=registry or CollectorRegistry(),
        )

    def run(self, ctx: JobContext) -> None:
        upload_id = _upload_id(ctx)
        upload = self.intake.get(upload_id)
        if upload.status is not UploadStatus.RECEIVED or upload.object_key is None:
            return  # already checked by an earlier attempt
        head = b""
        for chunk in self.intake.store.get_stream(ctx.tenant, upload.object_key):
            head += chunk
            if len(head) >= SNIFF_BYTES:
                break
        kind = detect_kind(head[:SNIFF_BYTES])
        reason: str | None
        if kind is None:
            reason = "file_type_unsupported"
        elif upload.size > self.intake.limits.max_file_bytes:
            reason = "file_too_large"
        else:
            reason = self._scan(ctx.tenant, upload_id, upload.object_key)
        with tenant_transaction(self.intake.engine) as conn:
            changed = conn.execute(
                update(ingestion_uploads)
                .where(
                    ingestion_uploads.c.id == upload_id,
                    ingestion_uploads.c.status == UploadStatus.RECEIVED.value,
                )
                .values(
                    status=(UploadStatus.REJECTED if reason else UploadStatus.ACCEPTED).value,
                    reason=reason,
                    kind=None if kind is None else kind.value,
                    updated_at=self.intake.clock.now(),
                )
            ).rowcount
            if changed and reason is None:
                self.intake.queue.enqueue(_job(DECODE_JOB, ctx.tenant, upload_id), conn=conn)
        log.info(
            "intake.checked",
            upload_id=upload_id,
            kind=kind,
            reason=None if reason is None else SafeStr(reason),
        )

    def _scan(self, tenant: TenantId, upload_id: UploadId, key: ObjectKey) -> str | None:
        try:
            result = self._scanner.scan(self.intake.store.get_stream(tenant, key))
            published = self._scanner.signatures_published()
        except ScannerUnavailable:
            raise RetryableJobError(SafeStr("malware_scanner_unavailable")) from None
        # No official signatures (only the test pattern, or no scanner): infinitely stale, so the
        # installation's alert on this gauge fires.
        age = math.inf if published is None else (self.intake.clock.now() - published)
        self._age.set(age if isinstance(age, float) else max(0.0, age.total_seconds()))
        if result.outcome is ScanOutcome.CLEAN:
            return None
        log.warning(
            "intake.malware",
            upload_id=upload_id,
            outcome=result.outcome,
            signature=result.signature,
        )
        return "malware_found" if result.outcome is ScanOutcome.FOUND else "malware_scan_failed"


class DecodeHandler(_UploadFailureRouting):
    """``intake.decode``: pages from the sandboxed decoder, stored, registered and queued."""

    kind = DECODE_JOB

    def __init__(self, intake: Intake, decoder: Decoder, pages: PageRegistry) -> None:
        self.intake = intake
        self._decoder = decoder
        self._pages = pages

    def run(self, ctx: JobContext) -> None:
        upload_id = _upload_id(ctx)
        upload = self.intake.get(upload_id)
        if upload.status is not UploadStatus.ACCEPTED or upload.kind is None:
            return  # decoded or rejected by an earlier attempt
        if upload.object_key is None:
            raise PermanentJobError(SafeStr("original_missing"))
        data = self.intake.store.get(ctx.tenant, upload.object_key)
        records: list[PageRecord] = []
        try:
            for page in self._decoder.decode(data, upload.kind, self.intake.limits):
                records.append(self._store_page(ctx.tenant, upload_id, page))
        except DecodeRejected as rejected:
            if rejected.reason == "decoder_unavailable":
                raise RetryableJobError(SafeStr(rejected.reason)) from None
            self.intake.finish(
                upload_id,
                UploadStatus.REJECTED,
                reason=rejected.reason,
                expected=UploadStatus.ACCEPTED,
            )
            log.info("intake.rejected", upload_id=upload_id, reason=SafeStr(rejected.reason))
            return
        with tenant_transaction(self.intake.engine) as conn:
            page_ids: list[PageId] = [self._pages.register(conn, record) for record in records]
            changed = conn.execute(
                update(ingestion_uploads)
                .where(
                    ingestion_uploads.c.id == upload_id,
                    ingestion_uploads.c.status == UploadStatus.ACCEPTED.value,
                )
                .values(
                    status=UploadStatus.DECODED.value,
                    page_count=len(records),
                    updated_at=self.intake.clock.now(),
                )
            ).rowcount
            if changed:
                for page_id in page_ids:
                    self.intake.queue.enqueue(
                        JobSpec(QA_JOB, ctx.tenant, f"{QA_JOB}:{page_id}", {"page_id": page_id}),
                        conn=conn,
                    )
        log.info("intake.decoded", upload_id=upload_id, pages=len(records))

    def _store_page(self, tenant: TenantId, upload_id: UploadId, page: DecodedPage) -> PageRecord:
        key = page_key(upload_id, page.source_index)
        try:
            info = self.intake.store.put(tenant, key, page.png, content_type="image/png")
            sha256 = info.sha256
        except ObjectExistsError:
            existing = self.intake.store.head(tenant, key)
            if existing is None:  # deleted between the two calls
                raise RetryableJobError(SafeStr("page_store_conflict")) from None
            sha256 = existing.sha256  # stored by an earlier attempt of this job
        return PageRecord(
            upload_id,
            page.source_index,
            key,
            sha256,
            page.width,
            page.height,
            page.mode,
            page.source_bits,
            page.dpi_x,
            page.dpi_y,
        )
