"""The review API on PostgreSQL (ADR 0030): field mode over HTTP, adjudication, tenants."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine

from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import Unlimited
from ocricr.core.ids import TenantId, UserId
from ocricr.core.permissions import Role

from ..api.test_authorization import CROSS_TENANT_CASES
from .test_change_requests import People
from .test_review import FORM, PNG, Env, Fixed, attach_card, good, slots

MODULE = "db/test_review_api.py"


class Api:
    def __init__(self, engine: Engine, root: Path) -> None:
        self.env = Env(engine, root, lambda: 1.0)
        self.people = People(self.env.clock)
        config = ApiConfig(
            Unlimited(),
            CollectorRegistry(),
            authenticator=self.people,
            engine=engine,
            store=self.env.store,
            cipher=self.env.cipher,
            definitions=Fixed(FORM),
            audit=self.env.audit,
            clock=self.env.clock,
        )
        self.client = TestClient(create_app(config, routers()), raise_server_exceptions=False)

    def as_(
        self, user: UserId, role: Role = Role.OPERATOR, tenant: TenantId | None = None
    ) -> TestClient:
        self.people.who = (tenant or self.env.tenant, user, role, 1)
        return self.client

    def next(
        self, user: UserId, role: Role = Role.OPERATOR, path: str = "tasks"
    ) -> list[dict[str, Any]]:
        response = self.as_(user, role).post(f"/api/v1/review/{path}/next")
        assert response.status_code == 200, response.text
        result: list[dict[str, Any]] = response.json()
        return result

    def key_all(self, user: UserId, value: Any = None) -> None:
        while tasks := self.next(user):
            for task in tasks:
                field = FORM.field(task["field_name"])
                body = {"value": value(field) if value else good(field)}
                response = self.as_(user).post(f"/api/v1/review/tasks/{task['id']}", json=body)
                assert response.status_code == 200, response.text


@pytest.fixture
def api(app_engine: Engine, tmp_path: Path) -> Api:
    return Api(app_engine, tmp_path)


def test_field_mode_over_http(api: Api) -> None:
    api.env.document()
    tasks = api.next(api.env.alice)
    assert len(tasks) == 3
    assert {t["kind"] for t in tasks} == {"key"}
    nid = None
    while nid is None:
        for task in tasks:
            if task["field_name"] == "nid_number":
                nid = task
                continue
            field = FORM.field(task["field_name"])
            api.as_(api.env.alice).post(
                f"/api/v1/review/tasks/{task['id']}", json={"value": good(field)}
            )
        tasks = [t for t in api.next(api.env.alice) if nid is None or t["id"] != nid["id"]]
    detail = api.as_(api.env.alice).get(f"/api/v1/review/tasks/{nid['id']}").json()
    assert (detail["label"], detail["required"], detail["keyed"]) == (
        "National ID (NID) number",
        True,
        [],
    )
    assert detail["rules"] == {
        "kind": "text",
        "pattern": "^[0-9]*$",
        "max_length": 17,
        "uppercase": False,
        "options": [],
    }
    crop = api.as_(api.env.alice).get(f"/api/v1/review/tasks/{nid['id']}/crop")
    assert (crop.status_code, crop.headers["content-type"], crop.content) == (200, "image/png", PNG)
    assert crop.headers["cache-control"] == "no-store"
    url = f"/api/v1/review/tasks/{nid['id']}"
    refused = api.as_(api.env.alice).post(url, json={"value": "12345"})
    assert refused.status_code == 422
    assert refused.json()["code"] == "warnings_unconfirmed"
    assert refused.json()["errors"] == [
        {"loc": ["body", "confirmed_warnings"], "type": "nid_format"}
    ]
    assert "12345" not in refused.text
    bad = api.as_(api.env.alice).post(url, json={"value": "12-345"})
    assert (bad.status_code, bad.json()["code"]) == (422, "charset")
    ok = api.as_(api.env.alice).post(
        url, json={"value": "12345", "confirmed_warnings": ["nid_format"], "duration_ms": 2100}
    )
    assert ok.json() == {
        "field_state": "reviewed",  # a double-review field waits for its second blind key
        "document_status": "in_review",
        "warnings": ["nid_format"],
    }


def test_choices_carry_their_labels(api: Api) -> None:
    api.env.document()
    while True:
        tasks = api.next(api.env.alice)
        gender = next((t for t in tasks if t["field_name"] == "gender"), None)
        if gender:
            break
        for task in tasks:
            api.as_(api.env.alice).post(
                f"/api/v1/review/tasks/{task['id']}",
                json={"value": good(FORM.field(task["field_name"]))},
            )
    rules = api.as_(api.env.alice).get(f"/api/v1/review/tasks/{gender['id']}").json()["rules"]
    assert rules["kind"] == "choice"
    assert [o["value"] for o in rules["options"]] == ["male", "female", "third_gender"]
    assert all(o["label"] and o["label_bn"] for o in rules["options"])


def test_adjudication_over_http(api: Api) -> None:
    document_id = api.env.document()
    api.key_all(api.env.alice)
    api.key_all(api.env.bob, lambda f: "1990123456780" if f.name == "nid_number" else good(f))
    refused = api.as_(api.env.alice).post("/api/v1/review/adjudications/next")
    assert refused.status_code == 403  # operators don't adjudicate
    (task,) = api.next(api.env.carol, Role.SENIOR_VERIFIER, "adjudications")
    detail = api.as_(api.env.carol, Role.SENIOR_VERIFIER).get(f"/api/v1/review/tasks/{task['id']}")
    assert sorted(k["value"] for k in detail.json()["keyed"]) == ["1990123456780", "1990123456789"]
    wrong_route = api.as_(api.env.carol, Role.SENIOR_VERIFIER).post(
        f"/api/v1/review/tasks/{task['id']}", json={"value": "1990123456789"}
    )
    assert wrong_route.status_code == 404
    decided = api.as_(api.env.carol, Role.SENIOR_VERIFIER).post(
        f"/api/v1/review/adjudications/{task['id']}", json={"value": "1990123456789"}
    )
    assert decided.json()["document_status"] == "done"
    assert api.env.state(document_id) == ("verified", "done", None)


def test_skip_and_wrong_crop(api: Api) -> None:
    document_id = api.env.document()
    first, second, _ = api.next(api.env.alice)
    skipped = api.as_(api.env.alice).post(f"/api/v1/review/tasks/{first['id']}/skip")
    assert skipped.status_code == 204
    assert first["id"] not in {t["id"] for t in api.next(api.env.alice)}
    flagged = api.as_(api.env.alice).post(f"/api/v1/review/tasks/{second['id']}/wrong-crop")
    assert flagged.status_code == 204
    assert api.env.state(document_id) == ("in_review", "exception", "wrong_crop")


def test_unknown_and_malformed_task_ids(api: Api) -> None:
    for task_id in ("tsk_nope", "x", "tsk_" + "0" * 32):
        response = api.as_(api.env.alice).get(f"/api/v1/review/tasks/{task_id}")
        assert (response.status_code, response.json()["code"]) == (404, "not_found")


def test_another_tenant_reaches_no_task(api: Api) -> None:
    document_id = api.env.document()
    attach_card(api.env, document_id)
    alice, task_id = slots(api.env, document_id, "nid_number")[1]
    own = api.as_(alice).get(f"/api/v1/review/tasks/{task_id}/card")
    assert (own.status_code, own.headers["cache-control"]) == (200, "no-store")
    card = api.as_(alice).get(f"/api/v1/review/tasks/{task_id}").json()["card"]
    assert card == {"state": "read", "offered": True, "image": True}
    other = TenantId.new()
    covered = {k for k, v in CROSS_TENANT_CASES.items() if v == MODULE}
    assert len(covered) == 7
    for method, path in sorted(covered):
        url = path.replace("{task_id}", str(task_id))
        body = {"value": "1"} if method == "POST" and not path.endswith(("skip", "crop")) else None
        client = api.as_(api.env.alice, Role.SENIOR_VERIFIER, tenant=other)
        response = client.request(method, url, json=body)
        assert (response.status_code, response.json()["code"]) == (404, "not_found"), path
    held = {t["id"] for t in api.next(alice)}
    assert str(task_id) in held  # untouched by the other tenant
