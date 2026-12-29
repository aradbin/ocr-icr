"""The Forms list on PostgreSQL (ADR 0047): numbers, stages, progress, and who sees what."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, text, update

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import BatchId, DocumentId, PageId, TenantId, UploadId, UserId
from ocricr.core.permissions import Role
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.tables import ingestion_batches, ingestion_uploads
from ocricr.pipeline.tables import pipeline_pages

from ..conftest import PgDatabase, migrate
from .test_review import FORM, other_value
from .test_review_api import Api

BOSS = Role.SUPERVISOR
TWICE = 11
"""Fields of the test form that two people key."""


@pytest.fixture
def api(app_engine: Engine, tmp_path: Path) -> Api:
    return Api(app_engine, tmp_path)


def listed(api: Api, query: str = "", **who: Any) -> list[dict[str, Any]]:
    response = api.as_(UserId.new(), BOSS, **who).get(f"/api/v1/documents{query}")
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def stages(api: Api) -> dict[str, int]:
    response = api.as_(UserId.new(), BOSS).get("/api/v1/documents/stages")
    assert response.status_code == 200, response.text
    return {s["stage"]: s["count"] for s in response.json() if s["count"]}


def only(api: Api, stage: str) -> dict[str, Any]:
    """The one form, which must be in ``stage`` by every view of it."""
    (row,) = listed(api)
    assert row["stage"] == stage
    assert listed(api, f"?stage={stage}") == [row]
    others = {"reading", "first_check", "second_check", "settle", "stopped", "finished", "rejected"}
    for other in others - {stage}:
        assert listed(api, f"?stage={other}") == [], other
    return row


def test_a_form_moves_through_the_stages(api: Api) -> None:
    api.env.document()
    row = only(api, "first_check")
    assert (row["number"], row["done"], row["total"]) == (1, 0, len(FORM.fields))
    assert (row["form_id"], row["title"]) == (FORM.form_id, FORM.title.en)
    assert stages(api) == {"first_check": 1}

    api.env.key_all(api.env.alice)
    row = only(api, "second_check")
    assert (row["done"], row["total"]) == (0, TWICE)
    assert stages(api) == {"second_check": 1}

    api.env.key_all(api.env.bob)
    row = only(api, "finished")
    assert (row["done"], row["total"], row["sent"]) == (None, None, False)
    assert stages(api) == {}


def test_a_difference_waits_to_be_settled(api: Api) -> None:
    api.env.document()
    api.env.key_all(api.env.alice)
    api.env.key_all(api.env.bob, other_value)  # disagrees on one value
    row = only(api, "settle")
    assert (row["done"], row["total"]) == (None, 1)
    assert stages(api) == {"settle": 1}


def test_a_stopped_and_a_rejected_form_say_why(api: Api) -> None:
    document_id = api.env.document()
    task = api.next(api.env.alice)[0]
    api.as_(api.env.alice).post(f"/api/v1/review/tasks/{task['id']}/wrong-crop")
    assert only(api, "stopped")["reason"] == "wrong_crop"
    assert stages(api) == {"stopped": 1}
    done = api.as_(UserId.new(), BOSS).post(
        f"/api/v1/supervision/documents/{document_id}/decision",
        json={"decision": "reject", "reason": "duplicate"},
    )
    assert done.status_code == 200, done.text
    assert only(api, "rejected")["reason"] == "rejected_duplicate"


def created(api: Api, *states: DocumentState, reason: str | None = None) -> DocumentId:
    env, document_id = api.env, DocumentId.new(api.env.clock)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, document_id, actor=SafeStr("test"))
        for state in states:
            env.lifecycle.transition(
                conn,
                document_id,
                state,
                actor=SafeStr("test"),
                reason=SafeStr(reason) if reason and state is states[-1] else None,
            )
    return document_id


def test_forms_the_pipeline_reads_or_stopped(api: Api) -> None:
    created(api, DocumentState.PREPROCESSED)
    assert only(api, "reading")["form_id"] is None
    created(api, DocumentState.PREPROCESSED, DocumentState.IN_REVIEW, reason="form_unknown")
    created(api, DocumentState.FAILED, reason="out_of_attempts")
    assert [(r["number"], r["reason"]) for r in listed(api, "?stage=stopped")] == [
        (3, "out_of_attempts"),
        (2, "form_unknown"),
    ]
    assert stages(api) == {"reading": 1, "stopped": 2}


def test_numbers_pages_and_search(api: Api) -> None:
    for _ in range(3):
        created(api, DocumentState.PREPROCESSED)
    assert [r["number"] for r in listed(api)] == [3, 2, 1]
    first = api.as_(UserId.new(), BOSS).get("/api/v1/documents?limit=2").json()
    assert [r["number"] for r in first["items"]] == [3, 2]
    rest = listed(api, f"?limit=2&cursor={first['next_cursor']}")
    assert [r["number"] for r in rest] == [1]
    assert [r["number"] for r in listed(api, "?number=2")] == [2]
    assert listed(api, "?number=99") == []
    for bad in ("?number=0", "?stage=lost"):
        assert api.as_(UserId.new(), BOSS).get(f"/api/v1/documents{bad}").status_code == 422, bad


def test_a_rolled_back_document_takes_no_number(api: Api) -> None:
    env = api.env
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        env.lifecycle.create(conn, DocumentId.new(env.clock), actor=SafeStr("test"))
        conn.rollback()
    created(api)
    assert [r["number"] for r in listed(api)] == [1]


def test_another_tenant_sees_nothing_and_counts_from_one(api: Api) -> None:
    api.env.document()
    other = TenantId.new()
    assert listed(api, tenant=other) == []
    assert listed(api, "?number=1", tenant=other) == []
    with tenant_scope(other), tenant_transaction(api.env.engine) as conn:
        api.env.lifecycle.create(conn, DocumentId.new(), actor=SafeStr("test"))
    assert [r["number"] for r in listed(api, tenant=other)] == [1]


def uploaded_by(api: Api, user: UserId, document_id: DocumentId) -> None:
    env, now = api.env, api.env.clock.now()
    batch, upload = BatchId.new(env.clock), UploadId.new(env.clock)
    tenant = {"tenant_id": env.tenant, "created_at": now}
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(
            insert(ingestion_batches).values(
                id=batch, channel="upload", created_by=str(user), **tenant
            )
        )
        conn.execute(
            insert(ingestion_uploads).values(
                id=upload,
                batch_id=batch,
                size=1,
                status="decoded",
                object_key="x",
                sha256="0" * 64,
                kind="png",
                updated_at=now,
                **tenant,
            )
        )
        page = PageId.new(env.clock)
        conn.execute(
            insert(pipeline_pages).values(
                id=page,
                upload_id=upload,
                source_index=0,
                image_key="pages/x.png",
                sha256="0" * 64,
                width=10,
                height=10,
                mode="L",
                source_bits=8,
                **tenant,
            )
        )
        conn.execute(
            update(pipeline_pages)
            .where(pipeline_pages.c.id == page)
            .values(document_id=document_id)
        )


def test_uploaders_follow_only_their_own_forms(api: Api) -> None:
    officer, colleague = UserId.new(), UserId.new()
    uploaded_by(api, officer, api.env.document())
    uploaded_by(api, colleague, created(api, DocumentState.PREPROCESSED))
    client = api.as_(officer, Role.OPERATOR)
    mine = client.get("/api/v1/documents/mine").json()["items"]
    assert [(r["number"], r["stage"]) for r in mine] == [(1, "first_check")]
    assert client.get("/api/v1/documents/mine?number=2").json()["items"] == []
    counts = client.get("/api/v1/documents/mine/stages").json()
    assert {s["stage"]: s["count"] for s in counts if s["count"]} == {"first_check": 1}
    assert client.get("/api/v1/documents").status_code == 403
    assert client.get("/api/v1/documents/stages").status_code == 403


def test_existing_documents_are_numbered(migrated: PgDatabase, owner_engine: Engine) -> None:
    """Migration 0028 numbers what is there, oldest first, from 1 in every tenant."""
    migrate(owner_engine, "0027", down=True)
    tenants = [uuid.uuid4(), uuid.uuid4()]
    try:
        with migrated.admin.begin() as conn:
            for tenant, month in [(tenants[0], 5), (tenants[0], 4), (tenants[1], 6)]:
                conn.execute(
                    text(
                        "INSERT INTO pipeline_documents (id, tenant_id, state, created_at)"
                        " VALUES (:d, :t, 'received', :at)"
                    ),
                    {"d": uuid.uuid4(), "t": tenant, "at": f"2026-0{month}-01T00:00:00+00:00"},
                )
        migrate(owner_engine, "head")
        with migrated.admin.begin() as conn:
            for tenant, expected in [(tenants[0], [(4, 1), (5, 2)]), (tenants[1], [(6, 1)])]:
                rows = conn.execute(
                    text(
                        "SELECT extract(month FROM created_at)::int, number"
                        " FROM pipeline_documents WHERE tenant_id = :t ORDER BY number"
                    ),
                    {"t": tenant},
                )
                assert [tuple(r) for r in rows] == expected
                last = conn.execute(
                    text("SELECT last FROM pipeline_document_numbers WHERE tenant_id = :t"),
                    {"t": tenant},
                ).scalar_one()
                assert last == len(expected)
    finally:
        migrate(owner_engine, "head")
        with migrated.admin.begin() as conn:
            for table in ("pipeline_documents", "pipeline_document_numbers"):
                conn.execute(
                    text(f"DELETE FROM {table} WHERE tenant_id = ANY(:t)"),  # noqa: S608
                    {"t": tenants},
                )
