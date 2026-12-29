"""Where every form is: the Forms list, by stage (ADR 0047).

A document is in one stage, the earliest that still needs work: read by the computer, checked by
the first person, typed by a second person, settled by a senior; then finished, or stopped for a
supervisor, or rejected. The list says how far each one is (counts of values), never a value or a
name. Supervisors follow every document, uploaders those of their own batches.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Subquery,
    and_,
    case,
    func,
    literal,
    select,
)

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, EntityId, TenantId
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import Intake
from ocricr.pipeline.api import DocumentFilter, ListedDocument, count_documents, list_documents
from ocricr.review.definitions import Definitions
from ocricr.review.tables import review_documents, review_fields, review_tasks


class Stage(StrEnum):
    READING = "reading"
    FIRST_CHECK = "first_check"
    SECOND_CHECK = "second_check"
    SETTLE = "settle"
    STOPPED = "stopped"
    FINISHED = "finished"
    REJECTED = "rejected"


COUNTED: Final = (
    Stage.READING,
    Stage.FIRST_CHECK,
    Stage.SECOND_CHECK,
    Stage.SETTLE,
    Stage.STOPPED,
)
"""Stages with work left. Finished and rejected documents only grow in number: not counted."""

_STATES: Final = {
    Stage.READING: (
        DocumentState.RECEIVED,
        DocumentState.PREPROCESSED,
        DocumentState.CLASSIFIED,
        DocumentState.EXTRACTED,
    ),
    Stage.FINISHED: (DocumentState.VERIFIED, DocumentState.EXPORTED),
    Stage.REJECTED: (DocumentState.REJECTED,),
}
_STAGE_OF: Final = {state: stage for stage, states in _STATES.items() for state in states}


@dataclass(frozen=True, slots=True)
class FollowedForm:
    document_id: DocumentId
    number: int
    form_id: str | None
    title: str | None
    title_bn: str | None
    created_at: datetime
    updated_at: datetime
    stage: Stage
    done: int | None
    """Values finished in this stage, of ``total``; None where the stage has no such count."""
    total: int | None
    reason: str | None
    """Why it stopped or was rejected, as a code."""
    sent: bool
    """Finished, and delivered to at least one destination."""


def _progress(only: Collection[DocumentId] | None = None) -> Subquery:
    """Per document under review: how many values each stage has, and has done.

    A field needs one or two key tasks; the first is done once fewer are left than it needs.
    """
    d, f, t = review_documents, review_fields, review_tasks
    left = (
        select(t.c.document_id, t.c.field_name, t.c.kind, func.count().label("left"))
        .where(t.c.state.in_(["open", "leased"]))
        .group_by(t.c.document_id, t.c.field_name, t.c.kind)
    )
    fields = select(d.c.document_id.label("id"), f.c.field_name, f.c.keys_needed).join(
        f, f.c.document_id == d.c.document_id
    )
    if only is None:
        under_review = select(d.c.document_id).where(d.c.status == "in_review")
        left = left.where(t.c.document_id.in_(under_review))
        fields = fields.where(d.c.status == "in_review")
    else:
        left = left.where(t.c.document_id.in_(only))
        fields = fields.where(d.c.status == "in_review", d.c.document_id.in_(only))
    open_tasks, every = left.subquery(), fields.subquery()
    keys, settling = open_tasks.alias("keys"), open_tasks.alias("settling")

    def of(tasks: Any, kind: str) -> ColumnElement[bool]:
        return and_(
            tasks.c.document_id == every.c.id,
            tasks.c.field_name == every.c.field_name,
            tasks.c.kind == kind,
        )

    keys_left = func.coalesce(keys.c.left, 0)
    twice = every.c.keys_needed == 2
    return (
        select(
            every.c.id,
            func.count().label("fields"),
            func.count().filter(keys_left < every.c.keys_needed).label("first_done"),
            func.count().filter(twice).label("second"),
            func.count().filter(twice, keys_left == 0).label("second_done"),
            func.count(settling.c.left).label("settle"),
        )
        .select_from(
            every.outerjoin(keys, of(keys, "key")).outerjoin(settling, of(settling, "adjudicate"))
        )
        .group_by(every.c.id)
        .subquery()
    )


def _stage(p: Subquery) -> ColumnElement[str]:
    return case(
        (p.c.first_done < p.c.fields, literal(Stage.FIRST_CHECK.value)),
        (p.c.second_done < p.c.second, literal(Stage.SECOND_CHECK.value)),
        else_=literal(Stage.SETTLE.value),
    )


class Following:
    def __init__(self, engine: Engine, definitions: Definitions) -> None:
        self.engine, self.definitions = engine, definitions

    @staticmethod
    def _filter(
        stage: Stage | None, owner: EntityId | None, number: int | None = None
    ) -> DocumentFilter:
        among = None
        if stage is Stage.STOPPED:
            d = review_documents
            among = select(d.c.document_id).where(d.c.status == "exception")
        elif stage in (Stage.FIRST_CHECK, Stage.SECOND_CHECK, Stage.SETTLE):
            p = _progress()
            among = select(p.c.id).where(_stage(p) == stage.value)
        return DocumentFilter(
            states=() if stage is None else _STATES.get(stage, ()),
            stopped=stage is Stage.STOPPED,
            among=among,
            uploads=None if owner is None else Intake.owned_uploads(owner),
            number=number,
        )

    def forms(
        self,
        tenant: TenantId,
        *,
        owner: EntityId | None,
        stage: Stage | None,
        number: int | None,
        after: int | None,
        limit: int,
    ) -> list[FollowedForm]:
        """Newest first. ``owner``: only what came from this person's (or client's) uploads."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            rows = list_documents(conn, self._filter(stage, owner, number), after, limit)
            work = self._work(conn, [r.document_id for r in rows])
        titles: dict[tuple[str, str], tuple[str | None, str | None]] = {}
        for r in rows:
            if r.form_id is None or r.form_version is None:
                continue
            key = (str(r.form_id), str(r.form_version))
            if key not in titles:
                found = self.definitions.definition(tenant, *key)
                titles[key] = (None, None) if found is None else (found.title.en, found.title.bn)
        return [
            self._form(
                r,
                work.get(r.document_id),
                titles.get((str(r.form_id), str(r.form_version)), (None, None)),
            )
            for r in rows
        ]

    def counts(self, tenant: TenantId, *, owner: EntityId | None) -> dict[Stage, int]:
        """How many documents are in each stage that has work left."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            p = _progress()  # once for the three stages it tells apart
            under_review = select(_stage(p).label("stage"), func.count()).group_by("stage")
            if owner is not None:
                under_review = under_review.where(p.c.id.in_(self._filter(None, owner).ids()))
            found = {Stage(name): int(count) for name, count in conn.execute(under_review)}
            for s in (Stage.READING, Stage.STOPPED):
                found[s] = count_documents(conn, self._filter(s, owner))
        return {s: found.get(s, 0) for s in COUNTED}

    @staticmethod
    def _work(conn: Connection, ids: list[DocumentId]) -> dict[DocumentId, Any]:
        """What review knows of these documents: their status, reason, stage and progress."""
        if not ids:
            return {}
        d, p = review_documents, _progress(ids)
        rows = conn.execute(
            select(d.c.document_id, d.c.status, d.c.reason, p, _stage(p).label("stage"))
            .select_from(d.outerjoin(p, p.c.id == d.c.document_id))
            .where(d.c.document_id.in_(ids))
        )
        return {r.document_id: r for r in rows}

    @staticmethod
    def _form(r: ListedDocument, work: Any, title: tuple[str | None, str | None]) -> FollowedForm:
        done = total = None
        reason = None if r.reason is None else str(r.reason)
        stage = _STAGE_OF.get(r.state, Stage.STOPPED)
        if r.state is DocumentState.IN_REVIEW and r.reason is None and work is not None:
            if work.status == "exception":
                reason = work.reason
            elif work.fields is not None:
                stage = Stage(work.stage)
                done, total = {
                    Stage.FIRST_CHECK: (work.first_done, work.fields),
                    Stage.SECOND_CHECK: (work.second_done, work.second),
                    Stage.SETTLE: (None, work.settle),
                }[stage]
        return FollowedForm(
            r.document_id,
            r.number,
            None if r.form_id is None else str(r.form_id),
            *title,
            r.created_at,
            r.updated_at,
            stage,
            done,
            total,
            reason if stage in (Stage.STOPPED, Stage.REJECTED) else None,
            r.state is DocumentState.EXPORTED,
        )
