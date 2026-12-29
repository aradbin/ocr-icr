"""API clients and the batch upload API through the API and PostgreSQL (ADR 0038)."""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, select, text

from ocricr.admin.api import ApiClients, bootstrap
from ocricr.admin.tables import admin_api_clients
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.auth import ApiClientAuthenticator, CombinedAuthenticator
from ocricr.api.batch_routes import file_name
from ocricr.api.pagination import encode_cursor
from ocricr.api.ratelimit import TokenBucketLimiter, Unlimited
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.crypto import AesKek, DataKeyRing, EncryptedObjectStore, KekRing, ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.fsstore import FilesystemObjectStore
from ocricr.core.ids import BatchId, TenantId, UploadId, UserId
from ocricr.core.permissions import Role
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.tenancy import tenant_scope
from ocricr.ingestion.api import Intake, IntakeLimits

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_change_requests import ADMINS, People

MODULE = "db/test_ingestion_api.py"
PDF = b"%PDF-1.7\n" + b"0" * 2000


class Env:
    def __init__(self, app_engine: Engine, owner: Engine, root: Path, **config: Any) -> None:
        from datetime import UTC, datetime

        self.clock = FakeClock(datetime(2026, 11, 27, 9, 0, tzinfo=UTC))
        self.people = People(self.clock)
        self.tenant = TenantId.new()
        self.engine = app_engine
        bootstrap(owner, self.clock, self.tenant, [ADMINS])
        keys = DataKeyRing(app_engine, KekRing(AesKek(os.urandom(32))))
        self.cipher = ValueCipher(keys)
        self.store = EncryptedObjectStore(FilesystemObjectStore(root), keys)
        self.audit = AuditLog(self.clock)
        self.clients = ApiClients(app_engine, self.cipher, self.clock, self.audit)
        api_config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=CombinedAuthenticator(self.people, ApiClientAuthenticator(self.clients)),
            engine=app_engine,
            store=self.store,
            cipher=self.cipher,
            audit=self.audit,
            clock=self.clock,
            **config,
        )
        self.app = create_app(api_config, routers())
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.alice, self.bob = UserId.new(), UserId.new()

    def as_(self, user: UserId, role: Role = Role.SYSTEM_ADMIN, minutes: int = 1) -> TestClient:
        self.people.who = (self.tenant, user, role, minutes)
        return self.client

    def change(self, slug: str, **body: Any) -> dict[str, Any]:
        """Proposed by Alice, approved by Bob."""
        body.setdefault("reason", "Scanner gateway of the Motijheel branch")
        proposed = self.as_(self.alice).post(f"/api/v1/change-requests/{slug}", json=body)
        assert proposed.status_code == 201, proposed.text
        change: dict[str, Any] = proposed.json()
        url = f"/api/v1/change-requests/{slug}/{change['id']}/approve"
        approved = self.as_(self.bob).post(url)
        assert approved.json()["status"] == "approved", approved.text
        return change

    def listed(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = self.as_(self.bob).get("/api/v1/api-clients").json()
        return result

    def new_client(self, name: str = "Scanner gateway") -> tuple[str, str]:
        self.change("api-client-create", name=name)
        (client,) = [c for c in self.listed() if c["name"] == name]
        token = self.as_(self.alice).post(f"/api/v1/api-clients/{client['id']}/token")
        assert token.status_code == 200, token.text
        return client["id"], token.json()["token"]

    def machine(self, token: str, method: str, url: str, **kwargs: Any) -> Any:
        self.people.who = None
        headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
        return self.client.request(method, url, headers=headers, **kwargs)

    def events(self, db: PgDatabase) -> list[str]:
        with db.admin.begin() as conn:
            rows = conn.execute(
                text("SELECT event_type FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
                {"t": self.tenant.uuid},
            )
            return [r[0] for r in rows]


@pytest.fixture
def env(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> Env:
    return Env(app_engine, owner_engine, tmp_path / "objects")


def chunks(data: bytes, size: int = 512) -> Iterable[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


# ---------------------------------------------------------------- API clients


def test_client_is_issued_through_four_eyes_and_picked_up_once(
    env: Env, migrated: PgDatabase
) -> None:
    env.change("api-client-create", name="Scanner gateway")
    (client,) = env.listed()
    assert (client["status"], client["pickup_pending"]) == ("active", True)
    assert "token" not in client
    assert "secret_hash" not in client
    url = f"/api/v1/api-clients/{client['id']}/token"
    checker = env.as_(env.bob).post(url)  # the checker never sees the token
    assert (checker.status_code, checker.json()["code"]) == (403, "only_maker_can_pick_up")
    stale_sign_in = env.as_(env.alice, minutes=30).post(url)
    assert (stale_sign_in.status_code, stale_sign_in.json()["code"]) == (
        401,
        "reauthentication_required",
    )
    token = env.as_(env.alice).post(url).json()["token"]
    assert token.startswith(f"ocr1.{env.tenant}.{client['id']}.")
    again = env.as_(env.alice).post(url)
    assert (again.status_code, again.json()["code"]) == (410, "token_already_picked_up")
    assert env.listed()[0]["pickup_pending"] is False
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        sealed = conn.execute(select(admin_api_clients.c.sealed_token)).scalar_one()
    assert sealed is None  # only the hash remains
    created = env.machine(token, "POST", "/api/v1/batches", json={})
    assert created.status_code == 201, created.text
    assert created.json()["channel"] == "api"
    assert env.listed()[0]["last_used_at"] is not None
    assert "admin.api_client_picked_up" in env.events(migrated)


def test_token_must_be_picked_up_within_a_day(env: Env) -> None:
    env.change("api-client-create", name="Scanner gateway")
    (client,) = env.listed()
    env.clock.advance(timedelta(hours=24, minutes=1))
    late = env.as_(env.alice).post(f"/api/v1/api-clients/{client['id']}/token")
    assert (late.status_code, late.json()["code"]) == (410, "token_pickup_expired")


def test_rotation_and_revocation_end_the_old_token(env: Env) -> None:
    client_id, first = env.new_client()
    assert env.machine(first, "POST", "/api/v1/batches", json={}).status_code == 201
    env.change("api-client-rotate", client_id=client_id)
    assert env.machine(first, "POST", "/api/v1/batches", json={}).status_code == 401
    second = env.as_(env.alice).post(f"/api/v1/api-clients/{client_id}/token").json()["token"]
    assert second != first
    assert env.machine(second, "POST", "/api/v1/batches", json={}).status_code == 201
    env.change("api-client-revoke", client_id=client_id)
    assert env.machine(second, "POST", "/api/v1/batches", json={}).status_code == 401
    (listed,) = env.listed()
    assert (listed["status"], listed["pickup_pending"]) == ("revoked", False)
    again = env.as_(env.alice).post(
        "/api/v1/change-requests/api-client-revoke",
        json={"client_id": client_id, "reason": "twice"},
    )
    assert (again.status_code, again.json()["code"]) == (422, "client_not_active")


def test_client_names_are_unique_among_active_clients(env: Env) -> None:
    env.new_client("Scanner gateway")
    taken = env.as_(env.alice).post(
        "/api/v1/change-requests/api-client-create",
        json={"name": "Scanner gateway", "reason": "again"},
    )
    assert (taken.status_code, taken.json()["code"]) == (422, "client_name_taken")


def test_a_client_can_only_upload(env: Env) -> None:
    client_id, token = env.new_client()
    for method, url in [
        ("GET", "/api/v1/change-requests"),
        ("GET", "/api/v1/api-clients"),
        ("GET", "/api/v1/forms"),
        ("GET", "/api/v1/audit/verify"),
        ("POST", f"/api/v1/api-clients/{client_id}/token"),
    ]:
        response = env.machine(token, method, url)
        assert (response.status_code, response.json()["code"]) == (403, "forbidden"), url
    proposal = env.machine(
        token,
        "POST",
        "/api/v1/change-requests/api-client-create",
        json={"name": "x", "reason": "x"},
    )
    assert proposal.status_code == 403


@pytest.mark.parametrize(
    "header",
    [
        "Bearer ocr1.not-a-token",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "Bearer ocr1.ten_00000000000000000000000000000000.cli_00000000000000000000000000000000."
        + "A" * 43,
    ],
)
def test_a_bad_authorization_header_is_never_a_session(env: Env, header: str) -> None:
    env.as_(env.alice, Role.OPERATOR)  # a valid session is present as well
    response = env.client.post("/api/v1/batches", json={}, headers={"Authorization": header})
    assert (response.status_code, response.json()["code"]) == (401, "unauthenticated")


def test_wrong_secret_for_a_real_client_is_refused(env: Env) -> None:
    _, token = env.new_client()
    forged = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert env.machine(forged, "POST", "/api/v1/batches", json={}).status_code == 401


# ---------------------------------------------------------------- batches


def test_batch_upload_and_submit(env: Env, migrated: PgDatabase) -> None:
    operator = env.as_(env.alice, Role.OPERATOR)
    created = operator.post("/api/v1/batches", json={"form_hint": "demo_bank.aof_individual"})
    assert created.status_code == 201, created.text
    batch = created.json()
    assert (batch["channel"], batch["status"]) == ("upload", "open")
    sent = operator.post(
        f"/api/v1/batches/{batch['id']}/files",
        content=chunks(PDF),
        headers={"X-File-Name": quote("C:\\scans\\অ্যাকাউন্ট ১.pdf")},
    )
    assert sent.status_code == 201, sent.text
    upload = sent.json()
    assert (upload["status"], upload["size"], upload["reason"]) == ("received", len(PDF), None)
    assert "অ্যাকাউন্ট" not in sent.text
    intake: Intake = env.app.state.intake
    with tenant_scope(env.tenant):
        assert intake.original_name(UploadId.parse(upload["id"])) == "অ্যাকাউন্ট ১.pdf"
    submitted = operator.post(f"/api/v1/batches/{batch['id']}/submit")
    assert submitted.json()["status"] == "submitted"
    assert submitted.json()["submitted_at"] is not None
    late = operator.post(f"/api/v1/batches/{batch['id']}/files", content=PDF)
    assert (late.status_code, late.json()["code"]) == (409, "batch_closed")
    twice = operator.post(f"/api/v1/batches/{batch['id']}/submit")
    assert (twice.status_code, twice.json()["code"]) == (409, "batch_closed")
    detail = operator.get(f"/api/v1/batches/{batch['id']}").json()
    assert [u["id"] for u in detail["uploads"]] == [upload["id"]]
    assert detail["form_hint"] == "demo_bank.aof_individual"
    events = env.events(migrated)
    assert events.count("intake.upload_received") == 1
    assert events.count("intake.batch_submitted") == 1


def test_own_batches_are_listed_newest_first(env: Env) -> None:
    """What the Upload page shows after a refresh: the caller's own batches, without file names."""
    operator = env.as_(env.alice, Role.OPERATOR)
    created = []
    for _ in range(3):
        env.clock.advance(timedelta(minutes=1))
        created.append(operator.post("/api/v1/batches", json={}).json()["id"])
    sent = operator.post(
        f"/api/v1/batches/{created[1]}/files", content=PDF, headers={"X-File-Name": "rahim.pdf"}
    ).json()
    first = operator.get("/api/v1/batches", params={"limit": 2})
    assert [b["id"] for b in first.json()["items"]] == [created[2], created[1]]
    assert [b["uploads"] for b in first.json()["items"]] == [[], [sent]]
    assert (sent["status"], sent["pages"]) == ("received", [])
    assert "rahim" not in first.text
    rest = operator.get(
        "/api/v1/batches", params={"limit": 2, "cursor": first.json()["next_cursor"]}
    ).json()
    assert ([b["id"] for b in rest["items"]], rest["next_cursor"]) == ([created[0]], None)
    forged = operator.get("/api/v1/batches", params={"cursor": encode_cursor(("x", "y"))})
    assert (forged.status_code, forged.json()["code"]) == (400, "invalid_cursor")

    _, token = env.new_client()
    assert env.machine(token, "GET", "/api/v1/batches").json()["items"] == []
    assert env.as_(env.bob, Role.OPERATOR).get("/api/v1/batches").json()["items"] == []
    env.people.who = (TenantId.new(), env.alice, Role.OPERATOR, 1)
    assert env.client.get("/api/v1/batches").json()["items"] == []


def test_too_large_files_are_recorded_as_refused(env: Env) -> None:
    small = Intake(
        env.engine,
        env.store,
        PostgresJobQueue(env.engine, env.clock),
        env.cipher,
        env.clock,
        IntakeLimits(max_file_bytes=1000),
    )
    env.app.state.intake = small
    operator = env.as_(env.alice, Role.OPERATOR)
    batch = operator.post("/api/v1/batches", json={}).json()
    declared = operator.post(f"/api/v1/batches/{batch['id']}/files", content=PDF)
    assert (declared.status_code, declared.json()["code"]) == (413, "content_too_large")
    streamed = operator.post(f"/api/v1/batches/{batch['id']}/files", content=chunks(PDF))
    assert streamed.status_code == 201
    assert (streamed.json()["status"], streamed.json()["reason"]) == ("rejected", "file_too_large")


def test_pending_pages_quota(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> None:
    env = Env(app_engine, owner_engine, tmp_path, max_pending_pages=2)
    operator = env.as_(env.alice, Role.OPERATOR)
    batch = operator.post("/api/v1/batches", json={}).json()
    url = f"/api/v1/batches/{batch['id']}/files"
    assert operator.post(url, content=PDF).status_code == 201
    assert operator.post(url, content=PDF).status_code == 201
    full = operator.post(url, content=PDF)
    assert (full.status_code, full.json()["code"]) == (429, "quota_exceeded")
    assert full.headers["Retry-After"] == "300"
    other = Env(app_engine, owner_engine, tmp_path / "other", max_pending_pages=2)
    other_operator = other.as_(other.alice, Role.OPERATOR)
    other_batch = other_operator.post("/api/v1/batches", json={}).json()
    assert (
        other_operator.post(f"/api/v1/batches/{other_batch['id']}/files", content=PDF).status_code
        == 201
    )


def test_upload_rate_limit_per_principal(
    app_engine: Engine, owner_engine: Engine, tmp_path: Path
) -> None:
    env = Env(app_engine, owner_engine, tmp_path, upload_limiter=TokenBucketLimiter(1, 2))
    operator = env.as_(env.alice, Role.OPERATOR)
    batch = operator.post("/api/v1/batches", json={}).json()
    url = f"/api/v1/batches/{batch['id']}/files"
    assert [operator.post(url, content=PDF).status_code for _ in range(3)] == [201, 201, 429]
    colleague = env.as_(env.bob, Role.OPERATOR)  # their own limit, in their own batch
    theirs = colleague.post("/api/v1/batches", json={}).json()
    assert colleague.post(f"/api/v1/batches/{theirs['id']}/files", content=PDF).status_code == 201


def test_roles_without_upload_permission_are_refused(env: Env) -> None:
    for role in (Role.AUDITOR, Role.CONFIG_ADMIN):
        response = env.as_(env.alice, role).post("/api/v1/batches", json={})
        assert response.status_code == 403, role


def test_unknown_and_malformed_batch_ids_are_not_found(env: Env) -> None:
    operator = env.as_(env.alice, Role.OPERATOR)
    for batch_id in (str(BatchId.new()), "bat_nope", "x"):
        response = operator.get(f"/api/v1/batches/{batch_id}")
        assert (response.status_code, response.json()["code"]) == (404, "not_found")
        sent = operator.post(f"/api/v1/batches/{batch_id}/files", content=PDF)
        assert (sent.status_code, sent.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("scan.pdf", "scan.pdf"),
        ("..%2F..%2Fetc%2Fpasswd", "passwd"),
        ("C%3A%5Cscans%5Cform.tif", "form.tif"),
        ("bad%00name%0A.pdf", "badname.pdf"),
        ("%2F", None),
        ("%E0%A6", "�"),
        ("a" * 400, "a" * 255),
    ],
)
def test_file_names_are_cleaned(header: str | None, expected: str | None) -> None:
    assert file_name(header) == expected


# ---------------------------------------------------------------- tenants


def test_another_tenant_sees_and_decides_nothing(
    env: Env, app_engine: Engine, owner_engine: Engine, tmp_path: Path
) -> None:
    client_id, _ = env.new_client()
    pending = (
        env.as_(env.alice)
        .post(
            "/api/v1/change-requests/api-client-rotate",
            json={"client_id": client_id, "reason": "Yearly rotation"},
        )
        .json()
    )
    batch = env.as_(env.alice, Role.OPERATOR).post("/api/v1/batches", json={}).json()
    other = TenantId.new()
    bootstrap(owner_engine, env.clock, other, [ADMINS])
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert covered
    for method, path in sorted(covered):
        url = (
            path.replace("{change_id}", pending["id"])
            .replace("{client_id}", client_id)
            .replace("{batch_id}", batch["id"])
        )
        role = Role.OPERATOR if "/batches/" in path else Role.SYSTEM_ADMIN
        env.people.who = (other, UserId.new(), role, 1)
        body = {"note": "x"} if path.endswith("/reject") else None
        kwargs: dict[str, Any] = {"content": PDF} if path.endswith("/files") else {"json": body}
        response = env.client.request(method, url, **kwargs)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    detail = env.as_(env.alice, Role.OPERATOR).get(f"/api/v1/batches/{batch['id']}").json()
    assert (detail["status"], detail["uploads"]) == ("open", [])


def test_a_batch_belongs_to_its_creator(env: Env) -> None:
    """ASVS V8.2.2 (internal review, finding 1): another uploader of the same tenant, person or API
    client, finds nobody else's batch: not to read, not to add a file, not to submit."""
    alice = env.as_(env.alice, Role.OPERATOR)
    batch = alice.post("/api/v1/batches", json={}).json()["id"]
    assert alice.post(f"/api/v1/batches/{batch}/files", content=PDF).status_code == 201
    _, token = env.new_client()
    for request in (
        lambda: env.as_(env.bob, Role.OPERATOR).get(f"/api/v1/batches/{batch}"),
        lambda: env.as_(env.bob, Role.OPERATOR).post(f"/api/v1/batches/{batch}/files", content=PDF),
        lambda: env.as_(env.bob, Role.OPERATOR).post(f"/api/v1/batches/{batch}/submit"),
        lambda: env.machine(token, "GET", f"/api/v1/batches/{batch}"),
        lambda: env.machine(token, "POST", f"/api/v1/batches/{batch}/files", content=PDF),
        lambda: env.machine(token, "POST", f"/api/v1/batches/{batch}/submit"),
    ):
        refused = request()
        assert (refused.status_code, refused.json()["code"]) == (404, "not_found")
    mine = env.as_(env.alice, Role.OPERATOR)
    assert len(mine.get(f"/api/v1/batches/{batch}").json()["uploads"]) == 1  # nothing added
    assert mine.post(f"/api/v1/batches/{batch}/submit").json()["status"] == "submitted"
