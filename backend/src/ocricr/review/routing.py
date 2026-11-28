"""Extracted documents become review work (Phase 1 plan §5.14; ADR 0030).

``review.route`` runs once a document's fields are cropped. In one transaction with the move to
``in_review`` it creates, for every field of the Form Definition:

- a ``review_fields`` row in ``needs_review`` (Phase 1 has no recognition: nothing is
  auto-accepted);
- one blind key task, or two for ``verification: double_review`` (approved 2026-11-24) and for
  fields picked for QA sampling (``qa_sample_rate`` of the others, a fresh random draw each).

The job is idempotent: a document no longer ``extracted`` is left alone.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Final

from sqlalchemy import Engine, insert

from ocricr.core.clock import Clock
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TaskId
from ocricr.core.jobs import JobContext, PermanentJobError
from ocricr.core.log import get_logger
from ocricr.core.safe import Count, SafeStr
from ocricr.core.schemas.formdef import FieldDef, FormDefinition, VerificationMode
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.pipeline.api import REVIEW_JOB, DocumentFailureRouting, DocumentLifecycle
from ocricr.review.definitions import Definitions
from ocricr.review.tables import review_documents, review_fields, review_tasks

log = get_logger(__name__)

ACTOR: Final = SafeStr("stage:review.route")


def _random() -> float:
    return secrets.randbelow(1_000_000) / 1_000_000


def keys_needed(
    field: FieldDef, definition: FormDefinition, draw: Callable[[], float]
) -> tuple[int, bool]:
    """(blind keys, picked for QA sampling) for one field."""
    if field.verification is VerificationMode.DOUBLE_REVIEW:
        return 2, False
    if draw() < definition.qa_sample_rate:
        return 2, True
    return 1, False


class RouteHandler(DocumentFailureRouting):
    kind = REVIEW_JOB

    def __init__(
        self,
        engine: Engine,
        lifecycle: DocumentLifecycle,
        clock: Clock,
        definitions: Definitions,
        draw: Callable[[], float] = _random,
    ) -> None:
        self.engine, self.lifecycle, self.clock = engine, lifecycle, clock
        self.definitions, self.draw = definitions, draw

    def run(self, ctx: JobContext) -> None:
        document_id = ctx.payload.get("document_id")
        if not isinstance(document_id, DocumentId):
            raise PermanentJobError(SafeStr("payload_invalid"))
        with tenant_transaction(self.engine) as conn:
            document = self.lifecycle.get(conn, document_id)
            if document.state is not DocumentState.EXTRACTED:
                return
            if document.form_id is None or document.form_version is None:
                raise PermanentJobError(SafeStr("form_unknown"))
        definition = self.definitions.definition(
            ctx.tenant, str(document.form_id), str(document.form_version)
        )
        if definition is None:
            raise PermanentJobError(SafeStr("form_not_in_catalog"))
        now = self.clock.now()
        fields, tasks, sampled = [], [], 0
        for field in definition.fields:
            keys, qa = keys_needed(field, definition, self.draw)
            sampled += qa
            fields.append(
                {
                    "tenant_id": ctx.tenant,
                    "document_id": document_id,
                    "field_name": field.name,
                    "state": FieldState.NEEDS_REVIEW.value,
                    "keys_needed": keys,
                    "qa_sample": qa,
                    "updated_at": now,
                }
            )
            tasks += [
                {
                    "id": TaskId.new(self.clock),
                    "tenant_id": ctx.tenant,
                    "document_id": document_id,
                    "field_name": field.name,
                    "field_type": field.type.value,
                    "kind": "key",
                    "slot": slot,
                    "state": "open",
                    "created_at": now,
                }
                for slot in range(1, keys + 1)
            ]
        with tenant_transaction(self.engine) as conn:
            moved = self.lifecycle.transition(
                conn, document_id, DocumentState.IN_REVIEW, actor=ACTOR
            )
            if not moved:
                return  # routed by an earlier attempt
            conn.execute(
                insert(review_documents).values(
                    document_id=document_id,
                    tenant_id=ctx.tenant,
                    form_id=definition.form_id,
                    form_version=definition.version,
                    status="in_review",
                    created_at=now,
                    updated_at=now,
                )
            )
            conn.execute(insert(review_fields), fields)
            conn.execute(insert(review_tasks), tasks)
        log.info(
            "review.routed",
            document_id=document_id,
            fields=Count(len(fields)),
            tasks=Count(len(tasks)),
            qa_sampled=Count(sampled),
        )
