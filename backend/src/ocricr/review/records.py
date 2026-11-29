"""The review part of a document's canonical result (Phase 1 plan §7; ADR 0032).

What ``ocricr.export`` needs to assemble a ``DocumentResult``: each field's final value with who
produced it, the document's warnings, and the review history (keys, marks, adjudications and
corrections, each with its value and handling time). Values come out of their seals here, so a
``ReviewRecord`` is personal data: never log it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, select

from ocricr.core.crypto import ValueCipher
from ocricr.core.ids import DocumentId, TenantId, UserId
from ocricr.review.tables import review_actions, review_documents, review_fields, review_tasks

VALUE_ACTIONS = ("key", "mark", "adjudicate", "correct")
"""Actions that carry a value or a mark; skips and wrong-crop reports carry neither."""


@dataclass(frozen=True, slots=True)
class FinalField:
    name: str
    written: str | bool | None
    normalized: str | bool | None
    mark: str | None
    produced_by: str
    """A user ID, or ``agreement`` when two blind keys agreed."""
    at: datetime
    warnings: tuple[str, ...] = ()
    """Validator warnings the keyer confirmed (ADR 0030)."""


@dataclass(frozen=True, slots=True)
class ActionRecord:
    field_name: str
    actor: UserId
    action: str
    """``key``, ``mark``, ``adjudicate`` or ``correct``."""
    written: str | bool | None
    mark: str | None
    duration_ms: int | None
    at: datetime


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    warnings: tuple[str, ...]
    fields: dict[str, FinalField]
    """Final fields only, by name."""
    actions: tuple[ActionRecord, ...]
    """In the order they happened."""


def _open(cipher: ValueCipher, tenant: TenantId, context: str, sealed: bytes | None) -> Any:
    if sealed is None:
        return None
    return json.loads(cipher.open(tenant, context, sealed))


def review_record(
    conn: Connection, cipher: ValueCipher, tenant: TenantId, document_id: DocumentId
) -> ReviewRecord | None:
    """None if the document never went through review. Run in the tenant's transaction."""
    doc = conn.execute(
        select(review_documents.c.warnings).where(review_documents.c.document_id == document_id)
    ).one_or_none()
    if doc is None:
        return None
    fields = {}
    for r in conn.execute(
        select(review_fields).where(
            review_fields.c.document_id == document_id, review_fields.c.state == "final"
        )
    ).all():
        context = f"review_fields:{document_id}:{r.field_name}"
        fields[r.field_name] = FinalField(
            r.field_name,
            _open(cipher, tenant, f"{context}:written", r.final_written),
            _open(cipher, tenant, f"{context}:normalized", r.final_normalized),
            r.final_mark,
            r.produced_by,
            r.updated_at,
            tuple(r.warnings),
        )
    # By task (indexed in every partition), not by document: the task IDs come from
    # ``review_tasks``, which is indexed by document.
    tasks = select(review_tasks.c.id).where(review_tasks.c.document_id == document_id)
    a = review_actions
    actions = tuple(
        ActionRecord(
            r.field_name,
            r.actor,
            r.action,
            _open(cipher, tenant, f"review_actions:{r.task_id}:written", r.written),
            r.mark,
            r.duration_ms,
            r.at,
        )
        for r in conn.execute(
            select(a.c.task_id, a.c.field_name, a.c.actor, a.c.action, a.c.written, a.c.mark)
            .add_columns(a.c.duration_ms, a.c.at)
            .where(a.c.task_id.in_(tasks), a.c.action.in_(VALUE_ACTIONS))
            .order_by(a.c.at, a.c.id)
        ).all()
    )
    return ReviewRecord(tuple(doc.warnings), fields, actions)
