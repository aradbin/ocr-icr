"""Export on PostgreSQL (ADR 0032): verified documents to file-drop destinations, receipts,
retries and the exception queue; destinations through maker-checker. Synthetic data only."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, insert, select, text, update

from ocricr.admin.api import ApiClients, bootstrap, bundle_from_directory
from ocricr.admin.destinations import check_drop_folder
from ocricr.admin.tables import admin_export_destinations
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.auth import ApiClientAuthenticator, CombinedAuthenticator
from ocricr.api.ratelimit import Unlimited
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import ChangeRequestId, DestinationId, DocumentId, JobId, TenantId, UserId
from ocricr.core.jobs import JobContext, RetryableJobError
from ocricr.core.permissions import Role
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.schemas.result import DocumentResult, HumanActor, RuleActor
from ocricr.core.tables import core_tenants
from ocricr.core.tenancy import tenant_scope
from ocricr.export.api import Exporter, ExportHandler, FileDropExporter, Results
from ocricr.export.tables import export_deliveries
from ocricr.pipeline.api import EXPORT_JOB, PageRegistry, retry_document
from ocricr.pipeline.tables import pipeline_stage_runs

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_change_requests import ADMINS, People
from .test_review import DOUBLE, FORM, Env, Fixed

MODULE = "db/test_export.py"
FORM_DIR = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"


class Exports(Env):
    def __init__(
        self,
        engine: Engine,
        root: Path,
        webhook_hosts: tuple[str, ...] = (),
        exporters: Sequence[Exporter] = (),
    ) -> None:
        (root / "objects").mkdir()
        super().__init__(engine, root / "objects", lambda: 1.0)
        self.drop = root / "drop"
        (self.drop / str(self.tenant)).mkdir(parents=True)
        self.results = Results(self.lifecycle, PageRegistry(self.clock), self.cipher, Fixed(FORM))
        self.handler = ExportHandler(
            engine,
            self.lifecycle,
            self.results,
            [FileDropExporter(self.drop), *exporters],
            self.clock,
            self.audit,
            CollectorRegistry(),
        )
        self.people = People(self.clock)
        config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=CombinedAuthenticator(
                self.people,
                ApiClientAuthenticator(ApiClients(engine, self.cipher, self.clock, self.audit)),
            ),
            engine=engine,
            store=self.store,
            cipher=self.cipher,
            audit=self.audit,
            clock=self.clock,
            webhook_hosts=webhook_hosts,
            definitions=Fixed(FORM),
        )
        self.client = TestClient(create_app(config, routers()), raise_server_exceptions=False)

    def verified(self) -> DocumentId:
        document_id = self.document()
        self.key_all(self.alice)
        self.key_all(self.bob)
        assert self.state(document_id)[0] == "verified"
        return document_id

    def destination(self, **values: Any) -> DestinationId:
        destination_id = DestinationId.new()
        row = {
            "id": destination_id,
            "tenant_id": self.tenant,
            "name": f"dest {destination_id.uuid.hex[:8]}",
            "kind": "file_drop",
            "format": "json",
            "form_id": None,
            "required": True,
            "folder": "cbs",
            "csv_columns": [],
            "csv_dialect": "plain",
            "status": "active",
            "changed_by": ChangeRequestId.new(),
            "created_at": self.clock.now(),
            "updated_at": self.clock.now(),
            **values,
        }
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            conn.execute(insert(admin_export_destinations).values(row))
        return destination_id

    def export(
        self, document_id: DocumentId, attempt: int = 1, bulk: ChangeRequestId | None = None
    ) -> None:
        self.clock.advance(timedelta(seconds=1))
        payload: dict[str, Any] = {"document_id": document_id}
        if bulk is not None:
            payload["bulk"] = bulk
        ctx = JobContext(
            JobId.new(),
            EXPORT_JOB,
            self.tenant,
            payload,
            attempt,
            self.clock.now(),
        )
        with tenant_scope(self.tenant):
            self.handler.run(ctx)

    def dead_letter(self, document_id: DocumentId) -> None:
        ctx = JobContext(
            JobId.new(),
            EXPORT_JOB,
            self.tenant,
            {"document_id": document_id},
            10,
            self.clock.now(),
        )
        with tenant_scope(self.tenant):
            self.handler.on_dead_letter(ctx, SafeStr("drop_folder_unavailable"))

    def deliveries(self, document_id: DocumentId) -> list[Any]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            return list(
                conn.execute(
                    select(export_deliveries)
                    .where(export_deliveries.c.document_id == document_id)
                    .order_by(export_deliveries.c.id)
                ).all()
            )

    def by_destination(self, document_id: DocumentId, *destinations: DestinationId) -> list[Any]:
        found = {d.destination_id: d for d in self.deliveries(document_id)}
        return [found[d] for d in destinations]

    def doc_state(self, document_id: DocumentId) -> tuple[str, str | None]:
        with tenant_scope(self.tenant), tenant_transaction(self.engine) as conn:
            view = self.lifecycle.get(conn, document_id)
        return view.state.value, None if view.reason is None else str(view.reason)

    def folder(self, name: str = "cbs") -> Path:
        return self.drop / str(self.tenant) / name

    def as_(self, role: Role, user: UserId | None = None, minutes: int = 1) -> TestClient:
        self.people.who = (self.tenant, user or UserId.new(), role, minutes)
        return self.client


@pytest.fixture
def env(app_engine: Engine, tmp_path: Path) -> Exports:
    return Exports(app_engine, tmp_path)


def files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file()) if folder.exists() else []


def jobs(db: PgDatabase, document_id: DocumentId) -> list[tuple[str, str, int]]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT kind, idempotency_key, max_attempts FROM core_jobs "
                "WHERE idempotency_key LIKE :d ORDER BY enqueued_at"
            ),
            {"d": f"%:{document_id}%"},
        ).all()
    return [(r.kind, r.idempotency_key, r.max_attempts) for r in rows]


# ---------------------------------------------------------------- the export job


def test_verification_queues_the_export_job(env: Exports, migrated: PgDatabase) -> None:
    document_id = env.verified()
    assert (EXPORT_JOB, f"{EXPORT_JOB}:{document_id}", 10) in jobs(migrated, document_id)


def test_without_a_destination_nothing_leaves(env: Exports) -> None:
    document_id = env.verified()
    env.export(document_id)
    assert env.deliveries(document_id) == []
    assert env.doc_state(document_id) == ("verified", None)


def test_the_json_file_drop_carries_the_canonical_result(
    env: Exports, migrated: PgDatabase
) -> None:
    destination_id = env.destination()
    document_id = env.verified()
    env.export(document_id)
    (written,) = files(env.folder())
    (delivery,) = env.deliveries(document_id)
    assert written.name == f"{document_id}.{delivery.id}.json"
    body = written.read_bytes()
    assert (delivery.status, delivery.attempts, delivery.format) == ("delivered", 1, "json")
    assert delivery.payload_sha256 == hashlib.sha256(body).hexdigest()
    assert (delivery.payload_bytes, delivery.target) == (len(body), written.name)
    assert delivery.destination_id == destination_id
    assert delivery.required
    result = DocumentResult.model_validate(json.loads(body))
    assert result.state is DocumentState.VERIFIED
    assert result.document_id == document_id
    assert [f.name for f in result.fields] == [f.name for f in FORM.fields]
    finals = env.finals(document_id)
    for field in result.fields:
        assert field.final is not None
        assert field.final.normalized == finals[field.name][1], field.name
        expected = RuleActor if field.name in DOUBLE else HumanActor
        assert isinstance(field.final.produced_by, expected), field.name
        assert {r.action for r in field.reviews} == {"key"}
        assert len(field.reviews) == (2 if field.name in DOUBLE else 1)
    assert result.classification is not None
    assert result.classification.form_id == FORM.form_id
    assert env.doc_state(document_id) == ("exported", None)
    assert env.events(migrated).count("export.delivered") == 1
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        stages = conn.execute(
            select(pipeline_stage_runs.c.stage).where(
                pipeline_stage_runs.c.document_id == document_id
            )
        ).scalars()
        assert EXPORT_JOB in list(stages)
    env.export(document_id)  # a repeated job changes nothing
    assert len(files(env.folder())) == 1
    assert env.deliveries(document_id)[0].attempts == 1


def test_csv_and_optional_destinations(env: Exports) -> None:
    env.destination(name="CBS json")
    env.destination(
        name="Branch csv",
        folder="branch",
        format="csv",
        form_id=FORM.form_id,
        required=False,
        csv_columns=["nid_number", "applicant_name"],
        csv_dialect="excel",
    )
    env.destination(name="Other form", folder="other", form_id="some.other_form")
    document_id = env.verified()
    env.export(document_id)
    assert [d.status for d in env.deliveries(document_id)] == ["delivered", "delivered"]
    (sheet,) = files(env.folder("branch"))
    assert sheet.suffix == ".csv"
    lines = sheet.read_bytes().decode("utf-8-sig").splitlines()
    assert lines[0] == "document_id,form_id,form_version,verified_at,nid_number,applicant_name"
    assert lines[1].endswith(",1990123456789,RAHIM")
    assert files(env.folder("other")) == []
    assert env.doc_state(document_id)[0] == "exported"


def test_only_optional_destinations_leave_the_document_verified(env: Exports) -> None:
    env.destination(required=False)
    document_id = env.verified()
    env.export(document_id)
    assert [d.status for d in env.deliveries(document_id)] == ["delivered"]
    assert env.doc_state(document_id) == ("verified", None)


def test_failures_retry_then_reach_supervisors_and_resume_without_repeats(
    env: Exports, migrated: PgDatabase
) -> None:
    first = env.destination(name="A", folder="a")
    second = env.destination(name="B", folder="b")
    (env.drop / str(env.tenant) / "b").write_bytes(b"in the way")
    document_id = env.verified()
    with pytest.raises(RetryableJobError) as failed:
        env.export(document_id)
    assert str(failed.value.reason) == "drop_folder_unavailable"
    a, b = env.by_destination(document_id, first, second)
    assert (a.status, b.status, b.reason, b.attempts) == (
        "delivered",
        "failed",
        "drop_folder_unavailable",
        1,
    )
    assert b.payload_sha256 == a.payload_sha256  # same bytes were on their way
    assert env.doc_state(document_id)[0] == "verified"
    events = env.events(migrated)
    assert (events.count("export.delivered"), events.count("export.delivery_failed")) == (1, 1)

    env.dead_letter(document_id)  # out of retries
    assert env.doc_state(document_id) == ("failed", "export_failed")
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        resumed = retry_document(
            conn,
            PostgresJobQueue(env.engine, env.clock),
            env.lifecycle,
            PageRegistry(env.clock),
            env.tenant,
            document_id,
        )
    assert resumed is DocumentState.VERIFIED
    retries = [k for kind, k, _ in jobs(migrated, document_id) if kind == EXPORT_JOB]
    assert len(retries) == 2
    assert retries[1].startswith(f"{EXPORT_JOB}:{document_id}:retry-")

    (env.drop / str(env.tenant) / "b").unlink()
    env.export(document_id)
    a, b = env.by_destination(document_id, first, second)
    assert (a.status, a.attempts, b.status, b.attempts, b.reason) == (
        "delivered",
        1,
        "delivered",
        2,
        None,
    )
    assert len(files(env.folder("a"))) == 1
    assert env.doc_state(document_id) == ("exported", None)


def test_a_destination_disabled_meanwhile_is_cancelled(env: Exports) -> None:
    first = env.destination(name="A", folder="a")
    blocked = env.destination(name="B", folder="b")
    (env.drop / str(env.tenant) / "b").write_bytes(b"in the way")
    document_id = env.verified()
    with pytest.raises(RetryableJobError):
        env.export(document_id)
    with tenant_scope(env.tenant), tenant_transaction(env.engine) as conn:
        conn.execute(
            update(admin_export_destinations)
            .where(admin_export_destinations.c.id == blocked)
            .values(status="disabled")
        )
    env.export(document_id)
    a, b = env.by_destination(document_id, first, blocked)
    assert [(a.status, a.reason), (b.status, b.reason)] == [
        ("delivered", None),
        ("cancelled", "destination_disabled"),
    ]
    assert env.doc_state(document_id)[0] == "exported"


def test_receipts_cannot_be_deleted_by_the_application(env: Exports) -> None:
    env.destination()
    document_id = env.verified()
    env.export(document_id)
    with (
        pytest.raises(Exception, match="permission denied"),
        tenant_scope(env.tenant),
        tenant_transaction(env.engine) as conn,
    ):
        conn.execute(
            export_deliveries.delete().where(export_deliveries.c.document_id == document_id)
        )


# ---------------------------------------------------------------- receipts through the API


def test_supervisors_see_receipts_and_other_tenants_get_404(env: Exports) -> None:
    env.destination()
    document_id = env.verified()
    env.export(document_id)
    url = f"/api/v1/supervision/documents/{document_id}/deliveries"
    (receipt,) = env.as_(Role.SUPERVISOR).get(url).json()
    assert receipt["status"] == "delivered"
    assert len(receipt["payload_sha256"]) == 64
    assert receipt["target"].endswith(".json")
    assert env.as_(Role.OPERATOR).get(url).status_code == 403
    env.people.who = (TenantId.new(), UserId.new(), Role.SUPERVISOR, 1)
    other = env.client.get(url)
    assert (other.status_code, other.json()["code"]) == (404, "not_found")
    assert env.client.get("/api/v1/supervision/documents/x/deliveries").status_code == 404


# ---------------------------------------------------------------- destinations, four eyes


class Config:
    def __init__(
        self, engine: Engine, owner: Engine, root: Path, env: Exports | None = None
    ) -> None:
        self.env = env or Exports(engine, root)
        self.tenant = self.env.tenant
        with owner.begin() as conn:
            code = f"t-{self.tenant.uuid.hex[-12:]}"
            conn.execute(insert(core_tenants).values(id=self.tenant, code=code, display_name="T"))
        bootstrap(owner, self.env.clock, self.tenant, [ADMINS])
        self.maker, self.checker = UserId.new(), UserId.new()

    def as_(self, user: UserId, role: Role = Role.CONFIG_ADMIN, minutes: int = 1) -> TestClient:
        return self.env.as_(role, user, minutes)

    def propose(self, slug: str, **body: Any) -> Any:
        body.setdefault("reason", "Core banking pickup folder")
        return self.as_(self.maker).post(f"/api/v1/change-requests/{slug}", json=body)

    def change(self, slug: str, **body: Any) -> dict[str, Any]:
        proposed = self.propose(slug, **body)
        assert proposed.status_code == 201, proposed.text
        change: dict[str, Any] = proposed.json()
        url = f"/api/v1/change-requests/{slug}/{change['id']}/approve"
        approved = self.as_(self.checker).post(url)
        assert approved.json()["status"] == "approved", approved.text
        return change

    def destinations(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = (
            self.as_(self.checker, Role.AUDITOR).get("/api/v1/export-destinations").json()
        )
        return result

    def publish_form(self) -> None:
        upload = self.as_(self.maker).post(
            "/api/v1/forms",
            json={**bundle_from_directory(FORM_DIR).model_dump(), "reason": "AOF"},
        )
        assert upload.status_code == 201, upload.text
        url = f"/api/v1/change-requests/form-publish/{upload.json()['id']}/approve"
        assert self.as_(self.checker).post(url).json()["status"] == "approved"


@pytest.fixture
def config(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> Config:
    return Config(app_engine, owner_engine, tmp_path)


def test_destinations_change_only_with_four_eyes(config: Config) -> None:
    assert config.destinations() == []
    proposed = config.propose("destination-create", name="CBS", folder="cbs/aof").json()
    assert proposed["diff"]["create"]["folder"] == "cbs/aof"
    self_approval = config.as_(config.maker).post(
        f"/api/v1/change-requests/destination-create/{proposed['id']}/approve"
    )
    assert (self_approval.status_code, self_approval.json()["code"]) == (
        403,
        "maker_cannot_decide",
    )
    assert config.destinations() == []
    config.as_(config.checker).post(
        f"/api/v1/change-requests/destination-create/{proposed['id']}/approve"
    )
    (created,) = config.destinations()
    assert (created["kind"], created["format"], created["required"], created["status"]) == (
        "file_drop",
        "json",
        True,
        "active",
    )
    changed = config.change(
        "destination-update",
        destination_id=created["id"],
        name="CBS",
        folder="cbs/aof",
        required=False,
    )
    assert changed["diff"]["update"]["changes"] == {"required": {"from": True, "to": False}}
    unchanged = config.propose(
        "destination-update",
        destination_id=created["id"],
        name="CBS",
        folder="cbs/aof",
        required=False,
    )
    assert (unchanged.status_code, unchanged.json()["code"]) == (422, "nothing_to_change")
    config.change("destination-disable", destination_id=created["id"])
    assert config.destinations()[0]["status"] == "disabled"
    config.change("destination-create", name="CBS", folder="cbs/aof")  # reusable after disable


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"name": "CBS", "folder": "elsewhere"}, 422, "destination_name_taken"),
        ({"name": "Other", "folder": "cbs"}, 422, "destination_folder_overlaps"),
        ({"name": "Other", "folder": "CBS/aof/x"}, 422, "destination_folder_overlaps"),
        ({"name": "Other", "folder": "x", "form_id": "no.such_form"}, 422, "form_unknown"),
        ({"name": "Other"}, 422, "invalid_request"),
        ({"name": "Other", "folder": "x", "csv_dialect": "excel"}, 422, "invalid_request"),
        (
            {"name": "Other", "folder": "x", "format": "csv", "csv_columns": ["nid_number"]},
            422,
            "invalid_request",
        ),
        ({"name": "Other", "folder": "x", "kind": "webhook"}, 422, "invalid_request"),
        (
            {"name": "Other", "kind": "webhook", "url": "https://cbs.bank.local/hook"},
            422,
            "webhook_host_not_allowed",
        ),
    ],
)
def test_invalid_destinations_are_refused(
    config: Config, body: dict[str, Any], status: int, code: str
) -> None:
    config.change("destination-create", name="CBS", folder="cbs/aof")
    refused = config.propose("destination-create", **body)
    assert (refused.status_code, refused.json()["code"]) == (status, code)


def test_csv_columns_must_be_fields_of_the_published_form(config: Config) -> None:
    config.publish_form()
    base = {"name": "Sheet", "folder": "sheet", "format": "csv", "form_id": FORM.form_id}
    refused = config.propose("destination-create", **base, csv_columns=["no_such_field"])
    assert (refused.status_code, refused.json()["code"]) == (422, "csv_column_unknown")
    config.change("destination-create", **base, csv_columns=["nid_number", "applicant_name"])
    assert config.destinations()[0]["csv_columns"] == ["nid_number", "applicant_name"]


@pytest.mark.parametrize(
    "folder", ["/etc", "../other-tenant", "a/../b", ".hidden", "a//b", "a/b/c/d/e", "a\\b", ""]
)
def test_drop_folders_must_be_plain_relative_paths(config: Config, folder: str) -> None:
    with pytest.raises(ValueError, match="folder"):
        check_drop_folder(folder)
    assert config.propose("destination-create", name="Bad", folder=folder).status_code == 422


def test_only_config_admins_propose_and_approve(config: Config) -> None:
    for role in (Role.SYSTEM_ADMIN, Role.AUDITOR, Role.SUPERVISOR, Role.OPERATOR):
        refused = config.as_(config.maker, role).post(
            "/api/v1/change-requests/destination-create",
            json={"name": "X", "folder": "x", "reason": "x"},
        )
        assert refused.status_code == 403, role
    assert (
        config.as_(config.maker, Role.OPERATOR).get("/api/v1/export-destinations").status_code
        == 403
    )


def test_another_tenant_sees_and_decides_nothing(config: Config, owner_engine: Engine) -> None:
    config.change("destination-create", name="CBS", folder="cbs")
    pending = config.propose(
        "destination-disable", destination_id=config.destinations()[0]["id"]
    ).json()
    other = TenantId.new()
    bootstrap(owner_engine, config.env.clock, other, [ADMINS])
    config.env.people.who = (other, UserId.new(), Role.CONFIG_ADMIN, 1)
    assert config.env.client.get("/api/v1/export-destinations").json() == []
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 10
    for method, path in sorted(covered):
        if "{document_id}" in path:
            continue  # covered by test_supervisors_see_receipts_and_other_tenants_get_404
        url = path.replace("{change_id}", pending["id"])
        body = {"note": "x"} if path.endswith("/reject") else None
        response = config.env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert config.destinations()[0]["status"] == "active"
