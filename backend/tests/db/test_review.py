"""The review workflow on PostgreSQL (ADR 0030): routing, blind keys, adjudication, leases."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, text

from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import DocumentId, JobId, PageId, TenantId, UserId
from ocricr.core.jobs import JobContext
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FieldDef, FormDefinition, load_form_definition
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.storage import ObjectKey
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import REVIEW_JOB, DocumentLifecycle
from ocricr.pipeline.tables import pipeline_field_crops
from ocricr.review.api import AGREEMENT, ReviewError, ReviewService, RouteHandler, Submission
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
    def __init__(self, engine: Engine, root: Path, draw: Callable[[], float]) -> None:
        self.clock = FakeClock(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))
        self.engine = engine
        self.tenant = TenantId.new()
        keys = DataKeyRing(engine, KekRing(AesKek(os.urandom(32))))
        self.cipher = ValueCipher(keys)
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        self.lifecycle = DocumentLifecycle(PostgresJobQueue(engine, self.clock), self.clock)
        self.audit = AuditLog(self.clock)
        self.router = RouteHandler(engine, self.lifecycle, self.clock, Fixed(FORM), draw)
        self.review = ReviewService(
            engine, self.store, self.cipher, self.clock, Fixed(FORM), self.audit, self.lifecycle
        )
        self.alice, self.bob, self.carol = UserId.new(), UserId.new(), UserId.new()

    def document(self) -> DocumentId:
        """A document in ``extracted`` with a crop for every field, routed to review."""
        document_id = DocumentId.new(self.clock)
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
    assert task.task_id in {t.task_id for t in env.review.next_tasks(env.tenant, env.bob, "key")}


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
