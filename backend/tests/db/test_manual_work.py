"""Classification, manual alignment, re-cropping and retries on PostgreSQL (ADR 0040, 16b)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, text

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, JobId, PageId, TenantId, UploadId, UserId
from ocricr.core.jobs import JobContext
from ocricr.core.permissions import Role
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.storage import ObjectKey
from ocricr.core.tenancy import tenant_scope
from ocricr.pipeline.api import REVIEW_JOB
from ocricr.pipeline.tables import pipeline_field_crops, pipeline_pages
from ocricr.review.tables import review_fields, review_tasks

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_review import FORM, good
from .test_review_api import Api

MODULE = "db/test_manual_work.py"
BOSS = Role.SUPERVISOR
PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic page"
CORNERS = [[40.0, 60.0], [2420.0, 30.0], [2460.0, 3470.0], [20.0, 3490.0]]


@pytest.fixture
def api(app_engine: Engine, tmp_path: Path) -> Api:
    return Api(app_engine, tmp_path)


def supervisor(api: Api) -> Any:
    return api.as_(UserId.new(), BOSS)


def page(api: Api, **values: Any) -> PageId:
    env = api.env
    page_id = PageId.new(env.clock)
    key = ObjectKey.of("uploads", str(values.get("upload_id", "u")), "pages", f"{page_id}.png")
    env.store.put(env.tenant, key, PNG, content_type="image/png")
    row = {
        "id": page_id,
        "tenant_id": env.tenant,
        "upload_id": UploadId.new(env.clock),
        "source_index": 0,
        "image_key": key.value,
        "normalized_key": key.value,
        "sha256": "0" * 64,
        "width": 2480,
        "height": 3508,
        "mode": "L",
        "source_bits": 8,
        "dpi_x": 300.0,
        "created_at": env.clock.now(),
        **values,
    }
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(insert(pipeline_pages).values(row))
    return PageId.parse(str(row["id"]))


def jobs(db: PgDatabase, tenant: TenantId) -> list[tuple[str, str]]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text("SELECT kind, idempotency_key FROM core_jobs WHERE tenant_id = :t"),
            {"t": tenant.uuid},
        )
        return sorted((r[0], r[1]) for r in rows)


def events(db: PgDatabase, tenant: TenantId) -> list[str]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text("SELECT event_type FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
            {"t": tenant.uuid},
        )
        return [r[0] for r in rows]


def stopped(api: Api, reason: str) -> DocumentId:
    """A document the pipeline stopped in review, classified as the demo form."""
    env = api.env
    document_id = DocumentId.new(env.clock)
    actor = SafeStr("test")
    form = (SafeStr(FORM.form_id), SafeStr(FORM.version))
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, document_id, actor=actor)
        env.lifecycle.transition(conn, document_id, DocumentState.PREPROCESSED, actor=actor)
        env.lifecycle.transition(
            conn, document_id, DocumentState.CLASSIFIED, actor=actor, form=form
        )
        env.lifecycle.transition(
            conn, document_id, DocumentState.IN_REVIEW, actor=actor, reason=SafeStr(reason)
        )
    return document_id


def form_page(api: Api, document_id: DocumentId, number: int, status: str) -> PageId:
    return page(
        api,
        document_id=document_id,
        role="form_page",
        status=status,
        reason={"alignment_failed": "alignment_failed", "failed": "page_failed"}.get(status),
        form_id=FORM.form_id,
        form_version=FORM.version,
        form_page=number,
        homography=[1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0] if status == "registered" else None,
        alignment_method="direct" if status == "registered" else None,
    )


# ---------------------------------------------------------------- classification


def test_forms_list_the_published_pages(api: Api) -> None:
    (form,) = supervisor(api).get("/api/v1/supervision/forms").json()
    assert (form["form_id"], [p["number"] for p in form["pages"]]) == (FORM.form_id, [1, 2])


def test_a_page_classified_by_hand_lets_its_upload_assemble(api: Api, migrated: PgDatabase) -> None:
    page_id = page(api, status="needs_classification", reason="form_ambiguous")
    url = f"/api/v1/supervision/pages/{page_id}/classification"
    client = supervisor(api)
    unknown = client.post(
        url, json={"kind": "form_page", "form_id": "x.y", "version": "1.0.0", "page": 1}
    )
    assert (unknown.status_code, unknown.json()["code"]) == (422, "form_page_unknown")
    no_form = client.post(url, json={"kind": "form_page"})
    assert (no_form.status_code, no_form.json()["code"]) == (422, "form_required")
    stray = client.post(url, json={"kind": "blank", "page": 1})
    assert (stray.status_code, stray.json()["code"]) == (422, "form_unexpected")
    done = client.post(
        url, json={"kind": "form_page", "form_id": FORM.form_id, "version": FORM.version, "page": 2}
    )
    assert done.json() == {"assembly_queued": True}
    with tenant_scope(api.env.tenant), tenant_transaction(api.env.engine) as conn:
        row = conn.execute(select(pipeline_pages).where(pipeline_pages.c.id == page_id)).one()
    assert (row.status, row.form_page, row.identify_method) == ("identified", 2, "manual")
    assert [k for k, _ in jobs(migrated, api.env.tenant)] == ["pipeline.assemble"]
    again = client.post(url, json={"kind": "blank"})
    assert (again.status_code, again.json()["code"]) == (409, "page_not_waiting")
    assert "supervision.page_classified" in events(migrated, api.env.tenant)


@pytest.mark.parametrize(
    ("kind", "status"), [("attachment", "unidentified"), ("blank", "blank"), ("reject", "rejected")]
)
def test_other_classifications(api: Api, kind: str, status: str) -> None:
    page_id = page(api, status="needs_classification", reason="form_ambiguous")
    response = supervisor(api).post(
        f"/api/v1/supervision/pages/{page_id}/classification", json={"kind": kind}
    )
    assert response.status_code == 200
    with tenant_scope(api.env.tenant), tenant_transaction(api.env.engine) as conn:
        assert (
            conn.execute(
                select(pipeline_pages.c.status).where(pipeline_pages.c.id == page_id)
            ).scalar_one()
            == status
        )


def test_the_page_image_is_an_audited_view(api: Api, migrated: PgDatabase) -> None:
    page_id = page(api, status="needs_classification", reason="form_ambiguous")
    image = supervisor(api).get(f"/api/v1/supervision/pages/{page_id}/image")
    assert (image.status_code, image.headers["content-type"], image.content) == (
        200,
        "image/png",
        PNG,
    )
    assert events(migrated, api.env.tenant) == ["supervision.page_viewed"]
    assert (
        api.as_(api.env.alice, Role.OPERATOR)
        .get(f"/api/v1/supervision/pages/{page_id}/image")
        .status_code
        == 403
    )


# ---------------------------------------------------------------- alignment


def test_aligning_the_last_failed_page_crops_the_document_again(
    api: Api, migrated: PgDatabase
) -> None:
    document_id = stopped(api, "alignment_failed")
    first = form_page(api, document_id, 1, "alignment_failed")
    form_page(api, document_id, 2, "registered")
    client = supervisor(api)
    pages = client.get(f"/api/v1/supervision/documents/{document_id}/pages").json()
    assert [(p["form_page"], p["status"], p["width_mm"]) for p in pages] == [
        (1, "alignment_failed", 210.0),
        (2, "registered", 210.0),
    ]
    bad = client.post(
        f"/api/v1/supervision/pages/{first}/alignment", json={"corners": CORNERS[::-1]}
    )
    assert (bad.status_code, bad.json()["code"]) == (422, "corners_not_clockwise")
    aligned = client.post(f"/api/v1/supervision/pages/{first}/alignment", json={"corners": CORNERS})
    assert aligned.json() == {"cropping": True}
    with tenant_scope(api.env.tenant), tenant_transaction(api.env.engine) as conn:
        row = conn.execute(select(pipeline_pages).where(pipeline_pages.c.id == first)).one()
        state = api.env.lifecycle.get(conn, document_id).state
    assert (row.status, row.alignment_method) == ("registered", "manual")
    assert state is DocumentState.CLASSIFIED
    after = client.get(f"/api/v1/supervision/documents/{document_id}/pages").json()
    assert pages[0]["homography"] is None
    assert after[0]["homography"] == pytest.approx(list(row.homography))  # to draw regions
    (crop_job,) = jobs(migrated, api.env.tenant)
    assert crop_job[0] == "pipeline.crop"
    assert crop_job[1].startswith(f"pipeline.crop:{document_id}:manual:")
    assert "supervision.page_aligned" in events(migrated, api.env.tenant)


def test_one_of_two_failed_pages_aligned_waits_for_the_other(api: Api) -> None:
    document_id = stopped(api, "alignment_failed")
    first = form_page(api, document_id, 1, "alignment_failed")
    form_page(api, document_id, 2, "alignment_failed")
    aligned = supervisor(api).post(
        f"/api/v1/supervision/pages/{first}/alignment", json={"corners": CORNERS}
    )
    assert aligned.json() == {"cropping": False}
    with tenant_scope(api.env.tenant), tenant_transaction(api.env.engine) as conn:
        assert api.env.lifecycle.get(conn, document_id).state is DocumentState.IN_REVIEW


def test_a_wrong_crop_is_aligned_cropped_and_reviewed_again(api: Api, migrated: PgDatabase) -> None:
    env = api.env
    document_id = env.document()
    # an operator keys some fields, then reports a wrong crop on a page-1 field
    (task, *rest) = env.review.next_tasks(env.tenant, env.alice, "key")
    for done in rest:
        env.review.submit(env.tenant, env.alice, done.task_id, _good(done.field_name))
    env.review.wrong_crop(env.tenant, env.alice, task.task_id)
    assert env.state(document_id)[1:] == ("exception", "wrong_crop")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        crop_page = (
            conn.execute(
                select(pipeline_field_crops.c.page_id).where(
                    pipeline_field_crops.c.document_id == document_id
                )
            )
            .scalars()
            .first()
        )
        final_before = {
            r.field_name
            for r in conn.execute(
                select(review_fields).where(
                    review_fields.c.document_id == document_id, review_fields.c.state == "final"
                )
            )
        }
    page_id = page(
        api,
        id=crop_page,
        document_id=document_id,
        role="form_page",
        status="registered",
        form_id=FORM.form_id,
        form_version=FORM.version,
        form_page=1,
        homography=[1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0],
        alignment_method="direct",
    )
    aligned = supervisor(api).post(
        f"/api/v1/supervision/pages/{page_id}/alignment", json={"corners": CORNERS}
    )
    assert aligned.json() == {"cropping": True}
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        left = conn.execute(
            select(pipeline_field_crops).where(pipeline_field_crops.c.document_id == document_id)
        ).all()
        # the crop stage would now crop the page again: stand in for it
        env.lifecycle.transition(conn, document_id, DocumentState.EXTRACTED, actor=SafeStr("test"))
    assert left == []  # every crop of that page dropped (the test document has one page)
    ctx = JobContext(
        JobId.new(), REVIEW_JOB, env.tenant, {"document_id": document_id}, 1, env.clock.now()
    )
    with tenant_scope(env.tenant):
        env.router.run(ctx)
    assert env.state(document_id) == ("in_review", "in_review", None)
    fields = env.fields(document_id)
    assert {n for n, f in fields.items() if f.state == "final"} == final_before
    assert all(f.round == 2 for n, f in fields.items() if n not in final_before)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        fresh = conn.execute(
            select(review_tasks.c.round, review_tasks.c.state).where(
                review_tasks.c.document_id == document_id, review_tasks.c.round == 2
            )
        ).all()
    assert fresh
    assert {s for _, s in fresh} == {"open"}
    assert env.key_all(env.bob) > 0  # work goes on from the new crops


def _good(field_name: str) -> Any:
    from ocricr.review.api import Submission

    return Submission(value=good(FORM.field(field_name)))


def test_alignment_needs_a_waiting_document(api: Api) -> None:
    document_id = stopped(api, "alignment_failed")
    first = form_page(api, document_id, 1, "alignment_failed")
    with tenant_scope(api.env.tenant), tenant_transaction(api.env.engine) as conn:
        api.env.lifecycle.transition(conn, document_id, DocumentState.REJECTED, actor=SafeStr("t"))
    refused = supervisor(api).post(
        f"/api/v1/supervision/pages/{first}/alignment", json={"corners": CORNERS}
    )
    assert (refused.status_code, refused.json()["code"]) == (409, "document_not_waiting")


# ---------------------------------------------------------------- retries


def test_retry_resumes_where_the_document_failed(api: Api, migrated: PgDatabase) -> None:
    """Review routing failed: the document goes back to extracted and is routed again."""
    env = api.env
    document_id = DocumentId.new(env.clock)
    actor = SafeStr("t")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, document_id, actor=actor)
        for state in (
            DocumentState.PREPROCESSED,
            DocumentState.CLASSIFIED,
            DocumentState.EXTRACTED,
        ):
            env.lifecycle.transition(conn, document_id, state, actor=actor)
        env.lifecycle.transition(
            conn, document_id, DocumentState.FAILED, actor=actor, reason=SafeStr("boom")
        )
    url = f"/api/v1/supervision/documents/{document_id}/retry"
    assert supervisor(api).post(url).json() == {"state": "extracted"}
    ((kind, key),) = jobs(migrated, env.tenant)
    assert kind == "review.route"
    assert "retry" in key
    again = supervisor(api).post(url)
    assert (again.status_code, again.json()["code"]) == (409, "document_not_failed")
    assert "supervision.document_retried" in events(migrated, env.tenant)


def test_retry_resumes_registration(api: Api, migrated: PgDatabase) -> None:
    env = api.env
    document_id = stopped(api, "page_failed")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.transition(conn, document_id, DocumentState.CLASSIFIED, actor=SafeStr("t"))
        env.lifecycle.transition(
            conn, document_id, DocumentState.FAILED, actor=SafeStr("t"), reason=SafeStr("x")
        )
    form_page(api, document_id, 1, "failed")
    form_page(api, document_id, 2, "registered")
    assert supervisor(api).post(f"/api/v1/supervision/documents/{document_id}/retry").json() == {
        "state": "classified"
    }
    assert [k for k, _ in jobs(migrated, env.tenant)] == ["pipeline.register"]


def test_retry_is_refused_where_there_is_no_stage_to_rerun(api: Api) -> None:
    env = api.env
    document_id = DocumentId.new(env.clock)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, document_id, actor=SafeStr("t"))
        env.lifecycle.transition(
            conn, document_id, DocumentState.FAILED, actor=SafeStr("t"), reason=SafeStr("x")
        )
    refused = supervisor(api).post(f"/api/v1/supervision/documents/{document_id}/retry")
    assert (refused.status_code, refused.json()["code"]) == (409, "retry_not_available")


# ---------------------------------------------------------------- tenants


def test_another_tenant_reaches_no_page_or_document(api: Api) -> None:
    document_id = stopped(api, "alignment_failed")
    page_id = form_page(api, document_id, 1, "alignment_failed")
    other = api.as_(UserId.new(), BOSS, tenant=TenantId.new())
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 5
    bodies = {"classification": {"kind": "blank"}, "alignment": {"corners": CORNERS}}
    for method, path in sorted(covered):
        url = path.replace("{page_id}", str(page_id)).replace("{document_id}", str(document_id))
        body = next((b for k, b in bodies.items() if path.endswith(k)), None)
        response = other.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
