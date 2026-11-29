"""Webhook destinations on PostgreSQL (ADR 0032): four eyes, the signing secret picked up once
by the maker, rotation, and signed deliveries to a local HTTPS receiver. Synthetic data only."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from ocricr.core.clock import FakeClock
from ocricr.core.ids import TenantId, UserId
from ocricr.core.jobs import RetryableJobError
from ocricr.core.permissions import Role
from ocricr.core.schemas.result import DocumentResult
from ocricr.export.api import WebhookExporter

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from ..export.receiver import Authority, Receiver, receiving
from .test_change_requests import ADMINS
from .test_export import Config, Exports

MODULE = "db/test_webhooks.py"


class Hooks:
    def __init__(self, engine: Engine, owner: Engine, root: Path, receiver: Receiver, ca: Path):
        clock_holder: list[FakeClock] = []

        class _Clock:
            def now(self) -> Any:
                return clock_holder[0].now()

        hosts = (f"localhost:{receiver.port}",)
        webhook = WebhookExporter(hosts, _Clock(), ca_file=ca, timeout=5.0)
        env = Exports(engine, root, hosts, [webhook])
        clock_holder.append(env.clock)
        self.config = Config(engine, owner, root, env)
        self.env, self.receiver = env, receiver

    def create(self, **body: Any) -> dict[str, Any]:
        self.config.change(
            "destination-create", name="CBS", kind="webhook", url=self.receiver.url, **body
        )
        (destination,) = self.config.destinations()
        return destination

    def pick_up(self, destination_id: str, user: UserId | None = None, minutes: int = 1) -> Any:
        client = self.config.as_(user or self.config.maker, minutes=minutes)
        return client.post(f"/api/v1/export-destinations/{destination_id}/secret")


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    directory = tmp_path_factory.mktemp("pki")
    bank = Authority.make(directory, "bank-ca")
    return bank.pem.cert, bank.issue(directory, "receiver", server=True)


@pytest.fixture
def hooks(
    app_engine: Engine, owner_engine: Engine, tmp_path: Path, pki: tuple[Path, Any]
) -> Iterator[Hooks]:
    ca, server = pki
    with receiving(server) as receiver:
        yield Hooks(app_engine, owner_engine, tmp_path, receiver, ca)


def verify(secret: str, headers: dict[str, str], body: bytes) -> bool:
    fields = dict(part.split("=", 1) for part in headers["x-ocricr-signature"].split(","))
    message = f"{fields['t']}.{headers['idempotency-key']}.".encode() + body
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(fields["v1"], expected)


def audit(db: PgDatabase, tenant: TenantId) -> list[str]:
    with db.admin.begin() as conn:
        rows = conn.execute(
            text("SELECT event_type FROM core_audit_events WHERE tenant_id = :t ORDER BY seq"),
            {"t": tenant.uuid},
        )
        return [r[0] for r in rows]


def test_the_signing_secret_goes_once_to_the_maker(hooks: Hooks, migrated: PgDatabase) -> None:
    destination = hooks.create(mutual_tls=False)
    assert (destination["kind"], destination["url"], destination["folder"]) == (
        "webhook",
        hooks.receiver.url,
        None,
    )
    assert destination["secret_pickup_until"] is not None
    checker = hooks.pick_up(destination["id"], hooks.config.checker)
    assert (checker.status_code, checker.json()["code"]) == (403, "only_maker_can_pick_up")
    stale = hooks.pick_up(destination["id"], minutes=30)
    assert (stale.status_code, stale.json()["code"]) == (401, "reauthentication_required")
    picked = hooks.pick_up(destination["id"])
    assert picked.status_code == 200
    assert picked.json()["secret"].startswith("whsec1_")
    assert picked.headers["cache-control"] == "no-store"
    again = hooks.pick_up(destination["id"])
    assert (again.status_code, again.json()["code"]) == (410, "secret_already_picked_up")
    assert hooks.config.destinations()[0]["secret_pickup_until"] is None
    assert audit(migrated, hooks.env.tenant).count("admin.webhook_secret_picked_up") == 1


def test_an_unpicked_secret_expires(hooks: Hooks) -> None:
    destination = hooks.create()
    hooks.env.clock.advance(timedelta(hours=24, minutes=1))
    late = hooks.pick_up(destination["id"])
    assert (late.status_code, late.json()["code"]) == (410, "secret_pickup_expired")


def test_documents_are_posted_signed_and_exported(hooks: Hooks) -> None:
    destination = hooks.create()
    secret = hooks.pick_up(destination["id"]).json()["secret"]
    document_id = hooks.env.verified()
    hooks.env.export(document_id)
    (request,) = hooks.receiver.requests
    assert verify(secret, request.headers, request.body)
    assert not verify(secret + "x", request.headers, request.body)
    result = DocumentResult.model_validate(json.loads(request.body))
    assert result.document_id == document_id
    (delivery,) = hooks.env.deliveries(document_id)
    assert request.headers["idempotency-key"] == str(delivery.id)
    assert (delivery.status, delivery.response_status) == ("delivered", 200)
    assert delivery.payload_sha256 == hashlib.sha256(request.body).hexdigest()
    assert delivery.target == f"https://localhost:{hooks.receiver.port}/hooks/ocr"
    assert hooks.env.doc_state(document_id) == ("exported", None)


def test_a_receiver_error_is_kept_in_the_receipt_and_retried(hooks: Hooks) -> None:
    hooks.create()
    hooks.receiver.status = 503
    document_id = hooks.env.verified()
    with pytest.raises(RetryableJobError) as failed:
        hooks.env.export(document_id)
    assert str(failed.value.reason) == "webhook_server_error"
    (delivery,) = hooks.env.deliveries(document_id)
    assert (delivery.status, delivery.response_status, delivery.reason) == (
        "failed",
        503,
        "webhook_server_error",
    )
    hooks.receiver.status = 200
    hooks.env.export(document_id, attempt=2)
    first, second = hooks.receiver.requests
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    assert first.body == second.body
    assert hooks.env.doc_state(document_id)[0] == "exported"


def test_rotation_replaces_the_secret_at_once(hooks: Hooks) -> None:
    destination = hooks.create()
    old = hooks.pick_up(destination["id"]).json()["secret"]
    hooks.config.change("destination-rotate-secret", destination_id=destination["id"])
    new = hooks.pick_up(destination["id"]).json()["secret"]
    assert new != old
    document_id = hooks.env.verified()
    hooks.env.export(document_id)
    (request,) = hooks.receiver.requests
    assert verify(new, request.headers, request.body)
    assert not verify(old, request.headers, request.body)


def test_webhook_settings_are_checked(hooks: Hooks) -> None:
    for body, code in (
        ({"url": "http://localhost/hook"}, "invalid_request"),
        ({"url": "https://cbs.bank.local/hook"}, "webhook_host_not_allowed"),
        ({"url": hooks.receiver.url, "folder": "x"}, "invalid_request"),
        ({}, "invalid_request"),
    ):
        refused = hooks.config.propose("destination-create", name="X", kind="webhook", **body)
        assert (refused.status_code, refused.json()["code"]) == (422, code), body
    fd = hooks.config.propose("destination-create", name="F", folder="f", mutual_tls=True)
    assert fd.status_code == 422
    hooks.config.change("destination-create", name="F", folder="f")
    (file_drop,) = hooks.config.destinations()
    not_webhook = hooks.config.propose("destination-rotate-secret", destination_id=file_drop["id"])
    assert (not_webhook.status_code, not_webhook.json()["code"]) == (
        422,
        "destination_not_webhook",
    )
    kind = hooks.config.propose(
        "destination-update",
        destination_id=file_drop["id"],
        name="F",
        kind="webhook",
        url=hooks.receiver.url,
    )
    assert (kind.status_code, kind.json()["code"]) == (422, "destination_kind_fixed")


def test_another_tenant_picks_up_and_decides_nothing(hooks: Hooks, owner_engine: Engine) -> None:
    from ocricr.admin.api import bootstrap

    destination = hooks.create()
    pending = hooks.config.propose(
        "destination-rotate-secret", destination_id=destination["id"]
    ).json()
    other = TenantId.new()
    bootstrap(owner_engine, hooks.env.clock, other, [ADMINS])
    hooks.env.people.who = (other, hooks.config.maker, Role.CONFIG_ADMIN, 1)
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 4
    for method, path in sorted(covered):
        url = path.replace("{change_id}", pending["id"]).replace(
            "{destination_id}", destination["id"]
        )
        body = {"note": "x"} if path.endswith("/reject") else None
        response = hooks.env.client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    assert hooks.pick_up(destination["id"]).status_code == 200  # still there for its maker
