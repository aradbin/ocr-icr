"""Dead-letter routing for jobs about one document (ADR 0034; no silent failures)."""

from __future__ import annotations

from sqlalchemy import Engine

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId
from ocricr.core.jobs import JobContext
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.pipeline.documents import DocumentLifecycle

log = get_logger(__name__)


class DocumentFailureRouting:
    """Mixin for handlers whose payload names a ``document_id``.

    When such a job is dead-lettered, the document moves to ``failed`` with the job's reason, where
    supervisors see it in the exception queue (Phase 1 plan §4.3).
    """

    engine: Engine
    lifecycle: DocumentLifecycle

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        document_id = ctx.payload.get("document_id")
        if not isinstance(document_id, DocumentId):
            log.error("job.dead_letter_without_document", job_id=ctx.job_id, kind=SafeStr(ctx.kind))
            return
        with tenant_transaction(self.engine) as conn:
            moved = self.lifecycle.route_failure(
                conn, document_id, reason=reason, actor=SafeStr(f"job:{ctx.kind}")
            )
        log.info(
            "document.failure_routed",
            document_id=document_id,
            job_id=ctx.job_id,
            reason=reason,
            moved=moved,
        )
