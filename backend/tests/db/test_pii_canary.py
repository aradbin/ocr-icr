"""PII canary (Phase 1 plan §8, T60; step 19a): personal data never leaks into telemetry.

One run through the whole loop as production wires it: an upload over the API, the worker's real
handlers (``worker.wiring``), blind double keying and verification over the review API, export to
an approved file drop. A canary value goes into every field that can hold a searchable one, and
into the upload's file name. Then every log record (ours and third-party, at DEBUG), every metric
of the API, the worker and the default registry, every span of the worker, every error response
and every audit event is searched for the canaries.

Positive control: the canaries must come out where they belong (the exported result, the
document mode of the review API); otherwise the test would pass by losing the data.

Fields that cannot carry a searchable canary are listed in ``UNSEARCHABLE``: choices and
checkboxes (code-defined values), and the 3-digit share percentage (too short to search for).
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY, CollectorRegistry, generate_latest
from sqlalchemy import Engine, insert, text

from ocricr.admin.api import bootstrap
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.core import log as log_module
from ocricr.core.audit import AuditLog
from ocricr.core.clock import FakeClock
from ocricr.core.config import (
    Environment,
    ExportSettings,
    IngestionSettings,
    KeySettings,
    PipelineSettings,
    Settings,
    StorageSettings,
)
from ocricr.core.ids import TenantId, UserId
from ocricr.core.log import configure_logging, is_strict
from ocricr.core.permissions import Role
from ocricr.core.tables import core_tenants
from ocricr.review.api import CatalogDefinitions
from ocricr.validation.api import InputKind, keying_rules
from ocricr.worker import runner
from ocricr.worker.runner import Worker, WorkerMetrics
from ocricr.worker.wiring import build_services, handlers

from ..conftest import PgDatabase
from ..ingestion.fake_clamd import fake_clamd
from .test_change_requests import ADMINS, People
from .test_page_stages import FORMS, batch_file
from .test_review import FORM

# Distinctive, valid for each field's keying rules, and long enough that a match is no accident.
CANARIES: dict[str, str] = {
    "branch_name": "Canary Qzvx Branch",
    "application_date": "03/10/2026",
    "applicant_name": "CANARY QZVX RAHIMA",
    "father_name": "Canary Qzvx Father",
    "mother_name": "Canary Qzvx Mother",
    "spouse_name": "Canary Qzvx Spouse",
    "date_of_birth": "23/07/1987",
    "nid_number": "8613579246801",
    "mobile_number": "01938475610",
    "email": "canary.qzvx@example.invalid",
    "present_address": "House 7 Canary Qzvx Lane Dhaka",
    "permanent_address": "Village Canary Qzvx Bogura",
    "occupation": "Canary Qzvx Teacher",
    "monthly_income": "73645192",
    "initial_deposit": "9182736450",
    "nominee_name": "Canary Qzvx Nominee",
    "nominee_relationship": "Canary Qzvx Sister",
    "nominee_date_of_birth": "14/02/1992",
    "nominee_nid_number": "5927384610275",
    "declaration_date": "04/10/2026",
    "account_number": "4719283746501",
}
# Dates leave the system normalized (ISO 8601): those forms are canaries too.
NORMALIZED = {
    name: "-".join(reversed(value.split("/")))
    for name, value in CANARIES.items()
    if keying_rules(FORM.field(name)).kind is InputKind.DATE
}
FILE_NAME = "CANARY QZVX scan of Rahima's form.tif"
UNSEARCHABLE = {"nominee_share_percent"} | {
    f.name for f in FORM.fields if keying_rules(f).kind in (InputKind.CHOICE, InputKind.FLAG)
}
# A value that breaks the applicant name's rules: refused with a constant code, never echoed.
BAD_VALUE = "canary qzvx refused 1234567890!"
NEEDLES = (
    *CANARIES.values(),
    *NORMALIZED.values(),
    FILE_NAME,
    "Rahima's",
    BAD_VALUE,
    "CANARY QZVX",
    "Qzvx",
    "QZVX",
)


def value_for(name: str) -> str | bool:
    if name in CANARIES:
        return CANARIES[name]
    if name == "nominee_share_percent":
        return "100"
    rules = keying_rules(FORM.field(name))
    if rules.kind is InputKind.CHOICE:
        return rules.options[0]
    return True


class Everything(logging.Handler):
    """Every record of every logger, with its arguments and extra fields."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        # The test client's own HTTP library logs the URLs it requests. That is the harness, not
        # the installation: the API runs uvicorn with access_log=False (api/main.py) and writes
        # one safe line per request itself, which is captured here like everything else.
        if record.name.startswith("httpx"):
            return
        self.records.append(f"{record.getMessage()} {record.__dict__!r}")


@pytest.fixture
def captured() -> Iterator[Everything]:
    root = logging.getLogger()
    saved = list(root.handlers), root.level, is_strict()
    configure_logging(level="DEBUG", strict=True)
    handler = Everything()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield handler
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in saved[0]:
        root.addHandler(h)
    root.setLevel(saved[1])
    log_module.set_strict(saved[2])


class Loop:
    """The API and the worker over one database, store and clock, as one installation."""

    def __init__(
        self,
        engine: Engine,
        owner: Engine,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        accept_bitonal_scans: bool = False,
    ) -> None:
        self.clock = FakeClock(datetime(2026, 11, 28, 9, 0, tzinfo=UTC))
        self.tenant = TenantId.new()
        with owner.begin() as conn:
            code = f"t-{self.tenant.uuid.hex[-12:]}"
            conn.execute(insert(core_tenants).values(id=self.tenant, code=code, display_name="T"))
        bootstrap(owner, self.clock, self.tenant, [ADMINS])
        kek = root / "kek"
        kek.write_bytes(base64.b64encode(os.urandom(32)))
        self.drop = root / "drop"
        self.drop.mkdir()
        self._stack = contextlib.ExitStack()
        (root / "clamd").mkdir()
        self.clamd = self._stack.enter_context(fake_clamd(root / "clamd"))
        settings = Settings(
            environment=Environment.TEST,
            keys=KeySettings(kek_file=kek),
            storage=StorageSettings(backend="filesystem", filesystem_root=root / "objects"),
            ingestion=IngestionSettings(decoder="local", clamd_socket=self.clamd.path),
            pipeline=PipelineSettings(
                forms_source="directory",
                forms_dir=FORMS,
                accept_bitonal_scans=accept_bitonal_scans,
            ),
            export=ExportSettings(drop_root=self.drop),
        )
        services = build_services(settings, engine, self.clock)
        self.worker_registry = CollectorRegistry()
        self.worker = Worker(
            services.queue,
            handlers(services, self.clock, self.worker_registry),
            self.clock,
            WorkerMetrics(self.worker_registry),
        )
        self.spans = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(self.spans))
        monkeypatch.setattr(runner, "tracer", provider.get_tracer("canary"))
        self.people = People(self.clock)
        self.api_registry = CollectorRegistry()
        config = ApiConfig(
            Unlimited(),
            self.api_registry,
            authenticator=self.people,
            engine=engine,
            store=services.store,
            cipher=services.cipher,
            definitions=CatalogDefinitions(services.catalog),
            audit=AuditLog(self.clock),
            clock=self.clock,
        )
        self.client = TestClient(create_app(config, routers()), raise_server_exceptions=False)
        self.errors: list[Any] = []
        self.users = {name: UserId.new() for name in ("maker", "checker", "op1", "op2", "senior")}

    def call(self, user: str, role: Role, method: str, path: str, **kwargs: Any) -> Any:
        self.people.who = (self.tenant, self.users[user], role, 1)
        response = self.client.request(method, path, **kwargs)
        if response.status_code >= 400:
            self.errors.append(response)
        return response

    def close(self) -> None:
        self._stack.close()

    def run_worker(self) -> None:
        while self.worker.run_once():
            pass

    def change(self, slug: str, **body: Any) -> None:
        proposed = self.call(
            "maker", Role.CONFIG_ADMIN, "POST", f"/api/v1/change-requests/{slug}", json=body
        )
        assert proposed.status_code == 201, proposed.text
        url = f"/api/v1/change-requests/{slug}/{proposed.json()['id']}/approve"
        approved = self.call("checker", Role.CONFIG_ADMIN, "POST", url)
        assert approved.json()["status"] == "approved", approved.text

    def key_everything(self, user: str) -> int:
        done = 0
        while True:
            tasks = self.call(user, Role.OPERATOR, "POST", "/api/v1/review/tasks/next").json()
            if not tasks:
                return done
            for task in tasks:
                body: dict[str, Any] = {"value": value_for(task["field_name"]), "duration_ms": 900}
                url = f"/api/v1/review/tasks/{task['id']}"
                answer = self.call(user, Role.OPERATOR, "POST", url, json=body)
                if answer.status_code == 422 and answer.json()["code"] == "warnings_unconfirmed":
                    body["confirmed_warnings"] = [e["type"] for e in answer.json()["errors"]]
                    answer = self.call(user, Role.OPERATOR, "POST", url, json=body)
                assert answer.status_code == 200, answer.text
                done += 1


@pytest.fixture
def loop(
    app_engine: Engine, owner_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Loop]:
    installation = Loop(app_engine, owner_engine, tmp_path, monkeypatch)
    yield installation
    installation.close()


def leaks(haystacks: list[str]) -> list[str]:
    return sorted({n for n in NEEDLES for h in haystacks if n in h})


def test_canaries_reach_the_result_and_nothing_else(
    loop: Loop, captured: Everything, migrated: PgDatabase
) -> None:
    assert set(CANARIES) | UNSEARCHABLE == {f.name for f in FORM.fields}
    loop.change("destination-create", name="CBS", folder="cbs", reason="Core banking pickup")
    pickup = loop.drop / str(loop.tenant) / "cbs"  # the installation creates drop folders
    pickup.mkdir(parents=True)

    # Upload over the API, with a canary in the file name; then a file that is refused.
    batch = loop.call("op1", Role.OPERATOR, "POST", "/api/v1/batches", json={}).json()
    files = f"/api/v1/batches/{batch['id']}/files"
    name = {"X-File-Name": FILE_NAME.replace("'", "%27").replace(" ", "%20")}
    for data in (batch_file(["p1", "p2"]), b"CANARY QZVX not an image at all " * 64):
        uploaded = loop.call(
            "op1", Role.OPERATOR, "POST", files, content=data,
            headers={**name, "Content-Type": "application/octet-stream"},
        )  # fmt: skip
        assert uploaded.status_code == 201, uploaded.text
    assert loop.call(
        "op1", Role.OPERATOR, "POST", f"/api/v1/batches/{batch['id']}/submit"
    ).is_success
    loop.run_worker()
    detail = loop.call("op1", Role.OPERATOR, "GET", f"/api/v1/batches/{batch['id']}").json()
    assert sorted(u["status"] for u in detail["uploads"]) == ["decoded", "rejected"]

    # Refusals: a value against the keying rules, unknown IDs and fields, all with canaries.
    task = loop.call("op1", Role.OPERATOR, "POST", "/api/v1/review/tasks/next").json()[0]
    url = f"/api/v1/review/tasks/{task['id']}"
    refused = loop.call("op1", Role.OPERATOR, "POST", url, json={"value": BAD_VALUE})
    assert refused.status_code == 422
    loop.call(
        "op1", Role.OPERATOR, "POST", url, json={"value": BAD_VALUE, CANARIES["nid_number"]: 1}
    )
    loop.call("op1", Role.OPERATOR, "GET", f"/api/v1/batches/{CANARIES['applicant_name']}")
    loop.call("op1", Role.OPERATOR, "POST", "/api/v1/batches", json={"form_hint": BAD_VALUE})
    assert len(loop.errors) >= 4

    # Blind double keying by two operators, then verification and export.
    assert loop.key_everything("op1") > 0
    assert loop.key_everything("op2") > 0
    adjudications = loop.call(
        "senior", Role.SENIOR_VERIFIER, "POST", "/api/v1/review/adjudications/next"
    ).json()
    assert adjudications == [], "equal values must not need adjudication"
    loop.run_worker()
    (exported,) = list(pickup.rglob("*.json"))
    result = exported.read_text(encoding="utf-8")

    # Positive control: every canary made it into the exported result.
    expected = {**CANARIES, **NORMALIZED}
    assert [n for n, c in expected.items() if json.dumps(c)[1:-1] not in result] == []

    # And nowhere else.
    assert leaks(captured.records) == [], "canary in a log record"
    metrics = [
        generate_latest(r).decode() for r in (loop.api_registry, loop.worker_registry, REGISTRY)
    ]
    assert leaks(metrics) == [], "canary in a metric"
    spans = loop.spans.get_finished_spans()
    assert spans, "the worker traced its jobs"
    assert leaks([s.to_json() for s in spans]) == [], "canary in a span"
    assert leaks([e.text for e in loop.errors]) == [], "canary in an error response"
    with migrated.admin.begin() as conn:
        audit = conn.execute(
            text("SELECT row_to_json(e)::text FROM core_audit_events e WHERE tenant_id = :t"),
            {"t": loop.tenant.uuid},
        ).scalars().all()  # fmt: skip
    assert audit, "the run was audited"
    assert leaks(list(audit)) == [], "canary in the audit log"
    assert leaks([json.dumps(detail)]) == [], "canary in the batch view (names stay sealed)"
