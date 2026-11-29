"""Bulk exports through maker-checker on PostgreSQL (ADR 0032, T42). Synthetic data only."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from ocricr.admin.api import bootstrap
from ocricr.core.ids import ChangeRequestId, JobId, TenantId, UserId
from ocricr.core.jobs import JobContext
from ocricr.core.permissions import Role
from ocricr.core.safe import SafeStr
from ocricr.core.tenancy import tenant_scope
from ocricr.export import bulk
from ocricr.pipeline.api import EXPORT_JOB

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_change_requests import ADMINS
from .test_export import Config, Exports, files

MODULE = "db/test_bulk_export.py"


class Bulk:
    def __init__(self, engine: Engine, owner: Engine, root: Path) -> None:
        self.config = Config(engine, owner, root)
        self.env: Exports = self.config.env
        self.alice, self.bob = UserId.new(), UserId.new()
        self.start = self.env.clock.now() - timedelta(hours=1)

    def as_(self, user: UserId, role: Role = Role.SUPERVISOR, minutes: int = 1) -> Any:
        return self.env.as_(role, user, minutes)

    def destination(self, **body: Any) -> str:
        self.config.change("destination-create", **{"name": "CBS", "folder": "cbs", **body})
        found: str = next(d["id"] for d in self.config.destinations() if d["status"] == "active")
        return found

    def propose(self, destination_id: str, user: UserId | None = None, **body: Any) -> Any:
        body = {
            "destination_id": destination_id,
            "verified_after": self.start.isoformat(),
            "verified_before": (self.env.clock.now() + timedelta(hours=1)).isoformat(),
            "reason": "Documents verified before the CBS folder existed",
            **body,
        }
        return self.as_(user or self.alice).post("/api/v1/change-requests/bulk-export", json=body)

    def approve(self, change_id: str, user: UserId | None = None, minutes: int = 1) -> Any:
        url = f"/api/v1/change-requests/bulk-export/{change_id}/approve"
        return self.as_(user or self.bob, minutes=minutes).post(url)


@pytest.fixture
def b(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> Bulk:
    return Bulk(app_engine, owner_engine, tmp_path)


def bulk_jobs(db: PgDatabase, change_id: str) -> list[str]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text("SELECT idempotency_key FROM core_jobs WHERE idempotency_key LIKE :k"),
            {"k": f"%:bulk-{change_id}"},
        ).all()
    return [r[0] for r in rows]


def test_documents_verified_without_a_destination_go_out_with_four_eyes(
    b: Bulk, migrated: PgDatabase
) -> None:
    document_id = b.env.verified()
    b.env.export(document_id)  # nothing to deliver to yet
    assert b.env.doc_state(document_id)[0] == "verified"
    destination_id = b.destination()
    proposed = b.propose(destination_id)
    assert proposed.status_code == 201, proposed.text
    change = proposed.json()
    assert change["diff"]["bulk_export"]["documents"] == 1
    assert change["diff"]["bulk_export"]["destination"] == "CBS"
    own = b.approve(change["id"], b.alice)
    assert (own.status_code, own.json()["code"]) == (403, "maker_cannot_decide")
    stale_sign_in = b.approve(change["id"], minutes=30)
    assert (stale_sign_in.status_code, stale_sign_in.json()["code"]) == (
        401,
        "reauthentication_required",
    )
    assert b.approve(change["id"]).json()["status"] == "approved"
    (delivery,) = b.env.deliveries(document_id)
    assert (delivery.generation, delivery.status) == (f"bulk:{change['id']}", "pending")
    assert bulk_jobs(migrated, change["id"]) == [f"{EXPORT_JOB}:{document_id}:bulk-{change['id']}"]
    b.env.export(document_id, bulk=ChangeRequestId.parse(change["id"]))
    assert b.env.deliveries(document_id)[0].status == "delivered"
    assert len(files(b.env.folder())) == 1
    assert b.env.doc_state(document_id) == ("exported", None)
    listed = b.as_(b.alice).get("/api/v1/bulk-exports").json()["items"]
    assert [(c["id"], c["status"]) for c in listed] == [(change["id"], "approved")]


def test_exported_documents_are_re_sent_only_when_asked(b: Bulk) -> None:
    destination_id = b.destination()
    document_id = b.env.verified()
    b.env.export(document_id)
    assert b.env.doc_state(document_id)[0] == "exported"
    nothing = b.propose(destination_id)
    assert (nothing.status_code, nothing.json()["code"]) == (422, "nothing_to_export")
    b.env.clock.advance(timedelta(minutes=5))
    change = b.propose(destination_id, include_exported=True).json()
    b.approve(change["id"])
    b.env.export(document_id, bulk=ChangeRequestId.parse(change["id"]))
    first, again = sorted(b.env.deliveries(document_id), key=lambda d: d.created_at)
    assert (first.status, again.status) == ("delivered", "delivered")
    assert len(files(b.env.folder())) == 2  # a second file: its own delivery ID
    # The re-sent result references the earlier delivery (schema 1.0 ``exports``).
    resent = json.loads((b.env.folder() / again.target).read_bytes())
    assert [e["delivery_id"] for e in resent["exports"]] == [str(first.id)]
    assert resent["exports"][0]["payload_sha256"] == first.payload_sha256
    original = json.loads((b.env.folder() / first.target).read_bytes())
    assert original["exports"] == []
    assert b.env.doc_state(document_id)[0] == "exported"


def test_a_request_goes_stale_when_its_documents_change(b: Bulk) -> None:
    b.env.verified()
    destination_id = b.destination()
    change = b.propose(destination_id).json()
    b.env.verified()  # another document in the window
    stale = b.approve(change["id"])
    assert (stale.status_code, stale.json()["code"]) == (409, "change_request_stale")


def test_windows_and_destinations_are_checked(b: Bulk, monkeypatch: pytest.MonkeyPatch) -> None:
    b.env.verified()
    b.env.verified()
    destination_id = b.destination()
    now = b.env.clock.now()
    backwards = b.propose(destination_id, verified_before=b.start.isoformat())
    assert (backwards.status_code, backwards.json()["code"]) == (422, "invalid_request")
    too_long = b.propose(destination_id, verified_before=(now + timedelta(days=400)).isoformat())
    assert (too_long.status_code, too_long.json()["code"]) == (422, "invalid_request")
    naive = b.propose(destination_id, verified_after="2026-11-01T00:00:00")
    assert (naive.status_code, naive.json()["code"]) == (422, "invalid_request")
    monkeypatch.setattr(bulk, "MAX_DOCUMENTS", 1)
    large = b.propose(destination_id)
    assert (large.status_code, large.json()["code"]) == (422, "bulk_export_too_large")
    monkeypatch.undo()
    b.config.change("destination-disable", destination_id=destination_id)
    gone = b.propose(destination_id)
    assert (gone.status_code, gone.json()["code"]) == (422, "destination_not_active")


def test_only_supervisors_request_bulk_exports(b: Bulk) -> None:
    destination_id = b.destination(name="CBS json")
    b.env.verified()
    for role in (Role.CONFIG_ADMIN, Role.SYSTEM_ADMIN, Role.AUDITOR, Role.OPERATOR):
        refused = b.env.as_(role, b.alice).post(
            "/api/v1/change-requests/bulk-export",
            json={
                "destination_id": destination_id,
                "verified_after": b.start.isoformat(),
                "verified_before": b.env.clock.now().isoformat(),
                "reason": "x",
            },
        )
        assert refused.status_code == 403, role
        assert b.env.as_(role, b.alice).get("/api/v1/bulk-exports").status_code == 403, role
    choices = b.as_(b.alice).get("/api/v1/bulk-exports/destinations").json()
    assert [(d["id"], d["name"]) for d in choices] == [(destination_id, "CBS json")]
    assert "folder" not in choices[0]  # supervisors see names, not configuration


def test_a_failed_bulk_delivery_leaves_the_document_as_it_was(b: Bulk) -> None:
    destination_id = b.destination()
    document_id = b.env.verified()
    b.env.export(document_id)
    change = b.propose(destination_id, include_exported=True).json()
    b.approve(change["id"])
    ctx = JobContext(
        JobId.new(),
        EXPORT_JOB,
        b.env.tenant,
        {"document_id": document_id, "bulk": ChangeRequestId.parse(change["id"])},
        10,
        b.env.clock.now(),
    )
    with tenant_scope(b.env.tenant):
        b.env.handler.on_dead_letter(ctx, SafeStr("drop_folder_unavailable"))
    assert b.env.doc_state(document_id) == ("exported", None)


def test_another_tenant_decides_nothing(b: Bulk, owner_engine: Engine) -> None:
    b.env.verified()
    pending = b.propose(b.destination()).json()
    other = TenantId.new()
    bootstrap(owner_engine, b.env.clock, other, [ADMINS])
    b.env.people.who = (other, b.bob, Role.SUPERVISOR, 1)
    assert b.env.client.get("/api/v1/bulk-exports").json()["items"] == []
    assert b.env.client.get("/api/v1/bulk-exports/destinations").json() == []
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 3
    for method, path in sorted(covered):
        url = path.replace("{change_id}", pending["id"])
        body = {"note": "x"} if path.endswith("/reject") else None
        response = b.env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
