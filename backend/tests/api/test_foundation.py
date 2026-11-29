"""API foundation: permissions, problems, request IDs, headers, rate limits, pagination."""

from __future__ import annotations

import io
import re
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from httpx2 import Response
from prometheus_client import CollectorRegistry

from ocricr.api.app import ApiConfig, create_app
from ocricr.api.middleware import SECURITY_HEADERS
from ocricr.api.pagination import decode_cursor, encode_cursor
from ocricr.api.problems import ApiError
from ocricr.api.ratelimit import TokenBucketLimiter, Unlimited
from ocricr.api.security import (
    UndeclaredPermissionError,
    public,
    requires,
    route_requirements,
)
from ocricr.core.permissions import Permission

from .conftest import PII_SAMPLE, TENANT, build, records

VIEW = {"X-Test-Permissions": "document.view"}
WORK = {"X-Test-Permissions": "task.work"}


def assert_problem(response: Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert (body["status"], body["code"], body["type"]) == (
        status,
        code,
        f"urn:ocricr:problem:{code}",
    )
    assert body["request_id"] == response.headers["X-Request-ID"]
    return body


# ------------------------------------------------------------------ health, headers, request IDs


def test_health_is_public_and_carries_security_headers(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.json() == {"status": "ok"}
    assert re.fullmatch(r"req_[0-9a-f]{24}", response.headers["X-Request-ID"])
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    assert "server" not in response.headers


def test_request_ids_are_never_taken_from_the_client(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-ID": PII_SAMPLE})
    assert PII_SAMPLE not in response.headers["X-Request-ID"]
    assert client.get("/healthz").headers["X-Request-ID"] != response.headers["X-Request-ID"]


def test_readiness_reports_a_failing_dependency_without_detail() -> None:
    def database() -> None:
        raise ConnectionError(PII_SAMPLE)

    client, _ = build(readiness={"database": database})
    body = assert_problem(client.get("/readyz"), 503, "not_ready")
    assert PII_SAMPLE not in str(body)
    ok, _ = build(readiness={"database": lambda: None})
    assert ok.get("/readyz").json() == {"status": "ok"}


# ------------------------------------------------------------------ permissions


def test_a_protected_route_needs_authentication_then_the_permission(client: TestClient) -> None:
    assert_problem(client.get("/api/v1/documents/d1"), 401, "unauthenticated")
    assert_problem(client.get("/api/v1/documents/d1", headers=WORK), 403, "forbidden")
    response = client.get("/api/v1/documents/d1", headers=VIEW)
    assert response.status_code == 200
    # the route ran inside the principal's tenant scope (row-level security relies on it)
    assert response.json()["tenant"] == str(TENANT)


def test_every_route_declares_exactly_one_requirement() -> None:
    client, _ = build()
    assert isinstance(client.app, FastAPI)
    table = {(r.methods, r.path): r.permission for r in route_requirements(client.app)}
    assert table[(("GET",), "/healthz")] is None
    assert table[(("GET",), "/api/v1/documents/{document_id}")] is Permission.DOCUMENT_VIEW
    assert table[(("POST",), "/api/v1/echo")] is Permission.TASK_WORK


def _app_with(router: APIRouter) -> None:
    create_app(ApiConfig(Unlimited(), CollectorRegistry()), [router])


def test_the_app_refuses_to_start_with_an_undeclared_route() -> None:
    router = APIRouter()

    @router.get("/forgotten")
    def forgotten() -> None: ...

    with pytest.raises(UndeclaredPermissionError, match="GET /api/v1/forgotten: 0"):
        _app_with(router)


def test_the_app_refuses_two_declarations_on_one_route() -> None:
    router = APIRouter()

    @router.get("/twice", dependencies=[public(), requires(Permission.AUDIT_READ)])
    def twice() -> None: ...

    with pytest.raises(UndeclaredPermissionError, match="2 permission declarations"):
        _app_with(router)


def test_a_router_level_declaration_counts_and_is_enforced() -> None:
    router = APIRouter(dependencies=[requires(Permission.AUDIT_READ)])

    @router.get("/audit")
    def audit() -> dict[str, str]:
        return {"ok": "yes"}

    app = create_app(ApiConfig(Unlimited(), CollectorRegistry()), [router])
    assert TestClient(app).get("/api/v1/audit").status_code == 401


# ------------------------------------------------------------------ errors never echo input


def test_validation_errors_keep_location_and_type_only(client: TestClient) -> None:
    response = client.post(
        f"/api/v1/echo?limit={PII_SAMPLE}",
        json={"name": PII_SAMPLE, "age": PII_SAMPLE, PII_SAMPLE: PII_SAMPLE},
        headers=WORK,
    )
    body = assert_problem(response, 422, "invalid_request")
    assert PII_SAMPLE not in response.text
    errors = {(tuple(e["loc"]), e["type"]) for e in body["errors"]}
    assert (("query", "limit"), "int_parsing") in errors
    assert (("body", "age"), "int_parsing") in errors
    assert (("body", "*"), "extra_forbidden") in errors  # the client's own key name is not echoed
    assert all(set(e) == {"loc", "type"} for e in body["errors"])


def test_malformed_json_is_not_echoed(client: TestClient) -> None:
    response = client.post(
        "/api/v1/echo",
        content=f'{{"name": "{PII_SAMPLE}", '.encode(),
        headers={**WORK, "Content-Type": "application/json"},
    )
    assert_problem(response, 422, "invalid_request")
    assert PII_SAMPLE not in response.text


def test_unexpected_errors_are_a_bare_500_and_logged_without_message(
    client: TestClient, logs: io.StringIO
) -> None:
    response = client.get("/api/v1/boom")
    body = assert_problem(response, 500, "internal_error")
    assert PII_SAMPLE not in response.text
    assert set(body) == {"type", "title", "status", "code", "request_id"}
    assert PII_SAMPLE not in logs.getvalue()
    (error,) = [r for r in records(logs) if r["event"] == "http.unhandled_error"]
    assert error["exception"]["type"] == "builtins.ValueError"
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert error["fields"]["route"] == "/api/v1/boom"


def test_api_errors_and_framework_errors_are_problems(client: TestClient) -> None:
    assert_problem(client.get("/api/v1/conflict"), 409, "already_submitted")
    assert_problem(client.get(f"/api/v1/{PII_SAMPLE}"), 404, "not_found")
    response = client.delete("/healthz")
    assert_problem(response, 405, "method_not_allowed")
    assert response.headers["Allow"] == "GET"


def test_problem_codes_are_constants() -> None:
    with pytest.raises(ValueError, match="snake_case"):
        ApiError(400, "Bad input: 017")


# ------------------------------------------------------------------ logs and metrics


def test_one_safe_access_log_line_per_request(client: TestClient, logs: io.StringIO) -> None:
    response = client.get(f"/api/v1/documents/{PII_SAMPLE}", headers=VIEW)
    lines = [r for r in records(logs) if r["logger"].startswith("ocricr.")]
    access = [r for r in lines if r["event"] == "http.request"]
    assert [r["fields"]["route"] for r in access] == ["/api/v1/documents/:document_id"]
    assert access[0]["fields"]["status"] == 200
    assert {r["request_id"] for r in lines} == {response.headers["X-Request-ID"]}
    viewed = next(r for r in lines if r["event"] == "test.viewed")
    assert viewed["tenant_id"] == str(TENANT)
    assert PII_SAMPLE not in logs.getvalue()


def test_metrics_are_labelled_by_route_template() -> None:
    client, registry = build()
    client.get(f"/api/v1/documents/{PII_SAMPLE}", headers=VIEW)
    client.get(f"/{PII_SAMPLE}")
    labels = {
        tuple(sorted(s.labels.items()))
        for m in registry.collect()
        for s in m.samples
        if s.name == "ocricr_http_request_duration_seconds_count"
    }
    assert labels == {
        (("method", "GET"), ("route", "/api/v1/documents/:document_id"), ("status", "200")),
        (("method", "GET"), ("route", "unmatched"), ("status", "404")),
    }


# ------------------------------------------------------------------ rate limits


def test_rate_limit_per_principal_with_retry_after() -> None:
    client, _ = build(limiter=TokenBucketLimiter(per_minute=6, burst=2))
    assert client.get("/api/v1/documents/a", headers=VIEW).status_code == 200
    assert client.get("/api/v1/documents/a", headers=VIEW).status_code == 200
    response = client.get("/api/v1/documents/a", headers=VIEW)
    assert_problem(response, 429, "rate_limited")
    assert response.headers["Retry-After"] == "10"
    assert client.get("/healthz").status_code == 200  # probes are never limited


def test_token_bucket_refills_and_forgets_old_keys() -> None:
    now = [0.0]
    limiter = TokenBucketLimiter(per_minute=60, burst=2, monotonic=lambda: now[0], max_keys=2)
    assert limiter.acquire("a") is None
    assert limiter.acquire("a") is None
    assert limiter.acquire("a") == pytest.approx(1.0)
    now[0] = 1.0
    assert limiter.acquire("a") is None
    limiter.acquire("b")
    limiter.acquire("c")  # "a" is dropped: a fresh bucket is full
    assert limiter.acquire("a") is None


# ------------------------------------------------------------------ pagination


def test_cursor_pagination_walks_a_list(client: TestClient) -> None:
    seen, cursor = [], None
    while True:
        params = {"limit": 3} if cursor is None else {"limit": 3, "cursor": cursor}
        page = client.get("/api/v1/numbers", params=params).json()
        seen += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == list(range(7))


@pytest.mark.parametrize(
    "cursor",
    [
        "%%%",
        encode_cursor(("a",))[:-3] + "zzz",
        "e30",  # {}
        "eyJ2IjoyLCJrIjpbMV19",  # version 2
        "x" * 600,
    ],
)
def test_malformed_cursors_are_refused(client: TestClient, cursor: str) -> None:
    response = client.get("/api/v1/numbers", params={"cursor": cursor})
    assert response.status_code in (400, 422)
    assert response.json()["code"] in ("invalid_cursor", "invalid_request")


def test_page_size_is_capped(client: TestClient) -> None:
    assert_problem(client.get("/api/v1/numbers", params={"limit": 6}), 400, "page_too_large")


def test_cursor_round_trip() -> None:
    key = ("2026-11-26T10:00:00+00:00", "doc_0193", 7)
    assert decode_cursor(encode_cursor(key)) == key


# ------------------------------------------------------------------ docs


def test_docs_only_when_enabled() -> None:
    client, _ = build()
    assert client.get("/api/v1/openapi.json").status_code == 404
    dev, _ = build(docs=True)
    response = dev.get("/api/v1/docs")
    assert response.status_code == 200
    assert "Content-Security-Policy" not in response.headers  # Swagger UI needs its scripts
    assert dev.get("/api/v1/openapi.json").json()["info"]["version"] == "0.1.0"


# ------------------------------------------------------------------ request body limit


def test_large_bodies_are_refused_before_anything_parses_them(client: TestClient) -> None:
    """ASVS V2.4.1 (internal review, finding 4): FastAPI parses a JSON body before the route's
    authentication runs, so the limit comes first, for declared and streamed bodies alike."""
    from ocricr.api.middleware import BODY_LIMIT

    big = b'{"x": "' + b"a" * BODY_LIMIT + b'"}'
    assert_problem(client.post("/api/v1/echo", content=big), 413, "content_too_large")

    def chunks() -> Any:
        for _ in range(3):
            yield b"a" * (BODY_LIMIT // 2)

    assert_problem(client.post("/api/v1/echo", content=chunks()), 413, "content_too_large")
    # below the limit, the request goes on as usual: here, to the missing authentication
    assert_problem(client.post("/api/v1/echo", json={"x": "small"}), 401, "unauthenticated")
    small = client.post("/api/v1/echo", json={"value": "ok"}, headers=WORK)
    assert small.status_code != 413
