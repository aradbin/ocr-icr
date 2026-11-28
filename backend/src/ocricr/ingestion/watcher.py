"""Watched-folder ingestion (Phase 1 plan §5.4; ADR 0039).

Each source is a folder ``<watch_root>/<tenant id>/<folder>``. The watcher polls it, rather than
relying on filesystem events, which network shares don't deliver reliably:

1. A regular file in the folder whose size and modification time were the same in two consecutive
   polls is complete. It is renamed to ``processing/<token>_<name>``, where the token is random.
2. It is streamed into ``Intake.receive`` with the token as the upload's ``source_ref``, in one
   batch per source and poll (submitted at the end of the poll).
3. Then it is moved to ``done/`` (or deleted, if the source says so). A file refused while
   streaming (too large) goes to ``failed/``.

Files found in ``processing/`` at the start of a poll were interrupted (crash, storage down). If an
upload with their token exists, they finish step 3; otherwise they are received again. A file is
therefore never lost and never received twice.

- Hidden files, directories and symlinks in the folder are ignored, and files are opened with
  ``O_NOFOLLOW``.
- The folder must resolve inside the tenant's directory.
- Pickup pauses while the tenant has the source's ``max_pending_pages`` waiting.
- File names are never logged; they are stored only sealed with the upload (T06).
- Only one worker watches at a time (``WatchLeader``, a PostgreSQL advisory lock), so pickups never
  race.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import stat
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from prometheus_client import CollectorRegistry, Counter
from sqlalchemy import Connection, Engine, text

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import BatchId, SourceId, TenantId, UploadId
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.intake import Channel, Intake, UploadStatus, UploadView

log = get_logger(__name__)

WATCH_SUBFOLDERS: Final = ("processing", "done", "failed")
CHUNK: Final = 1 << 20
MAX_NAME_BYTES: Final = 200
"""Of the original name kept in ``processing/`` names, below the usual 255-byte limit."""
LEADER_LOCK: Final = 0x6F63725F77617463  # "ocr_watc"
_PROCESSING: Final = re.compile(r"^([0-9a-f]{16})_(.+)$", re.DOTALL)


@dataclass(frozen=True, slots=True)
class WatchedFolder:
    tenant: TenantId
    source_id: SourceId
    folder: str
    """Relative to the tenant's directory; checked when configured (``admin.check_folder``)."""
    form_hint: str | None
    max_pending_pages: int
    delete_after: bool


class WatchSources(Protocol):
    def watched(self) -> Sequence[WatchedFolder]:
        """The active watched folders of every active tenant."""
        ...


class FolderUnavailableError(Exception):
    pass


def _short(name: str) -> str:
    data = name.encode("utf-8", "surrogateescape")
    if len(data) <= MAX_NAME_BYTES:
        return name
    return data[-MAX_NAME_BYTES:].decode("utf-8", "ignore")  # keep the extension


def _printable(name: str) -> str:
    """Names that are not valid UTF-8 on the share come with surrogate escapes; keep what can be
    read and replace the rest, so the name can be sealed."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except FileNotFoundError:
        return False


class _Batch:
    """One batch per source and poll, created on the first file."""

    def __init__(self, intake: Intake, source: WatchedFolder) -> None:
        self.intake, self.source = intake, source
        self.batch_id: BatchId | None = None

    def get(self) -> BatchId:
        if self.batch_id is None:
            self.batch_id = self.intake.create_batch(
                self.source.tenant,
                Channel.WATCHED_FOLDER,
                actor=self.source.source_id,
                form_hint=self.source.form_hint,
                source_id=self.source.source_id,
            )
        return self.batch_id

    def close(self) -> None:
        if self.batch_id is not None:
            self.intake.submit_batch(self.source.tenant, self.batch_id)


class FolderWatcher:
    def __init__(
        self,
        intake: Intake,
        sources: WatchSources,
        root: Path,
        pending: Callable[[Connection], int],
        audit: AuditLog,
        registry: CollectorRegistry | None = None,
    ) -> None:
        self.intake, self.sources, self.root = intake, sources, root
        self.pending, self.audit = pending, audit
        self._seen: dict[tuple[SourceId, str], tuple[int, int]] = {}
        self._files = Counter(
            "ocricr_watch_files",
            "Watched-folder files handled, by outcome.",
            ["outcome"],
            registry=registry,
        )

    # ---------------------------------------------------------------- polling

    def poll(self) -> None:
        """One pass over every active source. Errors are logged per source, never fatal."""
        try:
            sources = list(self.sources.watched())
        except Exception as exc:  # noqa: BLE001 - the next poll tries again
            log.error("watch.sources_failed", exc=exc)
            return
        active = {s.source_id for s in sources}
        self._seen = {k: v for k, v in self._seen.items() if k[0] in active}
        for source in sources:
            try:
                self.poll_source(source)
            except FolderUnavailableError:
                log.warning("watch.folder_unavailable", source_id=source.source_id)
            except Exception as exc:  # noqa: BLE001 - files stay in processing/ for the next poll
                log.error("watch.poll_failed", source_id=source.source_id, exc=exc)

    def folder(self, source: WatchedFolder) -> Path:
        """The source's folder, resolved; it must be a directory inside the tenant's directory."""
        try:
            tenant_dir = (self.root / str(source.tenant)).resolve(strict=True)
            base = (tenant_dir / source.folder).resolve(strict=True)
        except OSError:
            raise FolderUnavailableError from None
        if not base.is_relative_to(tenant_dir) or base == tenant_dir or not _is_dir(base):
            raise FolderUnavailableError
        for sub in WATCH_SUBFOLDERS:
            path = base / sub
            if not _is_dir(path):
                try:
                    path.mkdir(mode=0o750)
                except OSError:
                    raise FolderUnavailableError from None
        return base

    def poll_source(self, source: WatchedFolder) -> None:
        base = self.folder(source)
        batch = _Batch(self.intake, source)
        try:
            for name in sorted(self._listing(base / "processing")):  # interrupted earlier
                self._handle(source, base, name, batch)
            current = self._listing(base)
            stable = sorted(
                n for n, seen in current.items() if self._seen.get((source.source_id, n)) == seen
            )
            for key in [k for k in self._seen if k[0] == source.source_id]:
                del self._seen[key]
            for name, seen in current.items():
                self._seen[(source.source_id, name)] = seen
            for name in stable:
                if self._over_quota(source):
                    log.info("watch.quota_reached", source_id=source.source_id)
                    break
                processing = f"{secrets.token_hex(8)}_{_short(name)}"
                try:
                    (base / name).rename(base / "processing" / processing)
                except FileNotFoundError:
                    continue  # removed in the meantime
                del self._seen[(source.source_id, name)]
                self._handle(source, base, processing, batch)
        finally:
            batch.close()

    @staticmethod
    def _listing(folder: Path) -> dict[str, tuple[int, int]]:
        """Regular, non-hidden files directly in ``folder``: name -> (size, mtime in ns)."""
        found: dict[str, tuple[int, int]] = {}
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.is_file(follow_symlinks=False):
                    continue
                info = entry.stat(follow_symlinks=False)
                found[entry.name] = (info.st_size, info.st_mtime_ns)
        return found

    def _over_quota(self, source: WatchedFolder) -> bool:
        with tenant_scope(source.tenant), tenant_transaction(self.intake.engine) as conn:
            waiting = self.pending(conn) + self.intake.pending_uploads(conn)
        return waiting >= source.max_pending_pages

    # ---------------------------------------------------------------- one file

    def _handle(self, source: WatchedFolder, base: Path, processing: str, batch: _Batch) -> None:
        path = base / "processing" / processing
        match = _PROCESSING.fullmatch(processing)
        if match is None:  # not put there by us
            self._finish(path, base / "failed" / processing, "foreign", source)
            return
        token, name = match[1], match[2]
        upload = self.intake.by_source_ref(source.tenant, token)
        if upload is None:
            received = self._receive(source, path, name, token, batch)
            if received is None:
                self._finish(path, base / "failed" / processing, "unreadable", source)
                return
            upload = received
        if upload.status is UploadStatus.REJECTED:
            self._finish(path, base / "failed" / processing, "rejected", source, upload)
        elif source.delete_after:
            path.unlink(missing_ok=True)
            self._count("received", source, upload)
        else:
            self._finish(path, base / "done" / processing, "received", source, upload)

    def _receive(
        self, source: WatchedFolder, path: Path, name: str, token: str, batch: _Batch
    ) -> UploadView | None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None

            def chunks() -> Iterator[bytes]:
                while chunk := file.read(CHUNK):
                    yield chunk

            def record(conn: Connection, upload_id: UploadId) -> None:
                self.audit.append(
                    conn,
                    AuditEvent(
                        AuditType.UPLOAD_RECEIVED,
                        ActorKind.SYSTEM,
                        actor=source.source_id,
                        targets={"batch": batch.get(), "upload": upload_id},
                    ),
                )

            upload_id = self.intake.receive(
                source.tenant,
                batch.get(),
                chunks(),
                original_name=_printable(name),
                on_received=record,
                source_ref=token,
            )
        with tenant_scope(source.tenant):
            return self.intake.get(upload_id)

    def _finish(
        self,
        path: Path,
        target: Path,
        outcome: str,
        source: WatchedFolder,
        upload: UploadView | None = None,
    ) -> None:
        path.rename(target)
        self._count(outcome, source, upload)

    def _count(self, outcome: str, source: WatchedFolder, upload: UploadView | None) -> None:
        self._files.labels(outcome=outcome).inc()
        log.info(
            "watch.file",
            source_id=source.source_id,
            upload_id=None if upload is None else upload.upload_id,
            outcome=SafeStr(outcome),
        )


class WatchLeader:
    """Only the worker holding a session-level PostgreSQL advisory lock watches folders; when it
    stops, its connection closes and another worker takes over."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._conn: Connection | None = None

    def acquire(self) -> bool:
        if self._conn is not None:
            self._conn.execute(text("SELECT 1"))  # still connected, so still holding the lock
            self._conn.commit()
            return True
        conn = self.engine.connect()
        try:
            held = bool(
                conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LEADER_LOCK}).scalar()
            )
            conn.commit()
        except Exception:
            conn.close()
            raise
        if not held:
            conn.close()
            return False
        self._conn = conn
        return True

    def release(self) -> None:
        if self._conn is None:
            return
        conn, self._conn = self._conn, None
        with contextlib.suppress(Exception):  # closing the session releases the lock anyway
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LEADER_LOCK})
            conn.commit()
        with contextlib.suppress(Exception):  # already gone
            conn.close()


def watch_loop(
    watcher: FolderWatcher, leader: WatchLeader, stop: threading.Event, interval: float
) -> None:
    """Poll every ``interval`` seconds while this worker is the leader."""
    try:
        while not stop.is_set():
            try:
                if leader.acquire():
                    watcher.poll()
            except Exception as exc:  # noqa: BLE001 - a lost database connection, say
                log.error("watch.loop_failed", exc=exc)
                leader.release()
            stop.wait(interval)
    finally:
        leader.release()
