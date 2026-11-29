"""The pull API on PostgreSQL (ADR 0032): a pull destination names an API client, which then
fetches verified results with receipts. Synthetic data only."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from ocricr.core.ids import DocumentId
from ocricr.core.permissions import Role
from ocricr.core.schemas.result import DocumentResult

from ..api.test_authorization import CROSS_TENANT_CASES
from ..conftest import PgDatabase
from .test_export import Config
from .test_review import FORM
from .test_webhooks import audit

MODULE = "db/test_pull.py"


class Pull:
    def __init__(self, engine: Engine, owner: Engine, root: Path) -> None:
        self.config = Config(engine, owner, root)
        self.env = self.config.env
        self.client_id, self.token = self.api_client()

    def api_client(self, name: str = "CBS pickup") -> tuple[str, str]:
        """Created by one system admin, approved by another, picked up by the first."""
        maker, checker = self.config.maker, self.config.checker
        body = {"name": name, "reason": "Core banking fetches results"}
        proposed = self.env.as_(Role.SYSTEM_ADMIN, maker).post(
            "/api/v1/change-requests/api-client-create", json=body
        )
        change = proposed.json()
        self.env.as_(Role.SYSTEM_ADMIN, checker).post(
            f"/api/v1/change-requests/api-client-create/{change['id']}/approve"
        )
        clients = self.env.as_(Role.SYSTEM_ADMIN, checker).get("/api/v1/api-clients").json()
        (client,) = [c for c in clients if c["name"] == name]
        token = self.env.as_(Role.SYSTEM_ADMIN, maker).post(
            f"/api/v1/api-clients/{client['id']}/token"
        )
        return client["id"], token.json()["token"]

    def pull_destination(self, **body: Any) -> str:
        self.config.change(
            "destination-create",
            **{"name": "CBS pull", "kind": "pull", "api_client_id": self.client_id, **body},
        )
        found: str = next(
            d["id"]
            for d in self.config.destinations()
            if d["kind"] == "pull" and d["status"] == "active"
        )
        return found

    def machine(self, url: str, token: str | None = None) -> Any:
        self.env.people.who = None
        headers = {"Authorization": f"Bearer {token or self.token}"}
        return self.env.client.get(url, headers=headers)


@pytest.fixture
def p(app_engine: Engine, owner_engine: Engine, tmp_path: Path) -> Pull:
    return Pull(app_engine, owner_engine, tmp_path)


def test_without_a_pull_destination_a_client_may_only_upload(p: Pull) -> None:
    document_id = p.env.verified()
    assert p.machine("/api/v1/exports/feed").status_code == 403
    assert p.machine(f"/api/v1/documents/{document_id}/result").status_code == 403


def test_the_client_fetches_what_was_verified_for_it(p: Pull, migrated: PgDatabase) -> None:
    p.pull_destination()
    document_id = p.env.verified()
    p.env.export(document_id)  # plans the pull delivery; nothing is pushed
    assert p.env.doc_state(document_id)[0] == "verified"
    feed = p.machine("/api/v1/exports/feed").json()
    (item,) = feed["items"]
    assert (item["document_id"], item["format"], item["form_id"]) == (
        str(document_id),
        "json",
        FORM.form_id,
    )
    fetched = p.machine(f"/api/v1/documents/{document_id}/result")
    assert fetched.status_code == 200
    assert fetched.headers["content-type"].startswith("application/json")
    assert fetched.headers["cache-control"] == "no-store"
    assert fetched.headers["x-ocricr-delivery"] == item["delivery_id"]
    digest = hashlib.sha256(fetched.content).hexdigest()
    assert fetched.headers["x-ocricr-content-sha256"] == digest
    result = DocumentResult.model_validate(json.loads(fetched.content))
    assert result.document_id == document_id
    (delivery,) = p.env.deliveries(document_id)
    assert (delivery.status, delivery.attempts, delivery.payload_sha256) == ("delivered", 1, digest)
    assert (delivery.target, delivery.response_status) == (f"api_client:{p.client_id}", 200)
    assert p.env.doc_state(document_id)[0] == "exported"
    assert p.machine("/api/v1/exports/feed").json()["items"] == []  # fetched: off the feed
    again = p.machine(f"/api/v1/documents/{document_id}/result")  # a lost response
    assert again.status_code == 200
    assert p.env.deliveries(document_id)[0].attempts == 2
    events = audit(migrated, p.env.tenant)
    assert events.count("export.delivered") == 2


def test_csv_pulls_and_optional_pulls(p: Pull) -> None:
    p.pull_destination(format="csv", form_id=None, required=False, csv_dialect="plain")
    document_id = p.env.verified()
    p.env.export(document_id)
    fetched = p.machine(f"/api/v1/documents/{document_id}/result")
    assert fetched.headers["content-type"].startswith("text/csv")
    header, row = list(csv.reader(io.StringIO(fetched.content.decode())))
    assert header[0] == "document_id"
    assert row[0] == str(document_id)
    assert p.env.doc_state(document_id)[0] == "verified"  # not required: stays verified


def test_a_client_sees_only_its_own_deliveries(p: Pull) -> None:
    p.pull_destination()
    other_id, other_token = p.api_client("Other system")
    document_id = p.env.verified()
    p.env.export(document_id)
    assert p.machine("/api/v1/exports/feed", other_token).status_code == 403
    p.config.change(
        "destination-create",
        name="Other pull",
        kind="pull",
        api_client_id=other_id,
    )
    assert p.machine("/api/v1/exports/feed", other_token).json()["items"] == []
    refused = p.machine(f"/api/v1/documents/{document_id}/result", other_token)
    assert (refused.status_code, refused.json()["code"]) == (404, "not_found")
    unknown = p.machine(f"/api/v1/documents/{DocumentId.new()}/result")
    assert unknown.status_code == 404


def test_people_never_pull_and_disabling_ends_the_permission(p: Pull) -> None:
    destination_id = p.pull_destination()
    document_id = p.env.verified()
    for role in Role:
        response = p.env.as_(role).get(f"/api/v1/documents/{document_id}/result")
        assert response.status_code == 403, role
    p.config.change("destination-disable", destination_id=destination_id)
    assert p.machine("/api/v1/exports/feed").status_code == 403


def test_pull_destinations_are_checked(p: Pull) -> None:
    for body, code in (
        ({"kind": "pull"}, "invalid_request"),
        ({"kind": "pull", "api_client_id": p.client_id, "folder": "x"}, "invalid_request"),
        ({"kind": "file_drop", "folder": "x", "api_client_id": p.client_id}, "invalid_request"),
        ({"kind": "pull", "api_client_id": "cli_" + "0" * 32}, "api_client_not_active"),
    ):
        refused = p.config.propose("destination-create", name="X", **body)
        assert (refused.status_code, refused.json()["code"]) == (422, code), body


def test_another_tenant_pulls_nothing(
    p: Pull, app_engine: Engine, owner_engine: Engine, tmp_path: Path
) -> None:
    p.pull_destination()
    document_id = p.env.verified()
    p.env.export(document_id)
    (tmp_path / "other").mkdir()
    other = Pull(app_engine, owner_engine, tmp_path / "other")
    other.pull_destination()
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert covered == {("GET", "/api/v1/documents/{document_id}/result")}
    refused = other.machine(f"/api/v1/documents/{document_id}/result")
    assert (refused.status_code, refused.json()["code"]) == (404, "not_found")
    assert other.machine("/api/v1/exports/feed").json()["items"] == []
    assert p.machine(f"/api/v1/documents/{document_id}/result").status_code == 200
