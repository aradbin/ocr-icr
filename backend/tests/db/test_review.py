"""The review workflow on PostgreSQL (ADR 0030): routing, blind keys, adjudication, leases."""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, insert, select, text, update

from ocricr.admin import cli
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.config import Environment, KeySettings, Settings, StorageSettings
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import DocumentId, JobId, PageId, TaskId, TenantId, UserId
from ocricr.core.jobs import JobContext
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FieldDef, FormDefinition, load_form_definition
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.storage import ObjectKey
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import REVIEW_JOB, DocumentLifecycle
from ocricr.pipeline.tables import pipeline_card_values, pipeline_field_crops
from ocricr.review.api import (
    AGREEMENT,
    Decision,
    ReviewError,
    ReviewService,
    RouteHandler,
    Submission,
    Supervision,
    proposal_report,
    render_proposals,
)
from ocricr.review.tables import review_actions, review_documents, review_fields, review_tasks
from ocricr.validation.api import InputKind, Mark, keying_rules

from ..conftest import PgDatabase

FORM: FormDefinition = load_form_definition(
    Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
)
DOUBLE = {f.name for f in FORM.fields if f.verification.value == "double_review"}
GOOD: dict[str, str | bool] = {
    "application_date": "20/11/2026",
    "date_of_birth": "05/03/1990",
    "nominee_date_of_birth": "01/01/1985",
    "declaration_date": "20/11/2026",
    "nid_number": "1990123456789",
    "nominee_nid_number": "1985123456789",
    "mobile_number": "01712345678",
    "email": "rahim@example.com",
    "initial_deposit": "5000",
    "monthly_income": "40000",
    "nominee_share_percent": "100",
    "account_number": "1234567890123",
}
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic crop"


def good(field: FieldDef) -> str | bool:
    if field.name in GOOD:
        return GOOD[field.name]
    rules = keying_rules(field)
    if rules.kind is InputKind.FLAG:
        return True
    if rules.kind is InputKind.CHOICE:
        return rules.options[0]
    return "RAHIM" if rules.uppercase else "Dhaka"


class Fixed:
    def __init__(self, definition: FormDefinition) -> None:
        self.form = definition

    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        ok = (form_id, version) == (self.form.form_id, self.form.version)
        return self.form if ok else None

    def published(self, tenant: TenantId) -> list[FormDefinition]:
        return [self.form]


class Env:
    def __init__(
        self, engine: Engine, root: Path, draw: Callable[[], float], *, one_person: bool = False
    ) -> None:
        self.clock = FakeClock(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))
        self.engine = engine
        self.tenant = TenantId.new()
        keys = DataKeyRing(engine, KekRing(AesKek(os.urandom(32))))
        self.cipher = ValueCipher(keys)
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        self.lifecycle = DocumentLifecycle(PostgresJobQueue(engine, self.clock), self.clock)
        self.audit = AuditLog(self.clock)
        self.router = RouteHandler(
            engine, self.lifecycle, self.clock, Fixed(FORM), draw, one_person=one_person
        )
        self.review = ReviewService(
            engine,
            self.store,
            self.cipher,
            self.clock,
            Fixed(FORM),
            self.audit,
            self.lifecycle,
            one_person=one_person,
        )
        self.alice, self.bob, self.carol = UserId.new(), UserId.new(), UserId.new()

    def document(self, readings: dict[str, str | bool | None] | None = None) -> DocumentId:
        """A document in ``extracted`` with a crop for every field, routed to review.
        ``readings``: what the recognizers read, sealed as the crop stage seals it."""
        document_id = DocumentId.new(self.clock)
        candidates = {
            name: self.cipher.seal(
                self.tenant,
                f"pipeline_field_crops.candidates:{document_id}:{name}",
                json.dumps([{"value": value, "confidence": 0.9}]).encode(),
            )
            for name, value in (readings or {}).items()
        }
        page = PageId.new(self.clock)
        key = ObjectKey.of("crops", str(document_id), "field.png")
        self.store.put(self.tenant, key, PNG, content_type="image/png")
        actor = SafeStr("test")
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            self.lifecycle.create(conn, document_id, actor=actor)
            for state in (DocumentState.PREPROCESSED, DocumentState.CLASSIFIED):
                form = (SafeStr(FORM.form_id), SafeStr(FORM.version))
                self.lifecycle.transition(conn, document_id, state, actor=actor, form=form)
            conn.execute(
                insert(pipeline_field_crops),
                [
                    {
                        "tenant_id": self.tenant,
                        "document_id": document_id,
                        "field_name": f.name,
                        "page_id": page,
                        "crop_key": key.value,
                        "crop_dpi": 300.0,
                        "margin_mm": 1.0,
                        "quad": [0.0] * 8,
                        "shift_x_mm": 0.0,
                        "shift_y_mm": 0.0,
                        "outside_scan": False,
                        "candidates": candidates.get(f.name),
                        "recognizer": "test.reader" if f.name in candidates else None,
                        "confidence": 0.9 if f.name in candidates else None,
                        "created_at": self.clock.now(),
                    }
                    for f in FORM.fields
                ],
            )
            self.lifecycle.transition(conn, document_id, DocumentState.EXTRACTED, actor=actor)
        self.route(document_id)
        return document_id

    def route(self, document_id: DocumentId) -> None:
        ctx = JobContext(
            JobId.new(), REVIEW_JOB, self.tenant, {"document_id": document_id}, 1, self.clock.now()
        )
        with tenant_scope(self.tenant):
            self.router.run(ctx)

    def key_all(
        self,
        user: UserId,
        values: Callable[[FieldDef], Submission] | None = None,
        kind: str = "key",
    ) -> int:
        """Key every task ``user`` can get; returns how many."""
        done = 0
        while tasks := self.review.next_tasks(self.tenant, user, kind):
            for task in tasks:
                field = FORM.field(task.field_name)
                submission = values(field) if values else Submission(value=good(field))
                self.review.submit(self.tenant, user, task.task_id, submission, kind)
                done += 1
        return done

    def proposals(self, user: UserId, kind: str = "key", **values: str) -> dict[str, Any]:
        """Do every task ``user`` can get; returns the proposal each showed."""
        seen = {}

        def key(field: FieldDef) -> Submission:
            return Submission(value=values.get(field.name, good(field)), duration_ms=1000)

        while tasks := self.review.next_tasks(self.tenant, user, kind):
            for task in tasks:
                detail = self.review.task(self.tenant, user, task.task_id)
                seen[task.field_name] = detail.proposal
                self.review.submit(self.tenant, user, task.task_id, key(detail.field), kind)
        return seen

    def state(self, document_id: DocumentId) -> tuple[str, str, str | None]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            doc = self.lifecycle.get(conn, document_id)
            row = conn.execute(
                select(review_documents.c.status, review_documents.c.reason).where(
                    review_documents.c.document_id == document_id
                )
            ).one()
        return doc.state.value, row.status, row.reason

    def fields(self, document_id: DocumentId) -> dict[str, Any]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            rows = conn.execute(
                select(review_fields).where(review_fields.c.document_id == document_id)
            ).all()
        return {r.field_name: r for r in rows}

    def finals(self, document_id: DocumentId) -> dict[str, tuple[Any, Any, str | None]]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            return self.review.final_values(conn, self.tenant, document_id)

    def events(self, db: PgDatabase) -> list[str]:
        with db.admin.begin() as conn:
            rows = conn.execute(
                text("SELECT event_type FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
                {"t": self.tenant.uuid},
            )
            return [r[0] for r in rows]


@pytest.fixture
def env(app_engine: Engine, tmp_path: Path) -> Env:
    return Env(app_engine, tmp_path, lambda: 1.0)  # no QA sampling unless a test asks


def other_value(field: FieldDef) -> Submission:
    value = good(field)
    if field.name == "nid_number":
        value = "1990123456780"
    return Submission(value=value)


# ---------------------------------------------------------------- routing


def test_routing_creates_blind_slots_and_is_idempotent(env: Env) -> None:
    document_id = env.document()
    env.route(document_id)  # a retried job changes nothing
    assert env.state(document_id) == ("in_review", "in_review", None)
    fields = env.fields(document_id)
    assert len(fields) == len(FORM.fields)
    assert {n for n, f in fields.items() if f.keys_needed == 2} == DOUBLE
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        counts = ReviewService.counts(conn, document_id)
    assert counts == {"key:open": len(FORM.fields) + len(DOUBLE)}


def test_qa_sampling_adds_a_blind_second_key(app_engine: Engine, tmp_path: Path) -> None:
    env = Env(app_engine, tmp_path, lambda: 0.0)  # every draw below qa_sample_rate
    fields = env.fields(env.document())
    assert all(f.keys_needed == 2 for f in fields.values())
    assert {n for n, f in fields.items() if f.qa_sample} == {f.name for f in FORM.fields} - DOUBLE


# ---------------------------------------------------------------- keying


def test_blind_double_keying_to_verified(env: Env, migrated: PgDatabase) -> None:
    document_id = env.document()
    assert env.key_all(env.alice) == len(FORM.fields)  # one slot of each field, never both
    assert env.state(document_id)[0] == "in_review"
    assert env.key_all(env.alice) == 0
    assert env.key_all(env.bob) == len(DOUBLE)  # only the second slots are left
    assert env.state(document_id) == ("verified", "done", None)
    fields = env.fields(document_id)
    assert all(f.state == "final" for f in fields.values())
    assert {fields[n].produced_by for n in DOUBLE} == {AGREEMENT}
    single = set(fields) - DOUBLE
    assert {fields[n].produced_by for n in single} == {str(env.alice)}
    finals = env.finals(document_id)
    assert finals["date_of_birth"] == ("05031990", "1990-03-05", None)
    assert finals["applicant_name"] == ("RAHIM", "RAHIM", None)
    assert finals["service_sms_alerts"] == (True, True, None)
    events = env.events(migrated)
    assert events.count("review.field_keyed") == len(FORM.fields) + len(DOUBLE)


def test_a_mismatch_is_adjudicated_by_someone_who_keyed_neither(
    env: Env, migrated: PgDatabase
) -> None:
    document_id = env.document()
    env.key_all(env.alice)
    env.key_all(env.bob, other_value)  # disagrees on the NID only
    assert env.fields(document_id)["nid_number"].state == "needs_review"
    assert env.state(document_id)[0] == "in_review"
    assert env.review.next_tasks(env.tenant, env.alice, "adjudicate") == []
    assert env.review.next_tasks(env.tenant, env.bob, "adjudicate") == []
    (task,) = env.review.next_tasks(env.tenant, env.carol, "adjudicate")
    detail = env.review.task(env.tenant, env.carol, task.task_id)
    assert sorted(k.written for k in detail.keyed) == ["1990123456780", "1990123456789"]  # type: ignore[type-var]
    with pytest.raises(ReviewError) as wrong:  # not through the key route
        env.review.submit(env.tenant, env.carol, task.task_id, Submission(value="1990123456789"))
    assert wrong.value.status == 404
    env.review.submit(
        env.tenant, env.carol, task.task_id, Submission(value="1990123456789"), "adjudicate"
    )
    assert env.state(document_id) == ("verified", "done", None)
    nid = env.fields(document_id)["nid_number"]
    assert (nid.state, nid.produced_by) == ("final", str(env.carol))
    events = env.events(migrated)
    assert "review.values_viewed" in events
    assert "review.field_adjudicated" in events


def test_marks_agree_like_values(env: Env) -> None:
    document_id = env.document()

    def illegible(field: FieldDef) -> Submission:
        if field.name == "nominee_relationship":
            return Submission(mark=Mark.ILLEGIBLE)
        return Submission(value=good(field))

    env.key_all(env.alice, illegible)
    env.key_all(env.bob, illegible)
    # a required field ended illegible: it waits for a supervisor, not final (ADR 0040)
    relationship = env.fields(document_id)["nominee_relationship"]
    assert (relationship.state, relationship.final_mark) == ("reviewed", "illegible")
    assert "nominee_relationship" not in env.finals(document_id)
    assert env.state(document_id) == ("in_review", "exception", "required_field_illegible")


def test_an_optional_field_may_end_empty(env: Env) -> None:
    document_id = env.document()

    def empty(field: FieldDef) -> Submission:
        return (
            Submission(mark=Mark.EMPTY) if field.name == "email" else Submission(value=good(field))
        )

    env.key_all(env.alice, empty)
    env.key_all(env.bob)
    assert env.finals(document_id)["email"] == (None, None, "empty")
    assert env.state(document_id) == ("verified", "done", None)


def test_mark_against_value_is_a_mismatch(env: Env) -> None:
    document_id = env.document()

    def mark_nid(field: FieldDef) -> Submission:
        if field.name == "nid_number":
            return Submission(mark=Mark.ILLEGIBLE)
        return Submission(value=good(field))

    env.key_all(env.alice, mark_nid)
    env.key_all(env.bob)
    assert env.fields(document_id)["nid_number"].state == "needs_review"


@pytest.mark.parametrize(
    ("submission", "code"),
    [
        (Submission(value="1990-12345"), "charset"),
        (Submission(value="19901234567890123456"), "too_long"),
        (Submission(), "value_missing"),
        (Submission(value="1990123456789", mark=Mark.EMPTY), "value_and_mark"),
    ],
)
def test_keying_constraints_are_enforced(env: Env, submission: Submission, code: str) -> None:
    env.document()
    tasks = env.review.next_tasks(env.tenant, env.alice, "key")
    while not any(t.field_name == "nid_number" for t in tasks):
        for t in tasks:
            env.review.submit(
                env.tenant, env.alice, t.task_id, Submission(value=good(FORM.field(t.field_name)))
            )
        tasks = env.review.next_tasks(env.tenant, env.alice, "key")
    task = next(t for t in tasks if t.field_name == "nid_number")
    with pytest.raises(ReviewError) as caught:
        env.review.submit(env.tenant, env.alice, task.task_id, submission)
    assert (caught.value.status, caught.value.code) == (422, code)


def test_warnings_must_be_confirmed_and_are_recorded(env: Env) -> None:
    document_id = env.document()

    def short_nid(field: FieldDef) -> Submission:
        return (
            Submission(value="12345")
            if field.name == "nid_number"
            else Submission(value=good(field))
        )

    with pytest.raises(ReviewError) as caught:
        env.key_all(env.alice, short_nid)
    assert (caught.value.code, caught.value.details) == ("warnings_unconfirmed", ("nid_format",))

    def confirmed(field: FieldDef) -> Submission:
        if field.name == "nid_number":
            return Submission(value="12345", confirmed_warnings=("nid_format",))
        return Submission(value=good(field))

    env.key_all(env.alice, confirmed)
    env.key_all(env.bob, confirmed)
    assert env.fields(document_id)["nid_number"].warnings == ["nid_format"]
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        recorded = (
            conn.execute(
                select(review_actions.c.warnings_confirmed).where(
                    review_actions.c.document_id == document_id,
                    review_actions.c.field_name == "nid_number",
                )
            )
            .scalars()
            .all()
        )
    assert recorded == [["nid_format"], ["nid_format"]]


def test_cross_field_rules_end_as_warnings(env: Env) -> None:
    document_id = env.document()

    def same_nid(field: FieldDef) -> Submission:
        if field.name == "nominee_nid_number":
            return Submission(value=GOOD["nid_number"])
        return Submission(value=good(field))

    env.key_all(env.alice, same_nid)
    env.key_all(env.bob, same_nid)
    assert env.state(document_id) == ("verified", "done", None)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        warnings = conn.execute(
            select(review_documents.c.warnings).where(review_documents.c.document_id == document_id)
        ).scalar_one()
    assert warnings == ["nominee_is_not_applicant"]


def test_values_are_sealed_at_rest(env: Env, migrated: PgDatabase) -> None:
    document_id = env.document()
    env.key_all(env.alice)
    env.key_all(env.bob)
    with migrated.admin.begin() as conn:
        blobs = [
            bytes(b)
            for (b,) in conn.execute(
                text(
                    "SELECT written FROM review_actions"
                    " WHERE document_id = :d AND written IS NOT NULL"
                    " UNION ALL SELECT final_normalized FROM review_fields WHERE document_id = :d"
                    " AND final_normalized IS NOT NULL"
                ),
                {"d": document_id.uuid},
            )
        ]
    assert blobs
    nid = str(GOOD["nid_number"]).encode()
    assert not any(nid in b for b in blobs)


# ---------------------------------------------------------------- leases


def test_prefetch_renews_and_tops_up(env: Env) -> None:
    env.document()
    first = env.review.next_tasks(env.tenant, env.alice, "key")
    assert len(first) == 3
    again = env.review.next_tasks(env.tenant, env.alice, "key")
    assert [t.task_id for t in again] == [t.task_id for t in first]
    assert again[0].lease_expires_at >= first[0].lease_expires_at  # renewed
    env.review.submit(
        env.tenant,
        env.alice,
        first[0].task_id,
        Submission(value=good(FORM.field(first[0].field_name))),
    )
    after = env.review.next_tasks(env.tenant, env.alice, "key")
    assert len(after) == 3
    assert {t.task_id for t in first[1:]} <= {t.task_id for t in after}
    assert not {t.task_id for t in env.review.next_tasks(env.tenant, env.bob, "key")} & {
        t.task_id for t in after
    }


def test_an_expired_lease_passes_to_someone_else(env: Env) -> None:
    env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    env.clock.advance(timedelta(minutes=11))
    taken = env.review.next_tasks(env.tenant, env.bob, "key")
    assert task.task_id in {t.task_id for t in taken}
    with pytest.raises(ReviewError) as caught:
        env.review.submit(
            env.tenant, env.alice, task.task_id, Submission(value=good(FORM.field(task.field_name)))
        )
    assert caught.value.code == "task_not_held"


def test_skipped_tasks_go_to_someone_else(env: Env) -> None:
    env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    env.review.skip(env.tenant, env.alice, task.task_id)
    assert task.task_id not in {
        t.task_id for t in env.review.next_tasks(env.tenant, env.alice, "key")
    }
    env.key_all(env.alice)  # the rest of the form: until then nobody else keys beside her
    assert task.field_name in {f for f, *_ in taken(env, env.bob)}


# ---------------------------------------------------------------- one person (ADR 0050)


@pytest.fixture
def alone(app_engine: Engine, tmp_path: Path) -> Env:
    return Env(app_engine, tmp_path, lambda: 0.0, one_person=True)  # would sample every field


def test_one_person_finishes_a_form_alone(alone: Env) -> None:
    document_id = alone.document()
    assert alone.key_all(alone.alice) == len(FORM.fields)
    assert alone.state(document_id)[:2] == ("verified", "done")
    fields = alone.fields(document_id).values()
    assert {f.produced_by for f in fields} == {str(alone.alice)}
    assert not any(f.qa_sample for f in fields)


def test_what_one_person_skipped_comes_back_last(alone: Env) -> None:
    first, second = two_forms(alone)
    skipped = alone.review.next_tasks(alone.tenant, alone.alice, "key")[0]
    alone.review.skip(alone.tenant, alone.alice, skipped.task_id)
    for _ in FORM.fields[1:]:
        task = alone.review.next_tasks(alone.tenant, alone.alice, "key")[0]
        assert (task.document_id, task.field_name != skipped.field_name) == (first, True)
        value = Submission(value=good(FORM.field(task.field_name)))
        alone.review.submit(alone.tenant, alone.alice, task.task_id, value)
    # Skipped again, it doesn't hold up the next form.
    (again,) = alone.review.next_tasks(alone.tenant, alone.alice, "key")
    assert again.task_id == skipped.task_id
    alone.review.skip(alone.tenant, alone.alice, again.task_id)
    assert alone.review.next_tasks(alone.tenant, alone.alice, "key")[0].document_id == second
    order = taken(alone, alone.alice)
    assert order[-1] == (skipped.field_name, first)
    for document_id in (first, second):
        assert alone.state(document_id)[0] == "verified"


REQUIRED = next(f.name for f in FORM.fields if f.required)


def key_form(env: Env, user: UserId, document_id: DocumentId) -> None:
    """Key the form ``user`` is given, which must be ``document_id``; a required field is
    illegible, so the form waits for a supervisor's decision."""
    for _ in FORM.fields:
        task = env.review.next_tasks(env.tenant, user, "key")[0]
        assert task.document_id == document_id
        value = (
            Submission(mark=Mark.ILLEGIBLE)
            if task.field_name == REQUIRED
            else Submission(value=good(FORM.field(task.field_name)))
        )
        env.review.submit(env.tenant, user, task.task_id, value)
    assert env.state(document_id)[1] == "exception"


def send_back(env: Env, user: UserId, document_id: DocumentId) -> None:
    supervision = Supervision(
        env.engine,
        env.clock,
        env.audit,
        env.lifecycle,
        env.review,
        Fixed(FORM),
        env.store,
        PostgresJobQueue(env.engine, env.clock),
    )
    supervision.decide(env.tenant, user, document_id, Decision.REKEY)


@pytest.mark.parametrize("later", [timedelta(0), timedelta(days=1)])
def test_a_value_sent_back_comes_first(alone: Env, later: timedelta) -> None:
    """Before other forms, whatever their priority, and before the form the person has open."""
    first, second = two_forms(alone)
    key_form(alone, alone.alice, first)
    opened = alone.review.next_tasks(alone.tenant, alone.alice, "key")[0]
    assert opened.document_id == second
    value = Submission(value=good(FORM.field(opened.field_name)))
    alone.review.submit(alone.tenant, alone.alice, opened.task_id, value)
    with tenant_scope(alone.tenant), tenant_transaction(alone.engine) as conn:
        conn.execute(
            update(review_tasks).where(review_tasks.c.document_id == second).values(priority=9)
        )
    send_back(alone, alone.alice, first)
    alone.clock.advance(later)
    (task, *_) = alone.review.next_tasks(alone.tenant, alone.alice, "key")
    assert (task.document_id, task.field_name) == (first, REQUIRED)
    # Then the form they had open goes on where they left it.
    assert taken(alone, alone.alice) == [
        (REQUIRED, first),
        *((f.name, second) for f in FORM.fields[1:]),
    ]
    assert {alone.state(d)[0] for d in (first, second)} == {"verified"}


def test_a_value_sent_back_and_then_skipped_comes_last(alone: Env) -> None:
    first, second = two_forms(alone)
    key_form(alone, alone.alice, first)
    send_back(alone, alone.alice, first)
    (task,) = alone.review.next_tasks(alone.tenant, alone.alice, "key")
    alone.review.skip(alone.tenant, alone.alice, task.task_id)
    assert taken(alone, alone.alice) == [
        *((f.name, second) for f in FORM.fields),
        (REQUIRED, first),
    ]


def test_with_two_people_a_value_sent_back_goes_to_someone_else(env: Env) -> None:
    first, second = two_forms(env)

    def illegible(f: FieldDef) -> Submission:
        return Submission(mark=Mark.ILLEGIBLE) if f.name == REQUIRED else Submission(value=good(f))

    env.key_all(env.alice, illegible)
    env.key_all(env.bob, illegible)
    assert env.state(first)[1] == env.state(second)[1] == "exception"
    third = env.document()
    held = env.review.next_tasks(env.tenant, env.alice, "key")
    send_back(env, env.alice, first)
    assert env.review.next_tasks(env.tenant, env.alice, "key") == held  # keeps what she has
    assert {d for _, d in taken(env, env.alice)} == {third}
    assert (REQUIRED, first) in taken(env, env.bob) + taken(env, env.carol)


def test_two_blind_keys_never_come_from_one_person(app_engine: Engine, tmp_path: Path) -> None:
    """A form routed for two people keeps its second check when the setting is turned on."""
    env = Env(app_engine, tmp_path, lambda: 1.0)
    document_id = env.document()
    env.review.one_person = True
    env.key_all(env.alice)
    assert env.state(document_id)[0] == "in_review"
    env.key_all(env.bob)
    assert env.state(document_id)[0] == "verified"


# ---------------------------------------------------------------- one task at a time


def taken(env: Env, user: UserId) -> list[tuple[str, DocumentId]]:
    """Key everything ``user`` can get, one task at a time: each field and its document."""
    done = []
    while tasks := env.review.next_tasks(env.tenant, user, "key"):
        task = tasks[0]
        done.append((task.field_name, task.document_id))
        value = Submission(value=good(FORM.field(task.field_name)))
        env.review.submit(env.tenant, user, task.task_id, value)
    return done


# ---------------------------------------------------------------- one form at a time (ADR 0048)

IN_ORDER = [f.name for f in FORM.fields]


def two_forms(env: Env) -> tuple[DocumentId, DocumentId]:
    """An older and a newer one."""
    first = env.document()
    env.clock.advance(timedelta(seconds=1))
    return first, env.document()


def test_a_person_keys_one_form_at_a_time_in_form_order(env: Env) -> None:
    first, second = two_forms(env)
    twice = [n for n, f in env.fields(first).items() if f.keys_needed == 2]
    assert taken(env, env.alice) == [(n, d) for d in (first, second) for n in IN_ORDER]
    # The second person gets only the fields two people key, again form by form.
    assert taken(env, env.bob) == [(n, d) for d in (first, second) for n in IN_ORDER if n in twice]


def test_two_people_never_share_a_role_on_a_form(env: Env) -> None:
    first, second = two_forms(env)

    def work(user: UserId) -> set[tuple[DocumentId, int]]:
        ids = [t.task_id for t in env.review.next_tasks(env.tenant, user, "key")]
        with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
            t = review_tasks
            rows = conn.execute(select(t.c.document_id, t.c.slot).where(t.c.id.in_(ids)))
            return {(r.document_id, r.slot) for r in rows}

    assert work(env.alice) == {(first, 1)}
    assert work(env.bob) == {(first, 2)}
    assert work(env.carol) == {(second, 1)}
    env.clock.advance(timedelta(minutes=11))  # all three went home
    dave = UserId.new()
    assert work(dave) == {(first, 1)}


def test_a_person_comes_back_to_the_form_they_started(env: Env) -> None:
    _, second = two_forms(env)
    env.review.next_tasks(env.tenant, env.alice, "key")  # holds the first form
    task = env.review.next_tasks(env.tenant, env.bob, "key")[0]  # its second key
    env.clock.advance(timedelta(minutes=11))
    env.review.next_tasks(env.tenant, env.alice, "key")
    env.review.next_tasks(env.tenant, env.bob, "key")
    (task, *_) = env.review.next_tasks(env.tenant, env.carol, "key")
    assert task.document_id == second
    value = Submission(value=good(FORM.field(task.field_name)))
    env.review.submit(env.tenant, env.carol, task.task_id, value)
    env.clock.advance(timedelta(minutes=30))  # every lease ran out, the first form is free too
    (task, *_) = env.review.next_tasks(env.tenant, env.carol, "key")
    assert (task.document_id, task.field_name) == (second, IN_ORDER[1])


@pytest.mark.parametrize("one_person", [False, True])
def test_a_higher_priority_goes_before_a_form_they_started(
    app_engine: Engine, tmp_path: Path, one_person: bool
) -> None:
    env = Env(app_engine, tmp_path, lambda: 1.0, one_person=one_person)
    older, started = two_forms(env)
    env.clock.advance(timedelta(seconds=1))
    urgent = env.document()

    def prioritize(document_id: DocumentId, priority: int) -> None:
        t = review_tasks
        with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
            conn.execute(update(t).where(t.c.document_id == document_id).values(priority=priority))

    def comes_back_to() -> DocumentId:
        env.clock.advance(timedelta(minutes=11))  # every lease ran out
        return env.review.next_tasks(env.tenant, env.alice, "key")[0].document_id

    prioritize(started, 1)
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    assert task.document_id == started
    value = Submission(value=good(FORM.field(task.field_name)))
    env.review.submit(env.tenant, env.alice, task.task_id, value)
    prioritize(started, 0)
    assert comes_back_to() == started  # before the older form, at the same priority
    prioritize(urgent, 5)
    assert env.review.next_tasks(env.tenant, env.alice, "key")[0].document_id == started  # held
    assert comes_back_to() == urgent
    prioritize(started, 5)
    assert comes_back_to() == started
    assert older != started


def test_people_starting_together_get_different_work(env: Env) -> None:
    for _ in range(4):
        env.document()
    people = [UserId.new() for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda u: env.review.next_tasks(env.tenant, u, "key"), people))
    ids = [t.task_id for tasks in got for t in tasks]
    assert len(ids) == len(set(ids)) == 24
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        t = review_tasks
        roles = conn.execute(
            select(t.c.document_id, t.c.slot, func.count(t.c.holder.distinct()))
            .where(t.c.id.in_(ids))
            .group_by(t.c.document_id, t.c.slot)
        ).all()
    assert [r[2] for r in roles] == [1] * 8


# ---------------------------------------------------------------- crops and flags


def test_only_the_holder_sees_the_crop(env: Env, migrated: PgDatabase) -> None:
    env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    assert env.review.crop(env.tenant, env.alice, task.task_id) == PNG
    with pytest.raises(ReviewError) as caught:
        env.review.crop(env.tenant, env.bob, task.task_id)
    assert caught.value.code == "task_not_held"
    with pytest.raises(ReviewError) as missing:
        env.review.crop(TenantId.new(), env.alice, task.task_id)
    assert missing.value.status == 404
    assert env.events(migrated).count("review.crop_viewed") == 1


def test_wrong_crop_sends_the_document_to_supervisors(env: Env, migrated: PgDatabase) -> None:
    document_id = env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    env.review.wrong_crop(env.tenant, env.alice, task.task_id)
    assert env.state(document_id) == ("in_review", "exception", "wrong_crop")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        states = set(
            conn.execute(
                select(review_tasks.c.state).where(review_tasks.c.document_id == document_id)
            ).scalars()
        )
    assert states == {"cancelled"}
    assert env.review.next_tasks(env.tenant, env.bob, "key") == []
    assert "review.document_flagged" in env.events(migrated)


def test_handling_time_is_recorded(env: Env) -> None:
    env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    env.review.crop(env.tenant, env.alice, task.task_id)
    env.clock.advance(timedelta(seconds=4))
    field = FORM.field(task.field_name)
    env.review.submit(
        env.tenant, env.alice, task.task_id, Submission(value=good(field), duration_ms=3200)
    )
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        row = conn.execute(
            select(
                review_actions.c.duration_ms, review_actions.c.served_at, review_actions.c.at
            ).where(review_actions.c.task_id == task.task_id)
        ).one()
    assert row.duration_ms == 3200
    assert row.at - row.served_at == timedelta(seconds=4)


def test_other_tenants_see_no_work(env: Env) -> None:
    env.document()
    assert env.review.next_tasks(TenantId.new(), env.alice, "key") == []
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    with pytest.raises(ReviewError) as caught:
        env.review.submit(TenantId.new(), env.alice, task.task_id, Submission(value="x"))
    assert caught.value.status == 404


def test_today_is_not_the_future(env: Env) -> None:
    assert date(2026, 11, 28) == env.clock.now().date()
    document_id = env.document()

    def today(field: FieldDef) -> Submission:
        if field.name == "application_date":
            return Submission(value="28/11/2026")
        return Submission(value=good(field))

    env.key_all(env.alice, today)
    env.key_all(env.bob, today)
    assert env.fields(document_id)["application_date"].warnings == []


# ---------------------------------------------------------------- identity cards

CARD: dict[str, tuple[str, ...]] = {
    "applicant_name": ("MD. RAHIM",),
    "nid_number": ("1990123456789", "19901990123456789"),
    "date_of_birth": ("06031990",),  # the form says the 5th
}


def attach_card(env: Env, document_id: DocumentId) -> None:
    key = ObjectKey.of("documents", document_id, "cards", "strip.png")
    env.store.put(env.tenant, key, PNG + b" card", content_type="image/png")
    rows: list[dict[str, Any]] = [
        {
            "field_name": name,
            "state": "read",
            "source": "print",
            "page_id": PageId.new(env.clock),
            "crop_key": key.value,
            "reading": env.cipher.seal(
                env.tenant,
                f"pipeline_card_values.reading:{document_id}:{name}",
                json.dumps(values).encode(),
            ),
        }
        for name, values in CARD.items()
    ]
    empty = {"source": None, "page_id": None, "crop_key": None, "reading": None}
    rows += [{"field_name": "nominee_name", "state": "unmatched", **empty}]
    common = {"tenant_id": env.tenant, "document_id": document_id, "created_at": env.clock.now()}
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(insert(pipeline_card_values), [{**common, **r} for r in rows])


def slots(env: Env, document_id: DocumentId, name: str) -> dict[int, tuple[UserId, TaskId]]:
    """Leases both keys of a field to two people; by slot."""
    found = {}
    for user in (env.alice, env.bob):
        with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
            task = conn.execute(
                select(review_tasks.c.id, review_tasks.c.slot)
                .where(review_tasks.c.document_id == document_id, review_tasks.c.state == "open")
                .where(review_tasks.c.field_name == name)
                .order_by(review_tasks.c.slot)
                .limit(1)
            ).one()
            conn.execute(
                review_tasks.update()
                .where(review_tasks.c.id == task.id)
                .values(
                    state="leased",
                    holder=user,
                    leased_at=env.clock.now(),
                    lease_expires_at=env.clock.now() + timedelta(minutes=10),
                )
            )
        found[task.slot] = (user, task.id)
    return found


def refusal(env: Env, user: UserId, task: TaskId, value: str, *confirmed: str) -> tuple[str, ...]:
    try:
        env.review.submit(
            env.tenant, user, task, Submission(value=value, confirmed_warnings=confirmed)
        )
    except ReviewError as exc:
        return exc.details
    return ()


def test_the_card_goes_before_the_handwriting(env: Env, migrated: PgDatabase) -> None:
    document_id = env.document({"nid_number": "1990123456780", "date_of_birth": "05031990"})
    attach_card(env, document_id)
    keys = slots(env, document_id, "nid_number")
    (first, first_task), (second, second_task) = keys[1], keys[2]
    shown = env.review.task(env.tenant, first, first_task)
    assert shown.proposal == "1990123456789"
    assert shown.card is not None
    assert (shown.card.state.value, shown.card.offered, shown.card.image) == ("read", True, True)
    assert env.review.card_strip(env.tenant, first, first_task) == PNG + b" card"
    with migrated.admin.begin() as conn:
        viewed = conn.execute(
            text(
                "SELECT count(*) FROM core_audit_events WHERE tenant_id = :t"
                " AND reason = 'identity_card'"
            ),
            {"t": env.tenant.uuid},
        ).scalar_one()
    assert viewed == 1
    # The other key is blind: no value, no note, no picture.
    blind = env.review.task(env.tenant, second, second_task)
    assert (blind.proposal, blind.card) == (None, None)
    with pytest.raises(ReviewError) as refused:
        env.review.card_strip(env.tenant, second, second_task)
    assert (refused.value.status, refused.value.code) == (404, "not_found")


def test_a_difference_from_the_card_shows_only_after_typing(env: Env) -> None:
    document_id = env.document()
    attach_card(env, document_id)
    for user, task in slots(env, document_id, "date_of_birth").values():
        assert refusal(env, user, task, "05/03/1990") == ("card_differs",)
        assert refusal(env, user, task, "05/03/1990", "card_differs") == ()
    # What people confirm on the form wins; the difference stays with the value.
    assert env.fields(document_id)["date_of_birth"].warnings == ["card_differs"]
    for user, task in slots(env, document_id, "nid_number").values():
        assert refusal(env, user, task, "19901990123456789") == ()  # with the birth year in front


def test_names_differ_only_by_their_letters(env: Env) -> None:
    document_id = env.document()
    attach_card(env, document_id)
    task = None
    while task is None:
        for leased in env.review.next_tasks(env.tenant, env.alice, "key"):
            if leased.field_name == "applicant_name":
                task = leased
            else:
                env.review.skip(env.tenant, env.alice, leased.task_id)
    assert env.review.task(env.tenant, env.alice, task.task_id).proposal == "MD. RAHIM"
    assert refusal(env, env.alice, task.task_id, "MD RAHIMA") == ("card_differs",)
    assert refusal(env, env.alice, task.task_id, "MD RAHIM") == ()


def test_an_unmatched_card_says_so_and_offers_nothing(env: Env) -> None:
    document_id = env.document()
    attach_card(env, document_id)
    user, task = slots(env, document_id, "nominee_name")[1]
    detail = env.review.task(env.tenant, user, task)
    assert detail.proposal is None
    assert detail.card is not None
    assert (detail.card.state.value, detail.card.image) == ("unmatched", False)
    assert refusal(env, user, task, "ANYONE") == ()


# ---------------------------------------------------------------- machine readings

READINGS: dict[str, str | bool | None] = {
    "nid_number": "1990123456789",  # right
    "date_of_birth": "05031998",  # wrong year
    "mobile_number": "O17",  # a letter: the input would refuse it
    "applicant_name": None,  # nothing read
    "gender": "male",
}


def test_one_key_of_two_sees_the_reading(env: Env, migrated: PgDatabase) -> None:
    document_id = env.document(READINGS)
    first = env.proposals(env.alice)
    second = env.proposals(env.bob, nid_number="1990123456780")
    assert set(second) == DOUBLE
    shown = {"nid_number": "1990123456789", "date_of_birth": "05031998", "gender": "male"}
    for name, value in first.items():
        seen = [v for v in (value, second.get(name)) if v is not None]
        assert seen == ([shown[name]] if name in shown else []), name
    assert env.proposals(env.carol, "adjudicate") == {"nid_number": None}
    fields = env.fields(document_id)
    assert {n: f.proposal for n, f in fields.items() if f.proposal} == {
        "nid_number": "right",
        "date_of_birth": "wrong",
        "gender": "right",
    }
    # The audit log says of each, without the value, whether the person kept the reading.
    nid_kept = first["nid_number"] is not None  # else bob, who keyed it wrongly, saw it
    with migrated.admin.begin() as conn:
        reasons = conn.execute(
            text(
                "SELECT reason, count(*) FROM core_audit_events WHERE tenant_id = :t"
                " AND event_type = 'review.field_keyed' AND reason IS NOT NULL GROUP BY reason"
            ),
            {"t": env.tenant.uuid},
        ).all()
    assert {r[0]: r[1] for r in reasons} == {
        "proposal_confirmed": 1 + nid_kept,
        "proposal_corrected": 2 - nid_kept,
    }


def test_a_reading_is_never_final_by_itself(env: Env) -> None:
    document_id = env.document(READINGS)
    for task in env.review.next_tasks(env.tenant, env.alice, "key"):
        env.review.task(env.tenant, env.alice, task.task_id)  # looking is not confirming
    assert env.finals(document_id) == {}


def test_an_undo_corrects_the_reading(env: Env) -> None:
    document_id = env.document({f.name: good(f) for f in FORM.fields})
    single = None
    while single is None:
        for task in env.review.next_tasks(env.tenant, env.alice, "key"):
            if task.field_name == "gender":
                single = task
                break
            value = Submission(value=good(FORM.field(task.field_name)))
            env.review.submit(env.tenant, env.alice, task.task_id, value, "key")
    field = FORM.field(single.field_name)
    env.review.submit(env.tenant, env.alice, single.task_id, Submission(value=good(field)), "key")
    assert env.fields(document_id)[field.name].proposal == "right"
    env.review.correct(env.tenant, env.alice, single.task_id, Submission(value="female"))
    assert env.fields(document_id)[field.name].proposal == "wrong"
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        used = conn.execute(
            select(review_actions.c.proposal)
            .where(review_actions.c.task_id == single.task_id)
            .order_by(review_actions.c.id)
        )
        assert used.scalars().all() == ["confirmed", "corrected"]


def test_the_report_counts_per_type_and_critical_field(env: Env) -> None:
    document_id = env.document(READINGS)
    env.proposals(env.alice)
    env.proposals(env.bob)
    assert env.state(document_id)[0] == "verified"
    report = proposal_report(env.engine, env.tenant, Fixed(FORM))
    by_type = {a.group: a for a in report.by_type}
    assert sum(a.fields for a in report.by_type) == len(FORM.fields)
    assert sum(a.read for a in report.by_type) == 3
    assert (by_type["date"].read, by_type["date"].right) == (1, 0)
    form = f"{FORM.form_id}@{FORM.version}"
    critical = {a.group.removeprefix(f"{form} "): (a.read, a.right) for a in report.critical}
    assert set(critical) == {f.name for f in FORM.fields if f.criticality.value == "critical"}
    assert (critical["nid_number"], critical["date_of_birth"]) == ((1, 1), (1, 0))
    assert sum(h.keys for h in report.handling if h.shown) == 3
    assert sum(h.keys for h in report.handling) == len(FORM.fields) + len(DOUBLE)
    assert {h.median_ms for h in report.handling} == {1000}
    page = render_proposals(report)
    assert "| date | 4 | 1 | 0 | 0.0% (0.0% to 79.3%) |" in page
    assert "1990" not in page  # no values
    other = proposal_report(env.engine, env.tenant, Fixed(FORM), "other@1.0.0")
    assert (other.by_type, other.handling) == ((), ())


def test_the_report_command(
    env: Env,
    migrated: PgDatabase,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    kek = tmp_path / "kek"
    kek.write_bytes(base64.b64encode(os.urandom(32)))
    kek.chmod(0o600)
    settings = Settings(
        environment=Environment.TEST,
        database=migrated.settings,
        storage=StorageSettings(filesystem_root=tmp_path / "objects"),
        keys=KeySettings(kek_file=kek),
    )
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "configure_logging", lambda **_: None)
    env.document(READINGS)
    env.proposals(env.alice)
    # This tenant's registry does not hold the form: its fields are counted, not dropped.
    assert cli.main(["proposals", "--tenant", str(env.tenant)]) == 0
    out = capsys.readouterr().out
    assert "| unknown | " in out
    assert "| radio_group | the machine's reading | 1 | 1.0 s | 1.0 s |" in out
