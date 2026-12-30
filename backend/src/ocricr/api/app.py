"""The FastAPI application factory (Phase 1 plan §5.9; ADR 0037).

``create_app`` builds the app from explicit collaborators, so tests and the OpenAPI export need no
database. Feature routers are mounted under ``/api/v1``; the health probes sit at the root. The app
refuses to start if any route lacks a permission declaration.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final

from fastapi import APIRouter, FastAPI
from prometheus_client import CollectorRegistry
from sqlalchemy import Engine

from ocricr.admin.api import (
    ApiClients,
    ChangeRequests,
    FormRegistry,
    RegistryDefinitions,
    SourceRegistry,
    WebhookSecrets,
    change_kinds,
)
from ocricr.api import db, health, problems
from ocricr.api.middleware import ApiMetrics, BodyLimit, RequestContext
from ocricr.api.problems import Problem
from ocricr.api.ratelimit import RateLimiter
from ocricr.api.security import Authenticator, NoAuthenticator, check_routes, route_templates
from ocricr.core.audit import AuditLog
from ocricr.core.clock import Clock, SystemClock
from ocricr.core.crypto import ValueCipher
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.core.storage import ObjectStore
from ocricr.export.api import BulkExportChange, Downloads, PullService, Results
from ocricr.ingestion.api import Intake
from ocricr.pipeline.api import DocumentLifecycle, PageRegistry
from ocricr.review.api import (
    Definitions,
    DocumentViews,
    Following,
    ReviewService,
    Supervision,
)

API_PREFIX: Final = "/api/v1"
API_VERSION: Final = "0.1.0"
"""Version of the ``/api/v1`` contract in the OpenAPI document; 1.0.0 at the Phase 1 freeze."""

_PROBLEM: Final = {"model": Problem, "content": {"application/problem+json": {}}}
COMMON_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    status: {**_PROBLEM, "description": description}
    for status, description in (
        (401, "Not authenticated"),
        (403, "Missing permission"),
        (422, "Invalid request (field paths and error types only, never values)"),
        (429, "Rate limited; see Retry-After"),
        (500, "Internal error; quote the request ID"),
        (503, "Query timeout or dependency unavailable"),
    )
}


@dataclass(frozen=True)
class ApiConfig:
    rate_limiter: RateLimiter
    registry: CollectorRegistry
    authenticator: Authenticator = field(default_factory=NoAuthenticator)
    engine: Engine | None = None
    store: ObjectStore | None = None
    """The encrypted object store (Form Definition templates, uploads, crops)."""
    cipher: ValueCipher | None = None
    """Seals values in rows: original file names, API client tokens until picked up."""
    upload_limiter: RateLimiter | None = None
    """Uploads per user or API client per minute; the general limiter if None."""
    max_pending_pages: int = 20_000
    definitions: Definitions | None = None
    """Form Definitions for review; the registry if None (``pipeline.forms_source``)."""
    readiness: Mapping[str, Any] = field(default_factory=dict)
    statement_timeout_ms: int = 5_000
    max_page_size: int = 100
    docs: bool = False
    """Serve the OpenAPI document and Swagger UI. Development only."""
    auth: Any = None
    """``auth.AuthContext`` for the sign-in routes; None if sign-in is not configured."""
    audit: AuditLog = field(default_factory=lambda: AuditLog(SystemClock()))
    clock: Clock = field(default_factory=SystemClock)
    reauth_window: timedelta = timedelta(minutes=5)
    """Approving changes and other sensitive actions need a sign-in this recent (ADR 0026)."""
    one_person: bool = False
    """``review.one_person`` (ADR 0050): the demo only."""
    webhook_hosts: tuple[str, ...] = ()
    """``export.webhook_allowed_hosts``: the only hosts webhook destinations may name."""


def create_app(config: ApiConfig, routers: Sequence[APIRouter] = ()) -> FastAPI:
    app = FastAPI(
        title="OCR/ICR data capture API",
        version=API_VERSION,
        openapi_url=f"{API_PREFIX}/openapi.json" if config.docs else None,
        docs_url=f"{API_PREFIX}/docs" if config.docs else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )
    app.state.authenticator = config.authenticator
    app.state.rate_limiter = config.rate_limiter
    app.state.engine = config.engine
    app.state.readiness = config.readiness
    app.state.statement_timeout_ms = config.statement_timeout_ms
    app.state.max_page_size = config.max_page_size
    app.state.auth = config.auth
    app.state.audit = config.audit
    app.state.clock = config.clock
    app.state.reauth_window = config.reauth_window
    app.state.forms = FormRegistry(config.store) if config.store is not None else None
    engine = config.engine
    app.state.changes = (
        ChangeRequests(
            engine,
            config.clock,
            config.audit,
            [
                *change_kinds(config.cipher, config.webhook_hosts),
                BulkExportChange(PostgresJobQueue(engine, config.clock), config.clock),
            ],
        )
        if engine is not None
        else None
    )
    app.state.api_clients = (
        ApiClients(engine, config.cipher, config.clock, config.audit)
        if engine is not None and config.cipher is not None
        else None
    )
    app.state.intake = (
        Intake(
            engine,
            config.store,
            PostgresJobQueue(engine, config.clock),
            config.cipher,
            config.clock,
        )
        if engine is not None and config.store is not None and config.cipher is not None
        else None
    )
    app.state.sources = SourceRegistry(engine) if engine is not None else None
    app.state.webhook_secrets = (
        WebhookSecrets(engine, config.cipher, config.clock, config.audit)
        if engine is not None and config.cipher is not None
        else None
    )
    app.state.review = app.state.supervision = app.state.documents = app.state.pull = None
    app.state.downloads = None
    app.state.following = None
    if engine is not None and config.store is not None and config.cipher is not None:
        definitions = config.definitions or RegistryDefinitions(engine, FormRegistry(config.store))
        lifecycle = DocumentLifecycle(PostgresJobQueue(engine, config.clock), config.clock)
        review = ReviewService(
            engine,
            config.store,
            config.cipher,
            config.clock,
            definitions,
            config.audit,
            lifecycle,
            one_person=config.one_person,
        )
        app.state.review = review
        results = Results(lifecycle, PageRegistry(config.clock), config.cipher, definitions)
        app.state.pull = PullService(engine, results, lifecycle, config.clock, config.audit)
        app.state.downloads = Downloads(engine, results, lifecycle, config.clock, config.audit)
        app.state.documents = DocumentViews(
            engine,
            config.store,
            review,
            definitions,
            config.audit,
            lifecycle,
            PageRegistry(config.clock),
        )
        app.state.following = Following(engine, definitions)
        app.state.supervision = Supervision(
            engine,
            config.clock,
            config.audit,
            lifecycle,
            review,
            definitions,
            config.store,
            PostgresJobQueue(engine, config.clock),
        )
    app.state.upload_limiter = config.upload_limiter or config.rate_limiter
    app.state.max_pending_pages = config.max_pending_pages
    problems.install(app)
    db.install(app)
    app.include_router(health.router)
    v1 = APIRouter(prefix=API_PREFIX, responses=COMMON_RESPONSES)
    for router in routers:
        v1.include_router(router)
    app.include_router(v1)
    framework = frozenset(p for p in (app.openapi_url, app.docs_url) if p is not None)
    app.add_middleware(BodyLimit)  # inside RequestContext: refusals carry its headers
    app.add_middleware(
        RequestContext, metrics=ApiMetrics(config.registry), framework_paths=framework
    )
    check_routes(app)
    app.state.route_templates = route_templates(app)
    return app


def routers() -> Sequence[APIRouter]:
    """The feature routers of this release."""
    from ocricr.api import (
        audit_routes,
        auth,
        batch_routes,
        change_routes,
        document_routes,
        export_routes,
        review_routes,
        supervision_routes,
    )

    return (
        auth.router,
        audit_routes.router,
        change_routes.router,
        batch_routes.router,
        document_routes.router,
        export_routes.router,
        review_routes.router,
        supervision_routes.router,
    )
