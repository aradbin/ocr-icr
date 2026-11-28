"""The Form Definition registry through the API and PostgreSQL (ADR 0029 addendum)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from ocricr.admin.api import FormRegistry, bootstrap, bundle_from_directory
from ocricr.api import change_routes
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.core.audit import AuditLog
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import TenantId, UserId
from ocricr.core.permissions import Role
from ocricr.core.tenancy import tenant_scope

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_change_requests import ADMINS, People

FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"
FORM_ID, VERSION = "demo_bank.aof_individual", "1.0.0"


class Env:
    def __init__(self, app_engine: Engine, owner: Engine, root: Path) -> None:
        from datetime import UTC, datetime

        from ocricr.core.clock import FakeClock

        self.clock = FakeClock(datetime(2026, 11, 27, 9, 0, tzinfo=UTC))
        self.people = People(self.clock)
        self.tenant = TenantId.new()
        self.engine = app_engine
        bootstrap(owner, self.clock, self.tenant, [ADMINS])
        keys = DataKeyRing(app_engine, KekRing(AesKek(os.urandom(32))))
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=self.people,
            engine=app_engine,
            store=self.store,
            cipher=ValueCipher(keys),
            audit=AuditLog(self.clock),
            clock=self.clock,
        )
        self.client = TestClient(create_app(config, routers()), raise_server_exceptions=False)
        self.maker, self.checker = UserId.new(), UserId.new()

    def as_(self, user: UserId, role: Role = Role.CONFIG_ADMIN) -> TestClient:
        self.people.who = (self.tenant, user, role, 1)
        return self.client

    def upload(self, **changes: Any) -> Any:
        body = {**bundle_from_directory(FORM).model_dump(), "reason": "Pilot AOF", **changes}
        return self.as_(self.maker).post("/api/v1/forms", json=body)

    def decide(self, kind: str, change_id: str, step: str = "approve") -> Any:
        body = {"note": "no"} if step == "reject" else None
        url = f"/api/v1/change-requests/{kind}/{change_id}/{step}"
        return self.as_(self.checker).post(url, json=body)

    def status(self) -> str:
        detail = self.as_(self.checker).get(f"/api/v1/forms/{FORM_ID}/{VERSION}").json()
        return str(detail["status"])


@pytest.fixture
def owner(migrated: PgDatabase) -> Iterator[Engine]:
    engine = migrated.engine(migration=True)
    yield engine
    engine.dispose()


@pytest.fixture
def env(app_engine: Engine, owner: Engine, tmp_path: Path) -> Env:
    return Env(app_engine, owner, tmp_path / "objects")


def test_upload_approve_publish_retire(env: Env) -> None:
    uploaded = env.upload()
    assert uploaded.status_code == 201, uploaded.text
    request = uploaded.json()
    assert (request["kind"], request["status"]) == ("form_publish", "pending")
    assert env.status() == "draft"
    assert env.decide("form-publish", request["id"]).json()["status"] == "approved"
    assert env.status() == "published"
    detail = env.as_(env.checker).get(f"/api/v1/forms/{FORM_ID}/{VERSION}").json()
    assert detail["definition_yaml"] == (FORM / "form.yaml").read_text(encoding="utf-8")
    retire = env.as_(env.maker).post(
        "/api/v1/change-requests/form-retire",
        json={"form_id": FORM_ID, "version": VERSION, "reason": "Replaced by 1.1.0"},
    )
    assert retire.status_code == 201
    assert env.decide("form-retire", retire.json()["id"]).json()["status"] == "approved"
    assert env.status() == "retired"
    listed = env.as_(env.checker, Role.AUDITOR).get("/api/v1/forms").json()
    assert [(f["form_id"], f["status"]) for f in listed] == [(FORM_ID, "retired")]


def test_a_newer_draft_makes_the_earlier_request_stale(env: Env) -> None:
    first = env.upload().json()
    edited = (FORM / "form.yaml").read_text(encoding="utf-8") + "\n# label fixed\n"
    second = env.upload(definition_yaml=edited, reason="Fixed a label").json()  # draft replaced
    stale = env.decide("form-publish", first["id"])
    assert (stale.status_code, stale.json()["code"]) == (409, "change_request_stale")
    assert env.decide("form-publish", second["id"]).status_code == 200
    unchanged = env.upload(definition_yaml=edited)  # identical content: nothing to go stale
    assert unchanged.status_code == 409  # that version is published now
    again = env.upload()
    assert (again.status_code, again.json()["code"]) == (409, "form_version_exists")


def test_the_maker_cannot_publish_their_own_form(env: Env) -> None:
    request = env.upload().json()
    own = env.as_(env.maker).post(f"/api/v1/change-requests/form-publish/{request['id']}/approve")
    assert own.json()["code"] == "maker_cannot_decide"
    operator = env.as_(env.checker, Role.OPERATOR)
    assert operator.post("/api/v1/forms", json={}).status_code == 403


def test_bad_uploads_are_refused(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = bundle_from_directory(FORM).model_dump()
    first = next(iter(bundle["templates"]))
    broken = {**bundle["templates"], first: bundle["templates"][first][:-8] + "AAAAAAA="}
    bad = env.upload(templates=broken)
    assert (bad.status_code, bad.json()["code"]) == (422, "template_hash_mismatch")
    garbage = env.as_(env.maker).post(
        "/api/v1/forms", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert (garbage.status_code, garbage.json()["code"]) == (422, "invalid_request")
    monkeypatch.setattr(change_routes, "MAX_BUNDLE_BYTES", 10_000)
    large = env.upload()
    assert (large.status_code, large.json()["code"]) == (413, "content_too_large")
    assert env.as_(env.checker).get("/api/v1/forms").json() == []  # nothing stored


def test_published_content_is_immutable_in_the_database(env: Env, migrated: PgDatabase) -> None:
    env.decide("form-publish", env.upload().json()["id"])
    for statement in (
        "UPDATE admin_form_definitions SET definition_yaml = 'x'",
        "UPDATE admin_form_definitions SET status = 'draft', published_at = NULL",
        "DELETE FROM admin_form_definitions",
    ):
        with pytest.raises(DBAPIError), migrated.admin.begin() as conn:  # even a superuser
            conn.execute(text(statement + " WHERE tenant_id = :t"), {"t": env.tenant.uuid})
    assert env.status() == "published"


def test_published_packages_are_read_back_verified(env: Env) -> None:
    env.decide("form-publish", env.upload().json()["id"])
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        ((status, text_, files),) = FormRegistry(env.store).package(
            conn, env.tenant, statuses=("published",)
        )
    assert status == "published"
    assert text_ == (FORM / "form.yaml").read_text(encoding="utf-8")
    assert files["template/page-1.png"] == (FORM / "template/page-1.png").read_bytes()


def test_another_tenant_sees_and_decides_nothing(env: Env, owner: Engine) -> None:
    publish = env.upload().json()
    other = TenantId.new()
    bootstrap(owner, env.clock, other, [ADMINS])
    env.people.who = (other, UserId.new(), Role.CONFIG_ADMIN, 1)
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == "db/test_forms.py"}
    for method, path in sorted(covered):
        url = (
            path.replace("{change_id}", publish["id"])
            .replace("{form_id}", FORM_ID)
            .replace("{version}", VERSION)
        )
        body = {"note": "x"} if path.endswith("/reject") else None
        response = env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert env.status() == "draft"


def test_uploaders_see_published_forms_as_hints(env: Env) -> None:
    assert env.as_(env.maker, Role.OPERATOR).get("/api/v1/batches/forms").json() == []
    env.decide("form-publish", env.upload().json()["id"])
    hints = env.as_(env.maker, Role.OPERATOR).get("/api/v1/batches/forms").json()
    assert hints == [{"form_id": FORM_ID, "version": VERSION, "title": hints[0]["title"]}]
    assert hints[0]["title"]
    assert env.as_(env.maker, Role.AUDITOR).get("/api/v1/batches/forms").status_code == 403
