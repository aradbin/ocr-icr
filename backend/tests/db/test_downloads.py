"""One finished form downloaded by a supervisor, and its history (ADR 0049)."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, TenantId, UserId
from ocricr.core.permissions import Role
from ocricr.core.schemas.formdef import FieldDef
from ocricr.core.schemas.result import DocumentResult
from ocricr.core.tenancy import tenant_scope
from ocricr.review.api import Submission

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_export import Exports
from .test_review import DOUBLE, FORM, good, other_value

MODULE = "db/test_downloads.py"


@pytest.fixture
def env(app_engine: Engine, tmp_path: Path) -> Exports:
    return Exports(app_engine, tmp_path)


def url(document_id: DocumentId, what: str = "/download") -> str:
    return f"/api/v1/supervision/documents/{document_id}{what}"


def rows(db: PgDatabase, sql: str, tenant: TenantId) -> list[Any]:
    with db.admin.begin() as conn:
        return list(conn.execute(text(sql), {"t": tenant.uuid}))


def taken(db: PgDatabase, tenant: TenantId) -> list[Any]:
    return rows(db, "SELECT * FROM export_downloads WHERE tenant_id = :t ORDER BY at", tenant)


def test_the_spreadsheet_holds_every_final_value(env: Exports, migrated: PgDatabase) -> None:
    document_id, user = env.verified(), UserId.new()
    response = env.as_(Role.SUPERVISOR, user).post(url(document_id), json={"format": "csv"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="form-1.csv"'
    assert response.headers["cache-control"] == "no-store"
    assert response.content.startswith(b"\xef\xbb\xbf")  # spreadsheets read Bangla right
    (line,) = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    assert line["document_id"] == str(document_id)
    finals = env.finals(document_id)
    assert [k for k in line if k in finals] == [f.name for f in FORM.fields]
    assert line["nid_number"] == finals["nid_number"][1]

    (receipt,) = taken(migrated, env.tenant)
    assert (receipt.document_id, receipt.user_id) == (document_id.uuid, user.uuid)
    assert receipt.format == "csv"
    assert receipt.payload_sha256 == hashlib.sha256(response.content).hexdigest()
    assert receipt.payload_bytes == len(response.content)
    (event,) = rows(
        migrated,
        "SELECT actor, reason, targets::text AS targets FROM core_audit_events "
        "WHERE tenant_id = :t AND event_type = 'export.document_downloaded'",
        env.tenant,
    )
    assert (event.actor, event.reason) == (str(user), "csv")
    assert str(document_id) in event.targets
    assert env.doc_state(document_id) == ("verified", None)  # a download is not a delivery


def test_the_data_file_is_the_canonical_result(env: Exports) -> None:
    document_id = env.verified()
    response = env.as_(Role.SUPERVISOR).post(url(document_id), json={"format": "json"})
    assert response.headers["content-disposition"] == 'attachment; filename="form-1.json"'
    assert DocumentResult.model_validate_json(response.content).document_id == document_id


def test_only_a_supervisor_who_signed_in_recently(env: Exports, migrated: PgDatabase) -> None:
    document_id = env.verified()
    for role in Role:
        if role is not Role.SUPERVISOR:
            denied = env.as_(role).post(url(document_id), json={"format": "csv"})
            assert denied.status_code == 403, role
            assert env.as_(role).get(url(document_id, "/history")).status_code == 403, role
    stale = env.as_(Role.SUPERVISOR, minutes=30).post(url(document_id), json={"format": "csv"})
    assert (stale.status_code, stale.json()["code"]) == (401, "reauthentication_required")
    assert taken(migrated, env.tenant) == []


def test_only_a_finished_form(env: Exports, migrated: PgDatabase) -> None:
    document_id = env.document()
    early = env.as_(Role.SUPERVISOR).post(url(document_id), json={"format": "csv"})
    assert (early.status_code, early.json()["code"]) == (409, "document_not_finished")
    unknown = env.client.post(url(document_id), json={"format": "xml"})
    assert unknown.status_code == 422
    assert taken(migrated, env.tenant) == []


def test_the_application_cannot_change_a_receipt(env: Exports, migrated: PgDatabase) -> None:
    document_id = env.verified()
    env.as_(Role.SUPERVISOR).post(url(document_id), json={"format": "csv"})
    for sql in ("UPDATE export_downloads SET format = 'json'", "DELETE FROM export_downloads"):
        with (
            pytest.raises(DBAPIError),
            tenant_scope(env.tenant),
            tenant_transaction(env.engine) as conn,
        ):
            conn.execute(text(sql))
    assert len(taken(migrated, env.tenant)) == 1


def test_history_and_how_each_value_was_decided(env: Exports) -> None:
    document_id = env.document()
    disputed = "nid_number"

    def second(field: FieldDef) -> Submission:
        return other_value(field) if field.name == disputed else Submission(value=good(field))

    env.key_all(env.alice)
    before = env.as_(Role.SUPERVISOR).get(url(document_id, "/history")).json()
    assert [e["kind"] for e in before] == ["received", "read", "first_check"]
    env.key_all(env.bob, second)
    env.key_all(UserId.new(), kind="adjudicate")
    env.destination()
    env.export(document_id)
    user = UserId.new()
    env.as_(Role.SUPERVISOR, user).post(url(document_id), json={"format": "json"})

    events = env.client.get(url(document_id, "/history")).json()
    kinds = [e["kind"] for e in events]
    assert sorted(kinds) == sorted(
        [
            "received",
            "read",
            "first_check",
            "second_check",
            "settled",
            "finished",
            "exported",
            "downloaded",
        ]
    )
    assert [e["at"] for e in events] == sorted(e["at"] for e in events)
    (download,) = [e for e in events if e["kind"] == "downloaded"]
    assert (download["user_id"], download["reason"]) == (str(user), "json")
    assert {e["user_id"] for e in events if e is not download} == {None}

    fields = env.client.get(url(document_id, "")).json()["fields"]
    for f in fields:
        expected = (
            "settled" if f["name"] == disputed else "agreed" if f["name"] in DOUBLE else "one"
        )
        assert f["decided"] == expected, f["name"]


def test_another_tenant_finds_nothing(env: Exports, migrated: PgDatabase) -> None:
    document_id = env.verified()
    env.people.who = (TenantId.new(), UserId.new(), Role.SUPERVISOR, 1)
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 2
    for method, path in covered:
        body = {"format": "csv"} if method == "POST" else None
        for given in (str(document_id), "x"):
            target = path.replace("{document_id}", given)
            response = env.client.request(method, target, json=body)
            assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert taken(migrated, env.tenant) == []
