"""The API against PostgreSQL: query timeouts and startup (ADR 0037)."""

from __future__ import annotations

import base64
import os
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine, text

from ocricr.api.app import ApiConfig, create_app
from ocricr.api.db import transaction
from ocricr.api.main import build_app
from ocricr.api.ratelimit import Unlimited
from ocricr.api.security import public
from ocricr.core.config import Environment, KeySettings, Settings, StorageSettings
from ocricr.core.ids import TenantId
from ocricr.core.tenancy import tenant_scope

from ..conftest import PgDatabase


def test_a_slow_query_is_cancelled_and_answered_with_503(app_engine: Engine) -> None:
    router = APIRouter()

    @router.get("/slow", dependencies=[public()])
    def slow(request: Request) -> dict[str, int]:
        with tenant_scope(TenantId.new()), transaction(request) as conn:
            conn.execute(text("SELECT pg_sleep(2)"))
        return {"done": 1}

    @router.get("/fast", dependencies=[public()])
    def fast(request: Request) -> dict[str, str]:
        with tenant_scope(TenantId.new()), transaction(request) as conn:
            timeout = conn.execute(text("SHOW statement_timeout")).scalar_one()
        return {"timeout": timeout}

    config = ApiConfig(
        Unlimited(), CollectorRegistry(), engine=app_engine, statement_timeout_ms=200
    )
    client = TestClient(create_app(config, [router]), raise_server_exceptions=False)
    response = client.get("/api/v1/slow")
    assert response.status_code == 503
    assert response.json()["code"] == "query_timeout"
    assert response.headers["Retry-After"] == "5"
    assert client.get("/api/v1/fast").json() == {"timeout": "200ms"}


def test_build_app_checks_the_database_and_reports_ready(
    migrated: PgDatabase, tmp_path: Path
) -> None:
    kek = tmp_path / "kek"
    kek.write_bytes(base64.b64encode(os.urandom(32)))
    settings = Settings(
        environment=Environment.TEST,
        database=migrated.settings,
        keys=KeySettings(kek_file=kek),
        storage=StorageSettings(filesystem_root=tmp_path / "objects"),
    )
    app, engine = build_app(settings, CollectorRegistry())
    try:
        client = TestClient(app)
        assert client.get("/readyz").json() == {"status": "ok"}
        assert client.get("/api/v1/openapi.json").status_code == 404  # docs only in dev
    finally:
        engine.dispose()
