"""A test app with routes exercising every part of the API foundation (ADR 0037)."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Annotated, Any

import pytest
from fastapi import APIRouter, Depends, Request
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from pydantic import BaseModel, ConfigDict

from ocricr.api.app import ApiConfig, create_app
from ocricr.api.pagination import Page, PageParams, page_params
from ocricr.api.problems import ApiError
from ocricr.api.ratelimit import RateLimiter, Unlimited
from ocricr.api.security import Principal, public, requires
from ocricr.core import log as log_module
from ocricr.core.ids import TenantId, UserId
from ocricr.core.log import configure_logging, get_logger
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import current_tenant

TENANT = TenantId.new()
PII_SAMPLE = "Rahim Uddin 1990-01-31"
"""Stands in for personal data a client might send; must never come back or reach the logs."""


class Echo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    age: int


class HeaderAuthenticator:
    """``X-Test-Permissions: a,b`` signs in a user with those permissions."""

    def __init__(self) -> None:
        self.user = UserId.new()

    def authenticate(self, request: Request) -> Principal | None:
        header = request.headers.get("X-Test-Permissions")
        if header is None:
            return None
        permissions = frozenset(Permission(p) for p in header.split(",") if p)
        return Principal(self.user, TENANT, permissions)


def router() -> APIRouter:
    r = APIRouter()
    log = get_logger("ocricr.test.api")

    @r.get("/documents/{document_id}")
    def view(
        document_id: str, principal: Annotated[Principal, requires(Permission.DOCUMENT_VIEW)]
    ) -> dict[str, Any]:
        log.info("test.viewed", user=principal.subject)
        return {"tenant": str(current_tenant()), "user": str(principal.subject)}

    @r.post("/echo", dependencies=[requires(Permission.TASK_WORK)])
    def echo(body: Echo, limit: int = 10) -> dict[str, int]:
        return {"age": body.age, "limit": limit}

    @r.get("/boom", dependencies=[public()])
    def boom() -> None:
        raise ValueError(f"cannot parse {PII_SAMPLE}")

    @r.get("/conflict", dependencies=[public()])
    def conflict() -> None:
        raise ApiError(409, "already_submitted")

    @r.get("/numbers", dependencies=[public()])
    def numbers(params: Annotated[PageParams, Depends(page_params)]) -> Page[int]:
        start = int(params.after[0]) + 1 if params.after else 0
        rows = list(range(start, min(start + params.limit + 1, 7)))
        return params.page(rows, lambda n: (n,))

    return r


def build(
    limiter: RateLimiter | None = None, readiness: dict[str, Any] | None = None, **kw: Any
) -> tuple[TestClient, CollectorRegistry]:
    registry = CollectorRegistry()
    config = ApiConfig(
        limiter or Unlimited(),
        registry,
        authenticator=HeaderAuthenticator(),
        readiness=readiness or {},
        max_page_size=5,
        **kw,
    )
    app = create_app(config, [router()])
    return TestClient(app, raise_server_exceptions=False), registry


@pytest.fixture
def client() -> TestClient:
    return build()[0]


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved, level, strict = list(root.handlers), root.level, log_module.is_strict()
    buffer = io.StringIO()
    configure_logging(level="INFO", strict=True, stream=buffer)
    yield buffer
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved:
        root.addHandler(handler)
    root.setLevel(level)
    log_module.set_strict(strict)


def records(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines()]
