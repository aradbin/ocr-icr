"""One finished form downloaded by a supervisor (ADR 0049).

The file is what a destination would get: the canonical result as JSON, or every field in form
order as a CSV that spreadsheets open. Who took it, when, the format and the file's SHA-256 are
stored and audited in one transaction, before a byte is returned. A download is not a delivery:
the document's state does not change. One document per call; many go through maker-checker
(``export.bulk``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, insert, select

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, DownloadId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.tenancy import tenant_scope
from ocricr.export.deliver import Results
from ocricr.export.formats import FormatError, to_csv, to_json
from ocricr.export.interface import Payload
from ocricr.export.tables import export_downloads
from ocricr.pipeline.api import DocumentLifecycle, DocumentNotFoundError

log = get_logger(__name__)

DownloadFormat = Literal["csv", "json"]
FINISHED: Final = frozenset({DocumentState.VERIFIED, DocumentState.EXPORTED})


class DownloadError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


@dataclass(frozen=True, slots=True)
class DownloadView:
    user_id: UserId
    format: str
    at: datetime


class Downloads:
    def __init__(
        self,
        engine: Engine,
        results: Results,
        lifecycle: DocumentLifecycle,
        clock: Clock,
        audit: AuditLog,
    ) -> None:
        self.engine, self.results, self.lifecycle = engine, results, lifecycle
        self.clock, self.audit = clock, audit

    def download(
        self, tenant: TenantId, user: UserId, document_id: DocumentId, fmt: DownloadFormat
    ) -> tuple[Payload, int]:
        """The file and the form's number. Raises ``DownloadError``."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            try:
                document = self.lifecycle.get(conn, document_id)
            except DocumentNotFoundError:
                raise DownloadError(404, "not_found") from None
            if document.state not in FINISHED:
                raise DownloadError(409, "document_not_finished")
            try:
                result, definition = self.results.build(conn, tenant, document_id)
                if fmt == "json":
                    payload = to_json(result)
                elif definition is None:
                    raise DownloadError(409, "form_unavailable")
                else:
                    payload = to_csv(result, (), [f.name for f in definition.fields], "excel")
            except ValidationError:
                log.error("export.result_invalid", document_id=document_id)
                raise DownloadError(500, "result_invalid") from None
            except FormatError as exc:
                raise DownloadError(409, exc.code) from None
            download_id = DownloadId.new(self.clock)
            conn.execute(
                insert(export_downloads).values(
                    id=download_id,
                    tenant_id=tenant,
                    document_id=document_id,
                    user_id=user,
                    format=fmt,
                    payload_sha256=payload.sha256,
                    payload_bytes=len(payload.body),
                    at=self.clock.now(),
                )
            )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.DOCUMENT_DOWNLOADED,
                    ActorKind.USER,
                    actor=user,
                    targets={"document": document_id, "download": download_id},
                    reason=fmt,
                ),
            )
        return payload, document.number


def downloads(conn: Connection, document_id: DocumentId) -> list[DownloadView]:
    """Oldest first. Run in the tenant's transaction."""
    d = export_downloads
    rows = conn.execute(select(d).where(d.c.document_id == document_id).order_by(d.c.at, d.c.id))
    return [DownloadView(r.user_id, r.format, r.at) for r in rows]
