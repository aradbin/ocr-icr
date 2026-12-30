"""Document mode, masking and reveal, and the 30-second undo on PostgreSQL (ADR 0030, 16c)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, text

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TenantId, UploadId, UserId
from ocricr.core.permissions import Role
from ocricr.core.storage import ObjectKey
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.tables import pipeline_field_crops, pipeline_pages
from ocricr.review.api import Submission
from ocricr.review.tables import review_actions

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_review import FORM, GOOD, good
from .test_review_api import Api

MODULE = "db/test_document_mode.py"
SENIOR, BOSS = Role.SENIOR_VERIFIER, Role.SUPERVISOR
PAGE_PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic page"
HOMOGRAPHY = (11.8, 0.0, 4.0, 0.0, 11.8, 6.0, 0.0, 0.0, 1.0)


@pytest.fixture
def api(app_engine: Engine, tmp_path: Path) -> Api:
    return Api(app_engine, tmp_path)


def events(db: PgDatabase, tenant: TenantId) -> list[tuple[str, str | None]]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT event_type, reason FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"
            ),
            {"t": tenant.uuid},
        )
        return [(r[0], r[1]) for r in rows]


def verified(api: Api) -> DocumentId:
    document_id = api.env.document()
    api.env.key_all(api.env.alice)
    api.env.key_all(api.env.bob)
    assert api.env.state(document_id)[0] == "verified"
    return document_id


def with_page(api: Api, document_id: DocumentId) -> None:
    """Give the test document its page-1 record (``Env.document`` creates crops only)."""
    env = api.env
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        page_id = (
            conn.execute(
                select(pipeline_field_crops.c.page_id).where(
                    pipeline_field_crops.c.document_id == document_id
                )
            )
            .scalars()
            .first()
        )
    key = ObjectKey.of("uploads", "u", "pages", f"{page_id}.png")
    env.store.put(env.tenant, key, PAGE_PNG, content_type="image/png")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(
            insert(pipeline_pages).values(
                id=page_id,
                tenant_id=env.tenant,
                upload_id=UploadId.new(env.clock),
                source_index=0,
                image_key=key.value,
                normalized_key=key.value,
                sha256="0" * 64,
                width=2480,
                height=3508,
                mode="L",
                source_bits=8,
                created_at=env.clock.now(),
                document_id=document_id,
                role="form_page",
                status="registered",
                form_id=FORM.form_id,
                form_version=FORM.version,
                form_page=1,
                homography=list(HOMOGRAPHY),
                alignment_method="markers",
            )
        )


# ---------------------------------------------------------------- document mode


def test_supervisors_see_the_document_masked(api: Api, migrated: PgDatabase) -> None:
    document_id = verified(api)
    supervisor = api.as_(UserId.new(), BOSS)
    doc = supervisor.get(f"/api/v1/supervision/documents/{document_id}").json()
    fields = {f["name"]: f for f in doc["fields"]}
    assert [f["name"] for f in doc["fields"]] == [f.name for f in FORM.fields]  # form order
    assert (doc["state"], doc["review_status"]) == ("verified", "done")
    nid = fields["nid_number"]
    assert (nid["value"], nid["masked"], nid["produced_by"]) == ("••••••••••789", True, "agreement")
    assert fields["mobile_number"]["value"] == "••••••••678"
    assert (fields["applicant_name"]["value"], fields["applicant_name"]["masked"]) == (
        "RAHIM",
        False,
    )
    assert fields["service_sms_alerts"]["value"] is True
    assert fields["date_of_birth"]["value"] == "05031990"
    assert fields["nid_number"]["region"] == [
        FORM.field("nid_number").region.x,
        FORM.field("nid_number").region.y,
        FORM.field("nid_number").region.width,
        FORM.field("nid_number").region.height,
    ]
    assert str(GOOD["nid_number"]) not in str(doc)
    assert ("review.document_viewed", None) in events(migrated, api.env.tenant)
    operator = api.as_(api.env.alice, Role.OPERATOR)
    assert operator.get(f"/api/v1/supervision/documents/{document_id}").status_code == 403


def test_reveal_shows_one_value_and_is_audited(api: Api, migrated: PgDatabase) -> None:
    document_id = verified(api)
    url = f"/api/v1/supervision/documents/{document_id}/reveal"
    supervisor = api.as_(UserId.new(), BOSS)
    assert supervisor.post(url, json={"field": "nid_number"}).json() == {
        "value": GOOD["nid_number"]
    }
    assert ("review.value_revealed", "nid_number") in events(migrated, api.env.tenant)
    unknown = supervisor.post(url, json={"field": "no_such_field"})
    assert (unknown.status_code, unknown.json()["code"]) == (404, "not_found")


def test_a_value_not_final_cannot_be_revealed(api: Api) -> None:
    document_id = api.env.document()
    response = api.as_(UserId.new(), BOSS).post(
        f"/api/v1/supervision/documents/{document_id}/reveal", json={"field": "nid_number"}
    )
    assert (response.status_code, response.json()["code"]) == (409, "not_final")
    doc = api.as_(UserId.new(), BOSS).get(f"/api/v1/supervision/documents/{document_id}").json()
    assert all(f["value"] is None for f in doc["fields"])  # blind until final


def adjudicating(api: Api) -> tuple[DocumentId, Any]:
    document_id = api.env.document()
    api.env.key_all(api.env.alice)
    api.env.key_all(
        api.env.bob,
        lambda f: Submission(value="1990123456780" if f.name == "nid_number" else good(f)),
    )
    (task,) = api.next(api.env.carol, SENIOR, "adjudications")
    return document_id, task


def test_an_adjudicator_gets_document_mode_for_their_task(api: Api, migrated: PgDatabase) -> None:
    document_id, task = adjudicating(api)
    with_page(api, document_id)
    senior = api.as_(api.env.carol, SENIOR)
    doc = senior.get(f"/api/v1/review/tasks/{task['id']}/document").json()
    assert doc["id"] == str(document_id)
    fields = {f["name"]: f for f in doc["fields"]}
    assert fields["nid_number"]["state"] == "needs_review"
    assert fields["nid_number"]["value"] is None
    assert fields["mobile_number"]["value"] == "••••••••678"
    (page_out,) = doc["pages"]
    assert (page_out["form_page"], page_out["homography"]) == (1, list(HOMOGRAPHY))
    page = senior.get(f"/api/v1/review/tasks/{task['id']}/page")
    assert (page.status_code, page.content) == (200, PAGE_PNG)
    assert [e for e, _ in events(migrated, api.env.tenant)].count("supervision.page_viewed") == 1
    # someone else, or a key task, gets nothing
    other = api.as_(UserId.new(), SENIOR).get(f"/api/v1/review/tasks/{task['id']}/document")
    assert (other.status_code, other.json()["code"]) == (409, "task_not_held")
    operator = api.as_(api.env.alice, Role.OPERATOR).get(
        f"/api/v1/review/tasks/{task['id']}/document"
    )
    assert operator.status_code == 403


# ---------------------------------------------------------------- undo


def first_task(api: Api, user: UserId, field: str) -> Any:
    """Key ``user``'s tasks until the one for ``field`` comes up; return it unsubmitted."""
    env = api.env
    while True:
        tasks = env.review.next_tasks(env.tenant, user, "key")
        wanted = next((t for t in tasks if t.field_name == field), None)
        if wanted is not None:
            return wanted
        for t in tasks:
            env.review.submit(
                env.tenant, user, t.task_id, Submission(value=good(FORM.field(t.field_name)))
            )


def test_a_single_key_is_corrected_within_the_window(api: Api, migrated: PgDatabase) -> None:
    env = api.env
    document_id = env.document()
    task = first_task(api, env.alice, "applicant_name")
    env.review.submit(env.tenant, env.alice, task.task_id, Submission(value="RAHIM"))
    env.clock.advance(timedelta(seconds=20))
    url = f"/api/v1/review/tasks/{task.task_id}/correct"
    corrected = api.as_(env.alice).post(url, json={"value": "KARIM"})
    assert corrected.json()["field_state"] == "final"
    assert env.finals(document_id)["applicant_name"][0] == "KARIM"
    assert env.fields(document_id)["applicant_name"].produced_by == str(env.alice)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        history = (
            conn.execute(
                select(review_actions.c.action)
                .where(review_actions.c.task_id == task.task_id)
                .order_by(review_actions.c.id)
            )
            .scalars()
            .all()
        )
    assert history == ["key", "correct"]  # nothing is overwritten in the history
    assert ("review.field_corrected", None) in events(migrated, env.tenant)
    env.clock.advance(timedelta(seconds=11))
    late = api.as_(env.alice).post(url, json={"value": "RAHIM"})
    assert (late.status_code, late.json()["code"]) == (409, "undo_window_passed")


def test_only_your_own_key_and_never_a_required_mark(api: Api) -> None:
    env = api.env
    env.document()
    task = first_task(api, env.alice, "applicant_name")
    env.review.submit(env.tenant, env.alice, task.task_id, Submission(value="RAHIM"))
    url = f"/api/v1/review/tasks/{task.task_id}/correct"
    other = api.as_(env.bob).post(url, json={"value": "KARIM"})
    assert (other.status_code, other.json()["code"]) == (409, "correction_not_allowed")
    marked = api.as_(env.alice).post(url, json={"mark": "illegible"})
    assert (marked.status_code, marked.json()["code"]) == (409, "correction_not_allowed")
    bad = api.as_(env.alice).post(url, json={"value": "KARIM 2"})
    assert (bad.status_code, bad.json()["code"]) == (422, "charset")


def test_a_blind_key_is_corrected_until_the_other_key_arrives(api: Api) -> None:
    env = api.env
    document_id = env.document()
    task = first_task(api, env.alice, "nid_number")
    env.review.submit(env.tenant, env.alice, task.task_id, Submission(value="1990123456780"))
    fixed = api.as_(env.alice).post(
        f"/api/v1/review/tasks/{task.task_id}/correct", json={"value": "1990123456789"}
    )
    assert fixed.json()["field_state"] == "reviewed"
    second = first_task(api, env.bob, "nid_number")
    env.review.submit(env.tenant, env.bob, second.task_id, Submission(value="1990123456789"))
    nid = env.fields(document_id)["nid_number"]
    assert (nid.state, nid.produced_by) == ("final", "agreement")  # the correction was compared
    late = api.as_(env.alice).post(
        f"/api/v1/review/tasks/{task.task_id}/correct", json={"value": "1990123456780"}
    )
    assert (late.status_code, late.json()["code"]) == (409, "too_late")


# ---------------------------------------------------------------- tenants


# ---------------------------------------------------------------- the form around a key (ADR 0048)


def test_keyers_see_the_form_around_their_task(api: Api, migrated: PgDatabase) -> None:
    document_id = api.env.document({"applicant_name": "READING"})
    with_page(api, document_id)
    task = api.next(api.env.alice)[0]
    alice = api.as_(api.env.alice)
    form = alice.get(f"/api/v1/review/tasks/{task['id']}/form").json()
    assert (form["document_id"], form["number"], form["second"]) == (str(document_id), 1, False)
    assert [f["name"] for f in form["fields"]] == [f.name for f in FORM.fields]
    assert {f["state"] for f in form["fields"]} == {"open"}
    assert form["pages"] == [
        {"number": 1, "width_px": 2480, "height_px": 3508, "homography": list(HOMOGRAPHY)}
    ]
    page = alice.get(f"/api/v1/review/tasks/{task['id']}/form/pages/1")
    assert (page.status_code, page.content) == (200, PAGE_PNG)
    assert page.headers["cache-control"] == "no-store"
    seen = [e for e, _ in events(migrated, api.env.tenant)]
    assert seen.count("review.document_viewed") == 1
    assert seen.count("supervision.page_viewed") == 1
    missing = alice.get(f"/api/v1/review/tasks/{task['id']}/form/pages/2")
    assert (missing.status_code, missing.json()["code"]) == (404, "not_found")


def test_the_second_keyer_learns_nothing_of_the_first(api: Api) -> None:
    document_id = api.env.document({"nid_number": "1990123456789"})
    with_page(api, document_id)
    api.key_all(api.env.alice)
    task = api.next(api.env.bob)[0]
    response = api.as_(api.env.bob).get(f"/api/v1/review/tasks/{task['id']}/form")
    form = response.json()
    assert form["second"] is True
    assert len(form["fields"]) == 11
    assert set(form["fields"][0]) == {"name", "label", "label_bn", "page", "region", "state"}
    assert {f["state"] for f in form["fields"]} == {"open"}  # his own work, not hers
    for typed in (GOOD["nid_number"], "RAHIM", "05031990"):
        assert str(typed) not in response.text


def test_the_form_is_only_for_the_holder_of_a_live_key_task(api: Api) -> None:
    document_id = api.env.document()
    with_page(api, document_id)
    task = api.next(api.env.alice)[0]
    urls = [f"/api/v1/review/tasks/{task['id']}/form{rest}" for rest in ("", "/pages/1")]

    def refused(user: UserId, role: Role, status: int, code: str) -> None:
        for url in urls:
            response = api.as_(user, role).get(url)
            assert (response.status_code, response.json()["code"]) == (status, code)

    refused(api.env.bob, Role.OPERATOR, 409, "task_not_held")
    refused(api.env.alice, Role.SUPERVISOR, 403, "forbidden")
    api.env.clock.advance(timedelta(minutes=11))
    refused(api.env.alice, Role.OPERATOR, 409, "lease_expired")


def test_the_form_says_what_is_done_and_skipped(api: Api) -> None:
    with_page(api, api.env.document())
    first, second, third = api.next(api.env.alice)
    alice = api.as_(api.env.alice)
    alice.post(f"/api/v1/review/tasks/{first['id']}", json={"mark": "illegible"})
    alice.post(f"/api/v1/review/tasks/{second['id']}/skip")
    form = alice.get(f"/api/v1/review/tasks/{third['id']}/form").json()
    assert [f["state"] for f in form["fields"][:3]] == ["done", "skipped", "open"]


def test_another_tenant_reaches_nothing(api: Api) -> None:
    document_id, task = adjudicating(api)
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 7
    for method, path in sorted(covered):
        url = path.replace("{document_id}", str(document_id)).replace("{task_id}", task["id"])
        url = url.replace("{number}", "1")
        body = {"field": "nid_number"} if path.endswith("reveal") else {"value": "X"}
        role = BOSS if "/supervision/" in path else SENIOR
        response = api.as_(UserId.new(), role, tenant=TenantId.new()).request(
            method, url, json=body if method == "POST" else None
        )
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
