"""Supervision on PostgreSQL (ADR 0040): queues, exception decisions, reassignment."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, text

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, PageId, TenantId, UploadId, UserId
from ocricr.core.permissions import Role
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FieldDef
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import Channel, Intake, IntakeLimits
from ocricr.pipeline.tables import pipeline_pages
from ocricr.review.api import AGREEMENT, Submission
from ocricr.review.tables import review_fields, review_tasks
from ocricr.validation.api import Mark

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_review import FORM, READINGS, good
from .test_review_api import Api

MODULE = "db/test_supervision.py"
BOSS = Role.SUPERVISOR


@pytest.fixture
def api(app_engine: Engine, tmp_path: Path) -> Api:
    return Api(app_engine, tmp_path)


def illegible_relationship(field: FieldDef) -> Submission:
    if field.name == "nominee_relationship":
        return Submission(mark=Mark.ILLEGIBLE)
    return Submission(value=good(field))


def stuck_on_a_required_mark(api: Api) -> DocumentId:
    """A document in the exception queue: a required field both keyers marked illegible."""
    document_id = api.env.document()
    api.env.key_all(api.env.alice, illegible_relationship)
    api.env.key_all(api.env.bob, illegible_relationship)
    assert api.env.state(document_id)[1:] == ("exception", "required_field_illegible")
    return document_id


def decide(api: Api, document_id: DocumentId | str, **body: Any) -> Any:
    supervisor = UserId.new()
    return api.as_(supervisor, BOSS).post(
        f"/api/v1/supervision/documents/{document_id}/decision", json=body
    )


def events(db: PgDatabase, tenant: TenantId) -> list[str]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text("SELECT event_type FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
            {"t": tenant.uuid},
        )
        return [r[0] for r in rows]


# ---------------------------------------------------------------- overview and queues


def test_overview_counts_queues(api: Api) -> None:
    api.env.document()
    api.env.review.next_tasks(api.env.tenant, api.env.alice, "key")
    view = api.as_(UserId.new(), BOSS).get("/api/v1/supervision/overview").json()
    tasks = {(t["queue"], t["state"]): t["count"] for t in view["tasks"]}
    assert tasks == {("key", "leased"): 3, ("key", "open"): len(FORM.fields) + 11 - 3}
    assert {(d["state"], d["reason"]) for d in view["documents"]} == {("in_review", None)}
    assert view["classification"]["count"] == 0
    assert (
        api.as_(api.env.alice, Role.OPERATOR).get("/api/v1/supervision/overview").status_code == 403
    )


def test_how_well_the_computer_read(api: Api) -> None:
    def read(days: int = 1) -> Any:
        url = "/api/v1/supervision/reading"
        return api.as_(UserId.new(), BOSS).get(url, params={"days": days}).json()

    api.env.document(READINGS)
    assert read() == {"documents": 0, "types": [], "critical": []}  # finished forms only
    api.env.proposals(api.env.alice)
    api.env.proposals(api.env.bob)
    view = read()
    assert view["documents"] == 1
    types = {t["type"]: t for t in view["types"]}
    assert sum(t["fields"] for t in view["types"]) == len(FORM.fields)
    assert (types["date"]["right"], types["date"]["wrong"], types["date"]["unread"]) == (0, 1, 3)
    critical = {c["label"]: c for c in view["critical"]}
    assert list(critical) == [f.label.en for f in FORM.fields if f.criticality.value == "critical"]
    assert critical[FORM.field("nid_number").label.en]["right"] == 1
    assert "1990" not in str(view)  # no values

    api.env.clock.advance(timedelta(days=2))
    assert (read()["documents"], read(7)["documents"]) == (0, 1)
    url = "/api/v1/supervision/reading"
    assert api.as_(UserId.new(), BOSS).get(url, params={"days": 8}).status_code == 422
    assert api.as_(api.env.alice, Role.OPERATOR).get(url).status_code == 403
    api.people.who = (TenantId.new(), UserId.new(), BOSS, 1)
    assert api.client.get(url).json()["documents"] == 0


def test_review_exceptions_are_listed_with_their_reason(api: Api) -> None:
    first = stuck_on_a_required_mark(api)
    api.env.clock.advance(timedelta(minutes=1))  # oldest first
    second = stuck_on_a_required_mark(api)
    supervisor = api.as_(UserId.new(), BOSS)
    page = supervisor.get("/api/v1/supervision/exceptions", params={"limit": 1}).json()
    assert [(i["id"], i["reason"]) for i in page["items"]] == [
        (str(first), "required_field_illegible")
    ]
    rest = supervisor.get(
        "/api/v1/supervision/exceptions", params={"limit": 1, "cursor": page["next_cursor"]}
    ).json()
    assert [i["id"] for i in rest["items"]] == [str(second)]
    assert rest["next_cursor"] is None
    overview = supervisor.get("/api/v1/supervision/overview").json()
    assert overview["review_exceptions"][0]["count"] == 2


# ---------------------------------------------------------------- decisions


def test_rekey_gives_the_field_to_new_people(api: Api, migrated: PgDatabase) -> None:
    document_id = stuck_on_a_required_mark(api)
    decided = decide(api, document_id, decision="rekey")
    assert decided.json() == {"status": "in_review"}
    field = api.env.fields(document_id)["nominee_relationship"]
    assert (field.state, field.round, field.final_mark) == ("needs_review", 2, None)
    env = api.env
    assert env.review.next_tasks(env.tenant, env.alice, "key") == []  # keyed it before
    assert env.review.next_tasks(env.tenant, env.bob, "key") == []
    dave = UserId.new()
    assert env.key_all(env.carol) == 1
    assert env.key_all(dave) == 1
    assert env.state(document_id) == ("verified", "done", None)
    final = env.fields(document_id)["nominee_relationship"]
    assert (final.state, final.produced_by, final.round) == ("final", AGREEMENT, 2)
    assert (
        env.finals(document_id)["nominee_relationship"][1]
        == str(good(FORM.field("nominee_relationship"))).upper()
    )
    assert "supervision.exception_decided" in events(migrated, env.tenant)


def test_accept_keeps_the_mark_and_verifies(api: Api) -> None:
    document_id = stuck_on_a_required_mark(api)
    supervisor = UserId.new()
    response = api.as_(supervisor, BOSS).post(
        f"/api/v1/supervision/documents/{document_id}/decision", json={"decision": "accept"}
    )
    assert response.json() == {"status": "done"}
    assert api.env.state(document_id) == ("verified", "done", None)
    field = api.env.fields(document_id)["nominee_relationship"]
    assert (field.state, field.final_mark, field.produced_by) == (
        "final",
        "illegible",
        str(supervisor),
    )


def test_reject_needs_a_reason_and_ends_the_document(api: Api) -> None:
    document_id = stuck_on_a_required_mark(api)
    missing = decide(api, document_id, decision="reject")
    assert (missing.status_code, missing.json()["code"]) == (422, "reject_reason_required")
    stray = decide(api, document_id, decision="accept", reason="other")
    assert (stray.status_code, stray.json()["code"]) == (422, "reason_unexpected")
    assert decide(api, document_id, decision="reject", reason="incomplete").json() == {
        "status": "rejected"
    }
    assert api.env.state(document_id) == ("rejected", "rejected", "rejected_incomplete")
    again = decide(api, document_id, decision="accept")
    assert (again.status_code, again.json()["code"]) == (409, "not_in_exception_queue")


def test_wrong_crop_can_only_be_rejected_for_now(api: Api) -> None:
    document_id = api.env.document()
    (task, *_) = api.env.review.next_tasks(api.env.tenant, api.env.alice, "key")
    api.env.review.wrong_crop(api.env.tenant, api.env.alice, task.task_id)
    for decision in ("rekey", "accept"):
        refused = decide(api, document_id, decision=decision)
        assert (refused.status_code, refused.json()["code"]) == (409, "decision_not_available")
    assert decide(api, document_id, decision="reject", reason="unreadable").status_code == 200


def test_a_document_in_review_is_not_an_exception(api: Api) -> None:
    document_id = api.env.document()
    refused = decide(api, document_id, decision="accept")
    assert (refused.status_code, refused.json()["code"]) == (409, "not_in_exception_queue")


def test_documents_the_pipeline_stopped(api: Api) -> None:
    env = api.env
    document_id = DocumentId.new(env.clock)
    actor = SafeStr("test")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, document_id, actor=actor)
        env.lifecycle.transition(conn, document_id, DocumentState.PREPROCESSED, actor=actor)
        env.lifecycle.transition(
            conn, document_id, DocumentState.IN_REVIEW, actor=actor, reason=SafeStr("form_unknown")
        )
    listed = (
        api.as_(UserId.new(), BOSS)
        .get("/api/v1/supervision/exceptions", params={"queue": "documents"})
        .json()
    )
    assert [(i["id"], i["state"], i["reason"]) for i in listed["items"]] == [
        (str(document_id), "in_review", "form_unknown")
    ]
    refused = decide(api, document_id, decision="rekey")
    assert (refused.status_code, refused.json()["code"]) == (409, "decision_not_available")
    assert decide(api, document_id, decision="reject", reason="wrong_form").json() == {
        "status": "rejected"
    }
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        assert env.lifecycle.get(conn, document_id).state is DocumentState.REJECTED


def test_pages_waiting_for_classification_and_refused_uploads(api: Api) -> None:
    env = api.env
    page_id = PageId.new(env.clock)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(
            insert(pipeline_pages).values(
                id=page_id,
                tenant_id=env.tenant,
                upload_id=UploadId.new(env.clock),
                source_index=0,
                image_key="pages/x/0.png",
                sha256="0" * 64,
                width=10,
                height=10,
                mode="L",
                source_bits=8,
                created_at=env.clock.now(),
                status="needs_classification",
                reason="form_ambiguous",
            )
        )
    small = Intake(
        env.engine, env.store, PostgresJobQueue(env.engine, env.clock), env.cipher, env.clock,
        IntakeLimits(max_file_bytes=10),
    )  # fmt: skip
    batch = small.create_batch(env.tenant, Channel.UPLOAD, actor=env.alice)
    refused = small.receive(env.tenant, batch, [b"0123456789ABC"])
    supervisor = api.as_(UserId.new(), BOSS)
    pages = supervisor.get("/api/v1/supervision/exceptions", params={"queue": "classification"})
    assert [(i["id"], i["reason"]) for i in pages.json()["items"]] == [
        (str(page_id), "form_ambiguous")
    ]
    uploads = supervisor.get("/api/v1/supervision/exceptions", params={"queue": "uploads"})
    assert [(i["id"], i["state"], i["reason"]) for i in uploads.json()["items"]] == [
        (str(refused), "rejected", "file_too_large")
    ]
    overview = supervisor.get("/api/v1/supervision/overview").json()
    assert (overview["classification"]["count"], overview["refused_uploads"]["count"]) == (1, 1)


# ---------------------------------------------------------------- reassignment


def test_release_takes_a_task_back(api: Api, migrated: PgDatabase) -> None:
    env = api.env
    env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.alice, "key")
    supervisor = api.as_(UserId.new(), BOSS)
    leases = supervisor.get("/api/v1/supervision/tasks").json()["items"]
    assert {(t["id"], t["holder"]) for t in leases} >= {(str(task.task_id), str(env.alice))}
    released = supervisor.post(f"/api/v1/supervision/tasks/{task.task_id}/release")
    assert released.status_code == 204
    again = supervisor.post(f"/api/v1/supervision/tasks/{task.task_id}/release")
    assert (again.status_code, again.json()["code"]) == (409, "task_not_leased")
    submitted = api.as_(env.alice).post(f"/api/v1/review/tasks/{task.task_id}", json={"value": "X"})
    assert (submitted.status_code, submitted.json()["code"]) == (409, "task_not_held")
    assert "supervision.task_released" in events(migrated, env.tenant)


def test_priority_moves_a_document_ahead(api: Api) -> None:
    env = api.env
    env.document()
    later = env.document()
    changed = api.as_(UserId.new(), BOSS).post(
        f"/api/v1/supervision/documents/{later}/priority", json={"priority": 5}
    )
    assert changed.json() == {"tasks": len(FORM.fields) + 11}
    tasks = env.review.next_tasks(env.tenant, env.alice, "key")
    assert {t.document_id for t in tasks} == {later}
    out_of_range = api.as_(UserId.new(), BOSS).post(
        f"/api/v1/supervision/documents/{later}/priority", json={"priority": 10}
    )
    assert out_of_range.status_code == 422


# ---------------------------------------------------------------- tenants


def test_another_tenant_reaches_nothing(api: Api) -> None:
    env = api.env
    document_id = stuck_on_a_required_mark(api)
    other_doc = env.document()
    (task, *_) = env.review.next_tasks(env.tenant, env.carol, "key")
    other = TenantId.new()
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 3
    client = api.as_(UserId.new(), BOSS, tenant=other)
    for method, path in sorted(covered):
        url = path.replace("{document_id}", str(document_id)).replace(
            "{task_id}", str(task.task_id)
        )
        body = {"decision": "accept"} if path.endswith("decision") else {"priority": 3}
        response = client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert client.get("/api/v1/supervision/exceptions").json()["items"] == []
    assert env.state(document_id)[1] == "exception"
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        priorities = set(
            conn.execute(
                select(review_tasks.c.priority).where(review_tasks.c.document_id == other_doc)
            ).scalars()
        )
        held = conn.execute(
            select(review_tasks.c.state).where(review_tasks.c.id == task.task_id)
        ).scalar_one()
    assert priorities == {0}
    assert held == "leased"
    assert review_fields is not None
