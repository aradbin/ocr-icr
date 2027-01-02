"""The review workflow: leases, keying, blind double keying, adjudication (ADR 0030).

- **Leases and pre-fetch.** ``next_tasks`` leases up to ``prefetch`` tasks (3) to a person, renewing
  the ones they hold: one document at a time, in form order, and one person at a time in each role
  on it (first key, second key, adjudication; ADR 0048). An expired lease is free for anyone; a
  skipped task is not offered again to the person who skipped it, except with ``one_person``
  (ADR 0050): then it comes back after everything else. What a supervisor sent back comes first
  then, also to the person who keyed it.
- **Blind keys.** A person never gets the second key of a field whose other key they hold or
  submitted, and never sees the other key's value.
- **Submitting** checks the lease, the keying constraints (hard) and the validators (warnings the
  person must confirm), records the action with its handling time, and resolves the field:
  - one key needed: final;
  - two: equal normalized values (or the same mark) are final; different ones open an
    adjudication task for a senior verifier who keyed neither (human decision 2026-11-28).
- **A document** is complete when every field is final: a required field marked illegible or
  empty sends it to the supervisor exception queue, otherwise it becomes ``verified`` with any
  failed cross-field rules as warnings. "Wrong crop" sends it to the exception queue at once.

- **Proposals.** The machine's reading pre-fills one key task of a field (slot 1), for its holder to
  confirm or correct. The other blind keyer and the adjudicator never learn of it. Nothing is
  final without a person's submission. Whether the reading was kept, and whether it matched the
  final value, is recorded without the value (demo plan item 4).

Values are sealed (``ValueCipher``), and every view of content (crop, adjudication values) and every
decision is audited in its transaction (ADR 0028).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Final

from sqlalchemy import (
    ColumnElement,
    Connection,
    Engine,
    Uuid,
    and_,
    any_,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)

from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType
from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TaskId, TenantId, UserId
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FieldDef, FormDefinition
from ocricr.core.schemas.lifecycle import DocumentState, FieldState, check_field_transition
from ocricr.core.storage import ObjectStore
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import (
    CardState,
    CardValues,
    CardValueView,
    DocumentLifecycle,
    FieldCrops,
    export_job,
)
from ocricr.review.definitions import Definitions
from ocricr.review.proposals import PROPOSAL_SLOT, agrees, matches, usable
from ocricr.review.tables import review_actions, review_documents, review_fields, review_tasks
from ocricr.validation.api import (
    Context,
    KeyingError,
    KeyingRules,
    Mark,
    cross_field_warnings,
    keying_rules,
    normalize,
    prepare,
    warnings,
)

log = get_logger(__name__)

PREFETCH: Final = 3
LEASE: Final = timedelta(minutes=10)
RESUME: Final = timedelta(hours=12)
"""A document someone keyed part of this recently is theirs first when they come back, among
documents of the same priority."""
UNDO: Final = timedelta(seconds=30)
"""An operator may correct their own submitted value this long after (plan §5.11)."""
CARD_DIFFERS: Final = "card_differs"
"""The value is not what the identity card behind the form says. A warning, not a refusal: the form
is what people signed, and the card may be the wrong one."""
KEYED: Final = ("key", "mark", "correct")
AGREEMENT: Final = "agreement"
"""``produced_by`` of a value two blind keys agreed on (both keyers are in the actions)."""
ACTOR: Final = SafeStr("review")


class ReviewError(Exception):
    """Refused; ``status`` and constant ``code`` for the API. ``details`` are constant codes too."""

    def __init__(self, status: int, code: str, details: tuple[str, ...] = ()) -> None:
        super().__init__(code)
        self.status, self.code, self.details = status, code, details


@dataclass(frozen=True, slots=True)
class TaskView:
    task_id: TaskId
    kind: str
    document_id: DocumentId
    field_name: str
    field_type: str
    lease_expires_at: Any


@dataclass(frozen=True, slots=True)
class Keyed:
    written: str | bool | None
    mark: Mark | None


@dataclass(frozen=True, slots=True)
class CardNote:
    state: CardState
    offered: bool
    """Whether ``proposal`` is the card's value rather than a reading of the handwriting."""
    image: bool
    """Whether there is a picture of that part of the card (``card_strip``)."""


@dataclass(frozen=True, slots=True)
class TaskDetail:
    task: TaskView
    form_id: str
    form_version: str
    field: FieldDef
    rules: KeyingRules
    keyed: tuple[Keyed, ...]
    """For adjudication: the two blind keys, in slot order. Empty for key tasks."""
    proposal: str | bool | None = None
    """The machine's reading, as written, for the holder to check. Only for key slot 1."""
    card: CardNote | None = None
    """What a card behind the form says about the field. Only for key slot 1."""


@dataclass(frozen=True, slots=True)
class Submission:
    value: str | bool | None = None
    mark: Mark | None = None
    confirmed_warnings: tuple[str, ...] = ()
    duration_ms: int | None = None
    """Active handling time measured by the client (idle periods excluded)."""


@dataclass(frozen=True, slots=True)
class Outcome:
    field_state: FieldState
    document_status: str
    warnings: tuple[str, ...]


def _seal_value(value: str | bool | None) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode()


def _view(row: Any) -> TaskView:
    return TaskView(
        row.id, row.kind, row.document_id, row.field_name, row.field_type, row.lease_expires_at
    )


class ReviewService:
    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        cipher: ValueCipher,
        clock: Clock,
        definitions: Definitions,
        audit: AuditLog,
        lifecycle: DocumentLifecycle,
        prefetch: int = PREFETCH,
        lease: timedelta = LEASE,
        *,
        one_person: bool = False,
    ) -> None:
        self.engine, self.store, self.cipher, self.clock = engine, store, cipher, clock
        self.definitions, self.audit, self.lifecycle = definitions, audit, lifecycle
        self.crops, self.cards = FieldCrops(cipher), CardValues(cipher)
        self.prefetch, self.lease = prefetch, lease
        self.one_person = one_person

    # ---------------------------------------------------------------- leasing

    def next_tasks(self, tenant: TenantId, user: UserId, kind: str) -> list[TaskView]:
        """The tasks leased to ``user`` (renewed), topped up to ``prefetch``, in form order.

        One form at a time: a person gets every field of one document that is theirs to key in
        one role (first or second key, or adjudication) before another document, and nobody else
        is given that role on it while they hold a lease there.
        """
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            t = review_tasks
            conn.execute(
                update(t)
                .where(t.c.holder == user, t.c.state == "leased", t.c.kind == kind)
                .where(t.c.lease_expires_at > now)
                .values(lease_expires_at=now + self.lease)
            )
            held = self._leased(conn, user, kind, now)
            if len(held) < self.prefetch:
                work = (
                    (held[0].document_id, held[0].slot)
                    if held
                    else self._pick(conn, tenant, user, kind, now)
                )
                if work is not None:
                    self._claim(conn, tenant, user, kind, work, self.prefetch - len(held), now)
                    held = self._leased(conn, user, kind, now)
            order = self._order(conn, tenant, {r.document_id for r in held})
        held.sort(key=lambda r: (r.skipped, order.get((r.document_id, r.field_name), 0)))
        return [_view(r) for r in held]

    def _leased(self, conn: Connection, user: UserId, kind: str, now: datetime) -> list[Any]:
        t = review_tasks
        return list(
            conn.execute(
                select(t, self.skipped(user).label("skipped"))
                .where(t.c.holder == user, t.c.state == "leased", t.c.kind == kind)
                .where(t.c.lease_expires_at > now)
                .order_by(t.c.leased_at, t.c.document_id, t.c.id)
            )
        )

    def skipped(self, user: UserId) -> ColumnElement[bool]:
        """Tasks that ``user`` skipped or may not have back. ``skipped_by`` also names whoever
        keyed a value before a supervisor sent it back; with ``one_person`` those get it again, so
        only their own skips count."""
        t, a = review_tasks, review_actions
        if self.one_person:
            return exists().where(a.c.task_id == t.c.id, a.c.actor == user, a.c.action == "skip")
        return literal(user.uuid, Uuid()) == any_(t.c.skipped_by)

    def release_keys(self, conn: Connection, user: UserId) -> None:
        """Put back what ``user`` holds for keying, so that their next task is picked anew."""
        t = review_tasks
        conn.execute(
            update(t)
            .where(t.c.holder == user, t.c.state == "leased", t.c.kind == "key")
            .values(
                state="open", holder=None, leased_at=None, served_at=None, lease_expires_at=None
            )
        )

    def _claimable(self, user: UserId, kind: str, now: datetime) -> tuple[ColumnElement[bool], ...]:
        """Tasks this person may take: free, blind, and not skipped by them (if there is anyone
        else to take those)."""
        t = review_tasks
        other = t.alias("other")
        same_field = and_(
            other.c.document_id == t.c.document_id,
            other.c.field_name == t.c.field_name,
            other.c.kind == "key",
            other.c.round == t.c.round,
            other.c.id != t.c.id,
        )
        keyed = other.c.done_by == user
        if kind == "key":
            keyed = or_(and_(other.c.holder == user, other.c.state == "leased"), keyed)
        free = (
            t.c.kind == kind,
            or_(t.c.state == "open", and_(t.c.state == "leased", t.c.lease_expires_at <= now)),
            ~exists().where(same_field, keyed),
        )
        return free if self.one_person else (*free, ~self.skipped(user))

    def _pick(
        self, conn: Connection, tenant: TenantId, user: UserId, kind: str, now: datetime
    ) -> tuple[DocumentId, int] | None:
        """The next document and role for someone who holds nothing: by priority, then what they
        left unfinished today, then by age (ADR 0048). With ``one_person``, what was sent back goes
        before all of these (ADR 0050). Picking takes turns per tenant, so that two people never
        start the same document in the same role at once."""
        conn.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"review.pick:{tenant}", 0)))
        )
        t = review_tasks
        busy, mine = t.alias("busy"), t.alias("mine")

        def same_work(x: Any) -> ColumnElement[bool]:
            return and_(
                x.c.document_id == t.c.document_id, x.c.kind == t.c.kind, x.c.slot == t.c.slot
            )

        query = (
            select(t.c.document_id, t.c.slot, t.c.priority, self.skipped(user).label("skipped"))
            .where(*self._claimable(user, kind, now))
            .where(
                ~exists().where(
                    same_work(busy),
                    busy.c.state == "leased",
                    busy.c.holder != user,
                    busy.c.lease_expires_at > now,
                )
            )
            .order_by(
                self.skipped(user),  # what they skipped comes last
                t.c.priority.desc(),
                t.c.created_at,
                t.c.document_id,
                t.c.slot,
            )
            .limit(1)
        )
        a = review_actions
        today = select(a.c.document_id).where(a.c.actor == user, a.c.at > now - RESUME)
        started = query.where(
            t.c.document_id.in_(today),
            exists().where(same_work(mine), mine.c.done_by == user),
            ~self.skipped(user),
        )
        # Two queries, because ordering all open work by who started it is slow.
        row, mine_first = conn.execute(query).first(), conn.execute(started).first()
        if mine_first and row and (row.skipped or row.priority <= mine_first.priority):
            row = mine_first
        if self.one_person:
            sent_back = query.where(t.c.round > 1, ~self.skipped(user))
            row = conn.execute(sent_back).first() or row
        return None if row is None else (row.document_id, row.slot)

    def _claim(
        self,
        conn: Connection,
        tenant: TenantId,
        user: UserId,
        kind: str,
        work: tuple[DocumentId, int],
        wanted: int,
        now: datetime,
    ) -> None:
        t = review_tasks
        document_id, slot = work
        rows = conn.execute(
            select(t.c.id, t.c.field_name, self.skipped(user).label("skipped"))
            .where(t.c.document_id == document_id, t.c.slot == slot)
            .where(*self._claimable(user, kind, now))
            .with_for_update(of=t, skip_locked=True)
        ).all()
        order = self._order(conn, tenant, {document_id})
        rows = sorted(rows, key=lambda r: (r.skipped, order.get((document_id, r.field_name), 0)))
        if rows:
            conn.execute(
                update(t)
                .where(t.c.id.in_([r.id for r in rows[:wanted]]))
                .values(
                    state="leased",
                    holder=user,
                    leased_at=now,
                    served_at=None,
                    lease_expires_at=now + self.lease,
                )
            )

    def _order(
        self, conn: Connection, tenant: TenantId, documents: set[DocumentId]
    ) -> dict[tuple[DocumentId, str], int]:
        """Each field's place on its form (none for a form no longer available: opening its task
        says so)."""
        order = {}
        for d in documents:
            try:
                fields = self._definition(tenant, conn, d).fields
            except ReviewError:
                continue
            order.update({(d, field.name): i for i, field in enumerate(fields)})
        return order

    def held(self, conn: Connection, task_id: TaskId, user: UserId) -> Any:
        """The task's row, if ``user`` holds it with a live lease."""
        return self._held(conn, task_id, user, lock=False)

    def _held(self, conn: Connection, task_id: TaskId, user: UserId, *, lock: bool) -> Any:
        query = select(review_tasks).where(review_tasks.c.id == task_id)
        row = conn.execute(query.with_for_update() if lock else query).one_or_none()
        if row is None:
            raise ReviewError(404, "not_found")
        if row.state != "leased" or row.holder != user:
            raise ReviewError(409, "task_not_held")
        if row.lease_expires_at <= self.clock.now():
            raise ReviewError(409, "lease_expired")
        return row

    def _definition(
        self, tenant: TenantId, conn: Connection, document_id: DocumentId
    ) -> FormDefinition:
        doc = conn.execute(
            select(review_documents.c.form_id, review_documents.c.form_version).where(
                review_documents.c.document_id == document_id
            )
        ).one()
        definition = self.definitions.definition(tenant, doc.form_id, doc.form_version)
        if definition is None:
            raise ReviewError(409, "form_unavailable")
        return definition

    # ---------------------------------------------------------------- reading

    def task(self, tenant: TenantId, user: UserId, task_id: TaskId) -> TaskDetail:
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._held(conn, task_id, user, lock=False)
            definition = self._definition(tenant, conn, row.document_id)
            keyed: tuple[Keyed, ...] = ()
            proposal, card = self._shown(conn, tenant, row, definition.field(row.field_name))
            if row.kind == "adjudicate":
                keyed = tuple(self._keys(conn, tenant, row.document_id, row.field_name, row.round))
                self.audit.append(
                    conn,
                    AuditEvent(
                        AuditType.VALUES_VIEWED,
                        ActorKind.USER,
                        actor=user,
                        targets={"task": task_id, "document": row.document_id},
                    ),
                )
        field = definition.field(row.field_name)
        return TaskDetail(
            _view(row),
            definition.form_id,
            definition.version,
            field,
            keying_rules(field),
            keyed,
            proposal,
            card,
        )

    def _reading(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId, field: FieldDef
    ) -> str | bool | None:
        """The machine's reading of a field, if it can go into the field's input."""
        candidates = self.crops.candidates(conn, tenant, document_id, field.name)
        return usable(field, candidates[0].value) if candidates else None

    def _shown(
        self, conn: Connection, tenant: TenantId, task: Any, field: FieldDef
    ) -> tuple[str | bool | None, CardNote | None]:
        """The reading this task's holder sees, and what a card says: only the keyer of slot 1
        sees them. A card is printed, so its value goes before a reading of the handwriting."""
        if task.kind != "key" or task.slot != PROPOSAL_SLOT:
            return None, None
        card = self._card(conn, tenant, task.document_id, field)
        value = None if card is None or not card.values else usable(field, card.values[0])
        note = None
        if card is not None:
            note = CardNote(card.state, value is not None, card.crop_key is not None)
        if value is None:
            value = self._reading(conn, tenant, task.document_id, field)
        return value, note

    def _card(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId, field: FieldDef
    ) -> CardValueView | None:
        if not field.card_fields:
            return None
        return self.cards.get(conn, tenant, document_id, field.name)

    def _differs(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        field: FieldDef,
        normalized: str | bool | None,
    ) -> tuple[str, ...]:
        """The warning for a value that is not what the card says. A blind keyer learns that
        there is a difference only after typing, and never what the card says."""
        if not isinstance(normalized, str):
            return ()
        card = self._card(conn, tenant, document_id, field)
        if card is None or not card.values or agrees(field, card.values, normalized):
            return ()
        return (CARD_DIFFERS,)

    def _used(
        self, conn: Connection, tenant: TenantId, task: Any, field: FieldDef, normalized: Any
    ) -> str | None:
        """What the person did with the reading they were shown; None if there was none.
        ``normalized`` is None for a mark."""
        shown, _ = self._shown(conn, tenant, task, field)
        if shown is None:
            return None
        return "confirmed" if matches(field, shown, normalized) else "corrected"

    def crop(self, tenant: TenantId, user: UserId, task_id: TaskId) -> bytes:
        """The field's crop (PNG), for the task's holder only; audited."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._held(conn, task_id, user, lock=True)
            crops = self.crops.for_document(conn, row.document_id)
            crop = next((c for c in crops if c.field_name == row.field_name), None)
            if crop is None:
                raise ReviewError(409, "crop_missing")
            if row.served_at is None:
                conn.execute(
                    update(review_tasks)
                    .where(review_tasks.c.id == task_id)
                    .values(served_at=self.clock.now())
                )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.CROP_VIEWED,
                    ActorKind.USER,
                    actor=user,
                    targets={"task": task_id, "document": row.document_id},
                ),
            )
        return self.store.get(tenant, crop.crop_key)

    def card_strip(self, tenant: TenantId, user: UserId, task_id: TaskId) -> bytes:
        """The part of the card that states the field's value (PNG); audited. Only for whoever
        also sees its value: to a blind keyer it doesn't exist."""
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            row = self._held(conn, task_id, user, lock=False)
            card = None
            if row.kind == "key" and row.slot == PROPOSAL_SLOT:
                field = self._definition(tenant, conn, row.document_id).field(row.field_name)
                card = self._card(conn, tenant, row.document_id, field)
            if card is None or card.crop_key is None:
                raise ReviewError(404, "not_found")
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.CROP_VIEWED,
                    ActorKind.USER,
                    actor=user,
                    targets={"task": task_id, "document": row.document_id},
                    reason="identity_card",
                ),
            )
        return self.store.get(tenant, card.crop_key)

    def _keys(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        field_name: str,
        round_: int,
    ) -> list[Keyed]:
        rows = conn.execute(
            select(review_actions.c.task_id, review_actions.c.written, review_actions.c.mark)
            .join(review_tasks, review_tasks.c.id == review_actions.c.task_id)
            .where(
                review_actions.c.document_id == document_id,
                review_actions.c.field_name == field_name,
                review_actions.c.action.in_(KEYED),
                review_tasks.c.kind == "key",
                review_tasks.c.round == round_,
            )
            .order_by(review_tasks.c.slot, review_actions.c.id)
        ).all()
        rows = list({r.task_id: r for r in rows}.values())  # a correction replaces the key
        return [
            Keyed(
                None if r.written is None else self._open(tenant, r.task_id, "written", r.written),
                None if r.mark is None else Mark(r.mark),
            )
            for r in rows
        ]

    def _open(self, tenant: TenantId, task_id: TaskId, column: str, sealed: bytes) -> Any:
        return json.loads(self.cipher.open(tenant, f"review_actions:{task_id}:{column}", sealed))

    # ---------------------------------------------------------------- acting

    def submit(
        self,
        tenant: TenantId,
        user: UserId,
        task_id: TaskId,
        submission: Submission,
        kind: str = "key",
    ) -> Outcome:
        """Submit a ``kind`` task (``key`` or ``adjudicate``); another kind is not found."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._held(conn, task_id, user, lock=True)
            if task.kind != kind:
                raise ReviewError(404, "not_found")
            definition = self._definition(tenant, conn, task.document_id)
            field = definition.field(task.field_name)
            written, normalized, failed = self._check(
                conn, tenant, task.document_id, field, submission, now.date()
            )
            used = self._used(conn, tenant, task, field, normalized)
            conn.execute(
                insert(review_actions).values(
                    tenant_id=tenant,
                    task_id=task_id,
                    document_id=task.document_id,
                    field_name=task.field_name,
                    actor=user,
                    action=(
                        "adjudicate"
                        if task.kind == "adjudicate"
                        else ("mark" if submission.mark else "key")
                    ),
                    written=self._seal(tenant, task_id, "written", written, submission.mark),
                    normalized=self._seal(
                        tenant, task_id, "normalized", normalized, submission.mark
                    ),
                    mark=None if submission.mark is None else submission.mark.value,
                    warnings_confirmed=list(failed),
                    duration_ms=submission.duration_ms,
                    proposal=used,
                    served_at=task.served_at,
                    at=now,
                )
            )
            conn.execute(
                update(review_tasks)
                .where(review_tasks.c.id == task_id)
                .values(state="done", done_by=user, done_at=now, holder=None, lease_expires_at=None)
            )
            adjudicating = task.kind == "adjudicate"
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.FIELD_ADJUDICATED if adjudicating else AuditType.FIELD_KEYED,
                    ActorKind.USER,
                    actor=user,
                    targets={"task": task_id, "document": task.document_id},
                    reason=None if used is None else f"proposal_{used}",
                ),
            )
            state = self._resolve(conn, tenant, task, user, definition, now)
            status = self._document_status(conn, task.document_id)
        log.info(
            "review.submitted",
            task_id=task_id,
            document_id=task.document_id,
            kind=SafeStr(task.kind),
            field_state=state,
            warnings_confirmed=len(failed),
        )
        return Outcome(state, status, failed)

    def _check(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        field: FieldDef,
        submission: Submission,
        today: date,
    ) -> tuple[str | bool | None, str | bool | None, tuple[str, ...]]:
        """(written, normalized, confirmed warnings); raises ``ReviewError`` with a code."""
        if submission.mark is not None:
            if submission.value is not None:
                raise ReviewError(422, "value_and_mark")
            return None, None, ()
        if submission.value is None:
            raise ReviewError(422, "value_missing")
        try:
            prepared = prepare(field, submission.value)
        except KeyingError as exc:
            raise ReviewError(422, exc.code) from None
        normalized = normalize(field, prepared.base)
        # Forms are dated in local time; a day of slack keeps "today" from looking like the future
        # anywhere east of UTC (warnings only).
        failed = warnings(field, normalized, Context(today=today + timedelta(days=1)))
        failed += self._differs(conn, tenant, document_id, field, normalized)
        missing = tuple(w for w in failed if w not in submission.confirmed_warnings)
        if missing:
            raise ReviewError(422, "warnings_unconfirmed", missing)
        return prepared.written, normalized, failed

    def _seal(
        self,
        tenant: TenantId,
        task_id: TaskId,
        column: str,
        value: str | bool | None,
        mark: Mark | None,
    ) -> bytes | None:
        if mark is not None:
            return None
        return self.cipher.seal(tenant, f"review_actions:{task_id}:{column}", _seal_value(value))

    # ---------------------------------------------------------------- resolving

    def _actions(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        field_name: str,
        round_: int,
    ) -> list[tuple[TaskId, str, Any, Any, str | None, UserId]]:
        """Submitted key and adjudication actions of a field in its current round: (task, kind,
        written, normalized, mark, actor), key slots first."""
        rows = conn.execute(
            select(
                review_actions.c.task_id,
                review_tasks.c.kind,
                review_actions.c.written,
                review_actions.c.normalized,
                review_actions.c.mark,
                review_actions.c.actor,
            )
            .join(review_tasks, review_tasks.c.id == review_actions.c.task_id)
            .where(
                review_actions.c.document_id == document_id,
                review_actions.c.field_name == field_name,
                review_actions.c.action.in_([*KEYED, "adjudicate"]),
                review_tasks.c.round == round_,
            )
            .order_by(review_tasks.c.kind.desc(), review_tasks.c.slot, review_actions.c.id)
        ).all()
        rows = list({r.task_id: r for r in rows}.values())  # the latest action of each task
        out = []
        for r in rows:
            written = (
                None if r.written is None else self._open(tenant, r.task_id, "written", r.written)
            )
            normalized = (
                None
                if r.normalized is None
                else self._open(tenant, r.task_id, "normalized", r.normalized)
            )
            out.append((r.task_id, r.kind, written, normalized, r.mark, r.actor))
        return out

    def _resolve(
        self,
        conn: Connection,
        tenant: TenantId,
        task: Any,
        user: UserId,
        definition: FormDefinition,
        now: Any,
    ) -> FieldState:
        f = review_fields
        row = conn.execute(
            select(f)
            .where(f.c.document_id == task.document_id, f.c.field_name == task.field_name)
            .with_for_update()
        ).one()
        state = FieldState(row.state)
        actions = self._actions(conn, tenant, task.document_id, task.field_name, row.round)
        field = definition.field(task.field_name)
        today = now.date() + timedelta(days=1)

        def move(*states: FieldState) -> None:
            """Check each transition; write the state unless it is final (``_finalize`` writes
            the final state together with the value, as the table's constraint requires)."""
            nonlocal state
            for new in states:
                check_field_transition(state, new)
                state = new
            if state is FieldState.FINAL:
                return
            conn.execute(
                update(f)
                .where(f.c.document_id == task.document_id, f.c.field_name == task.field_name)
                .values(state=state.value, updated_at=now)
            )

        def settle(written: Any, normalized: Any, mark: str | None, producer: str) -> None:
            """Final, unless a required field ended with a mark: then it waits in ``reviewed``
            for a supervisor, with the agreed mark (ADR 0040)."""
            if mark is not None and field.required:
                if state is not FieldState.REVIEWED:
                    move(FieldState.REVIEWED)
                conn.execute(
                    update(f)
                    .where(f.c.document_id == task.document_id, f.c.field_name == task.field_name)
                    .values(final_mark=mark, updated_at=now)
                )
                return
            if state is FieldState.REVIEWED:
                move(FieldState.DOUBLE_REVIEWED, FieldState.FINAL)
            else:
                move(FieldState.REVIEWED, FieldState.FINAL)
            self._finalize(
                conn, tenant, task, field, written, normalized, mark, producer, today, now
            )

        settled = True
        if task.kind == "adjudicate":
            _, _, written, normalized, mark, _ = actions[-1]
            settle(written, normalized, mark, str(user))
        else:
            keys = [a for a in actions if a[1] == "key"]
            if row.keys_needed == 1:
                _, _, written, normalized, mark, _ = keys[0]
                settle(written, normalized, mark, str(user))
            elif len(keys) == 1:
                move(FieldState.REVIEWED)
                settled = False
            else:
                first, second = keys[0], keys[1]
                if (first[3], first[4]) == (second[3], second[4]):
                    settle(second[2], second[3], second[4], AGREEMENT)
                else:
                    move(FieldState.NEEDS_REVIEW)
                    settled = False
                    conn.execute(
                        insert(review_tasks).values(
                            id=TaskId.new(self.clock),
                            tenant_id=tenant,
                            document_id=task.document_id,
                            field_name=task.field_name,
                            field_type=task.field_type,
                            kind="adjudicate",
                            slot=0,
                            round=row.round,
                            state="open",
                            priority=1,
                            created_at=now,
                        )
                    )
        if settled:
            self._complete_if_done(conn, tenant, task.document_id, definition, now)
        return state

    def _finalize(
        self,
        conn: Connection,
        tenant: TenantId,
        task: Any,
        field: FieldDef,
        written: Any,
        normalized: Any,
        mark: str | None,
        produced_by: str,
        today: date,
        now: Any,
    ) -> None:
        context = f"review_fields:{task.document_id}:{task.field_name}"
        reading = self._reading(conn, tenant, task.document_id, field)
        right = None
        if reading is not None:
            right = "right" if matches(field, reading, normalized) else "wrong"
        values: dict[str, Any] = {
            "proposal": right,
            "state": FieldState.FINAL.value,
            "produced_by": produced_by,
            "final_mark": mark,
        }
        if mark is None:
            values["final_written"] = self.cipher.seal(
                tenant, f"{context}:written", _seal_value(written)
            )
            values["final_normalized"] = self.cipher.seal(
                tenant, f"{context}:normalized", _seal_value(normalized)
            )
            failed = warnings(field, normalized, Context(today=today))
            failed += self._differs(conn, tenant, task.document_id, field, normalized)
            values["warnings"] = list(failed)
        else:  # a mark has no value (a correction may replace one)
            values |= {"final_written": None, "final_normalized": None, "warnings": []}
        conn.execute(
            update(review_fields)
            .where(
                review_fields.c.document_id == task.document_id,
                review_fields.c.field_name == task.field_name,
            )
            .values(updated_at=now, **values)
        )

    def final_values(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId
    ) -> dict[str, tuple[Any, Any, str | None]]:
        """Final (written, normalized, mark) per field name, for fields that are final."""
        rows = conn.execute(
            select(review_fields).where(
                review_fields.c.document_id == document_id, review_fields.c.state == "final"
            )
        ).all()
        out = {}
        for r in rows:
            context = f"review_fields:{document_id}:{r.field_name}"

            def opened(column: str, sealed: bytes | None, ctx: str = context) -> Any:
                if sealed is None:
                    return None
                return json.loads(self.cipher.open(tenant, f"{ctx}:{column}", sealed))

            out[r.field_name] = (
                opened("written", r.final_written),
                opened("normalized", r.final_normalized),
                r.final_mark,
            )
        return out

    def _complete_if_done(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        definition: FormDefinition,
        now: Any,
    ) -> None:
        rows = conn.execute(
            select(
                review_fields.c.field_name, review_fields.c.state, review_fields.c.final_mark
            ).where(review_fields.c.document_id == document_id)
        ).all()
        awaiting = {
            r.field_name: r.final_mark for r in rows if r.state == "reviewed" and r.final_mark
        }
        if any(r.state != "final" and r.field_name not in awaiting for r in rows):
            return
        doc = conn.execute(
            select(review_documents.c.status)
            .where(review_documents.c.document_id == document_id)
            .with_for_update()
        ).one()
        if doc.status != "in_review":
            return
        if awaiting:
            first = next(f.name for f in definition.fields if f.name in awaiting)
            reason = f"required_field_{awaiting[first]}"
            self._flag(conn, document_id, reason, ActorKind.SYSTEM, None, now)
            return
        self.verify(conn, tenant, document_id, definition, now)

    def verify(
        self,
        conn: Connection,
        tenant: TenantId,
        document_id: DocumentId,
        definition: FormDefinition,
        now: Any,
    ) -> None:
        """Every field is final: record failed cross-field rules and move to ``verified``, with the
        export job in the same transaction (ADR 0032)."""
        finals = self.final_values(conn, tenant, document_id)
        failed = cross_field_warnings(
            definition,
            {name: value[1] for name, value in finals.items()},
            Context(today=now.date() + timedelta(days=1)),
        )
        conn.execute(
            update(review_documents)
            .where(review_documents.c.document_id == document_id)
            .values(status="done", warnings=list(failed), updated_at=now)
        )
        self.lifecycle.transition(
            conn,
            document_id,
            DocumentState.VERIFIED,
            actor=ACTOR,
            next_jobs=[export_job(tenant, document_id)],
        )
        log.info("review.document_verified", document_id=document_id, warnings=len(failed))

    def _flag(
        self,
        conn: Connection,
        document_id: DocumentId,
        reason: str,
        kind: ActorKind,
        user: UserId | None,
        now: Any,
    ) -> None:
        """Into the supervisor exception queue; open work on the document is cancelled."""
        conn.execute(
            update(review_documents)
            .where(review_documents.c.document_id == document_id)
            .values(status="exception", reason=reason, updated_at=now)
        )
        conn.execute(
            update(review_tasks)
            .where(review_tasks.c.document_id == document_id)
            .where(review_tasks.c.state.in_(["open", "leased"]))
            .values(state="cancelled", holder=None, lease_expires_at=None)
        )
        self.audit.append(
            conn,
            AuditEvent(
                AuditType.DOCUMENT_FLAGGED,
                kind,
                actor=user if user is not None else "review",
                targets={"document": document_id},
                reason=reason,
            ),
        )
        log.info("review.document_flagged", document_id=document_id, reason=SafeStr(reason))

    def _document_status(self, conn: Connection, document_id: DocumentId) -> str:
        status: str = conn.execute(
            select(review_documents.c.status).where(review_documents.c.document_id == document_id)
        ).scalar_one()
        return status

    # ---------------------------------------------------------------- correcting (undo)

    def correct(
        self, tenant: TenantId, user: UserId, task_id: TaskId, submission: Submission
    ) -> Outcome:
        """Replace your own key within the undo window (30 s), while nothing depends on it yet:
        the document is still in review and no other key of the field has been compared with it.
        A single key's final value is corrected in place (same producer, still final)."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = conn.execute(
                select(review_tasks).where(review_tasks.c.id == task_id).with_for_update()
            ).one_or_none()
            if task is None:
                raise ReviewError(404, "not_found")
            if task.kind != "key" or task.state != "done" or task.done_by != user:
                raise ReviewError(409, "correction_not_allowed")
            if now - task.done_at > UNDO:
                raise ReviewError(409, "undo_window_passed")
            doc = conn.execute(
                select(review_documents.c.status)
                .where(review_documents.c.document_id == task.document_id)
                .with_for_update()
            ).one()
            f = review_fields
            field_row = conn.execute(
                select(f)
                .where(f.c.document_id == task.document_id, f.c.field_name == task.field_name)
                .with_for_update()
            ).one()
            others = conn.execute(
                select(func.count())
                .select_from(review_tasks)
                .where(
                    review_tasks.c.document_id == task.document_id,
                    review_tasks.c.field_name == task.field_name,
                    review_tasks.c.round == task.round,
                    review_tasks.c.id != task_id,
                    review_tasks.c.state == "done",
                )
            ).scalar_one()
            if doc.status != "in_review" or field_row.round != task.round or others:
                raise ReviewError(409, "too_late")
            definition = self._definition(tenant, conn, task.document_id)
            field = definition.field(task.field_name)
            written, normalized, failed = self._check(
                conn, tenant, task.document_id, field, submission, now.date()
            )
            single = field_row.keys_needed == 1
            if single and submission.mark is not None and field.required:
                raise ReviewError(409, "correction_not_allowed")  # a supervisor matter now
            used = self._used(conn, tenant, task, field, normalized)
            conn.execute(
                insert(review_actions).values(
                    tenant_id=tenant,
                    task_id=task_id,
                    document_id=task.document_id,
                    field_name=task.field_name,
                    actor=user,
                    action="correct",
                    written=self._seal(tenant, task_id, "written", written, submission.mark),
                    normalized=self._seal(
                        tenant, task_id, "normalized", normalized, submission.mark
                    ),
                    mark=None if submission.mark is None else submission.mark.value,
                    warnings_confirmed=list(failed),
                    duration_ms=submission.duration_ms,
                    proposal=used,
                    at=now,
                )
            )
            if single:
                today = now.date() + timedelta(days=1)
                mark = None if submission.mark is None else submission.mark.value
                self._finalize(
                    conn, tenant, task, field, written, normalized, mark, str(user), today, now
                )
            self.audit.append(
                conn,
                AuditEvent(
                    AuditType.FIELD_CORRECTED,
                    ActorKind.USER,
                    actor=user,
                    targets={"task": task_id, "document": task.document_id},
                ),
            )
            state = FieldState(
                conn.execute(
                    select(f.c.state).where(
                        f.c.document_id == task.document_id, f.c.field_name == task.field_name
                    )
                ).scalar_one()
            )
        log.info("review.corrected", task_id=task_id, document_id=task.document_id)
        return Outcome(state, "in_review", failed)

    # ---------------------------------------------------------------- skipping, flagging

    def skip(self, tenant: TenantId, user: UserId, task_id: TaskId) -> None:
        """Back to the queue for someone else; not offered to this person again."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._held(conn, task_id, user, lock=True)
            conn.execute(
                update(review_tasks)
                .where(review_tasks.c.id == task_id)
                .values(
                    state="open",
                    holder=None,
                    leased_at=None,
                    served_at=None,
                    lease_expires_at=None,
                    skipped_by=func.array_append(review_tasks.c.skipped_by, user.uuid),
                )
            )
            self._record(conn, tenant, task, user, "skip", now)

    def wrong_crop(self, tenant: TenantId, user: UserId, task_id: TaskId) -> None:
        """The crop doesn't show the field: the document goes to the supervisor exception queue
        (manual alignment, step 16)."""
        now = self.clock.now()
        with tenant_scope(tenant), tenant_transaction(self.engine) as conn:
            task = self._held(conn, task_id, user, lock=True)
            self._record(conn, tenant, task, user, "wrong_crop", now)
            conn.execute(
                select(review_documents.c.status)
                .where(review_documents.c.document_id == task.document_id)
                .with_for_update()
            ).one()
            self._flag(conn, task.document_id, "wrong_crop", ActorKind.USER, user, now)

    def _record(
        self, conn: Connection, tenant: TenantId, task: Any, user: UserId, action: str, now: Any
    ) -> None:
        conn.execute(
            insert(review_actions).values(
                tenant_id=tenant,
                task_id=task.id,
                document_id=task.document_id,
                field_name=task.field_name,
                actor=user,
                action=action,
                served_at=task.served_at,
                at=now,
            )
        )

    # ---------------------------------------------------------------- for tests and reports

    @staticmethod
    def counts(conn: Connection, document_id: DocumentId) -> Mapping[str, int]:
        rows = conn.execute(
            select(review_tasks.c.kind, review_tasks.c.state, func.count())
            .where(review_tasks.c.document_id == document_id)
            .group_by(review_tasks.c.kind, review_tasks.c.state)
        ).all()
        return {f"{r[0]}:{r[1]}": int(r[2]) for r in rows}


def task_ids(views: Sequence[TaskView]) -> list[TaskId]:
    return [v.task_id for v in views]
