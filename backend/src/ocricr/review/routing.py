"""Extracted documents become review work (Phase 1 plan §5.14; ADR 0030).

``review.route`` runs once a document's fields are cropped. In one transaction with the move to
``in_review`` it creates, for every field of the Form Definition:

- a ``review_fields`` row in ``needs_review`` (Phase 1 has no recognition: nothing is
  auto-accepted);
- one blind key task, or two for ``verification: double_review`` (approved 2026-11-24) and for
  fields picked for QA sampling (``qa_sample_rate`` of the others, a fresh random draw each).
  With ``one_person`` (ADR 0050) always one.

The job is idempotent: a document no longer ``extracted`` is left alone.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Any, Final

from sqlalchemy import Connection, Engine, insert, select, update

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
        *,
        one_person: bool = False,
    ) -> None:
        self.engine, self.lifecycle, self.clock = engine, lifecycle, clock
        self.definitions, self.draw = definitions, draw
        self.one_person = one_person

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
            keys, qa = (1, False) if self.one_person else keys_needed(field, definition, self.draw)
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
            if self._reroute(conn, ctx, document_id, now):
                return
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

    def _reroute(
        self, conn: Connection, ctx: JobContext, document_id: DocumentId, now: Any
    ) -> bool:
        """A document review has seen before, cropped again after a manual alignment (ADR 0040):
        every field that isn't final gets a new round of blind keys from its new crop; final
        values stay final. Returns False for a document seen for the first time."""
        exists = conn.execute(
            select(review_documents.c.document_id)
            .where(review_documents.c.document_id == document_id)
            .with_for_update()
        ).first()
        if exists is None:
            return False
        f = review_fields
        open_fields = conn.execute(
            select(f).where(f.c.document_id == document_id, f.c.state != FieldState.FINAL.value)
        ).all()
        conn.execute(
            update(review_tasks)
            .where(review_tasks.c.document_id == document_id)
            .where(review_tasks.c.state.in_(["open", "leased"]))
            .values(state="cancelled", holder=None, lease_expires_at=None)
        )
        types = dict(
            conn.execute(
                select(review_tasks.c.field_name, review_tasks.c.field_type)
                .where(review_tasks.c.document_id == document_id)
                .distinct()
            ).all()
        )
        for row in open_fields:
            conn.execute(
                update(f)
                .where(f.c.document_id == document_id, f.c.field_name == row.field_name)
                .values(
                    state=FieldState.NEEDS_REVIEW.value,
                    final_mark=None,
                    round=row.round + 1,
                    updated_at=now,
                )
            )
            conn.execute(
                insert(review_tasks),
                [
                    {
                        "id": TaskId.new(self.clock),
                        "tenant_id": ctx.tenant,
                        "document_id": document_id,
                        "field_name": row.field_name,
                        "field_type": types[row.field_name],
                        "kind": "key",
                        "slot": slot,
                        "round": row.round + 1,
                        "state": "open",
                        "priority": 1,
                        "created_at": now,
                    }
                    for slot in range(1, row.keys_needed + 1)
                ],
            )
        conn.execute(
            update(review_documents)
            .where(review_documents.c.document_id == document_id)
            .values(status="in_review", reason=None, updated_at=now)
        )
        log.info("review.rerouted", document_id=document_id, fields=Count(len(open_fields)))
        return True
