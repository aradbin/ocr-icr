"""``python -m ocricr.api``: serve the API with uvicorn behind nginx (ADR 0037).

Startup refuses unsafe configuration, as the worker does (ADR 0020). Metrics are served on an
internal address only.
"""

from __future__ import annotations

from datetime import timedelta

import uvicorn
from fastapi import FastAPI
from prometheus_client import CollectorRegistry, start_http_server
from sqlalchemy import Engine, select, text

from ocricr.admin.api import ApiClients, RoleMappings, SessionPolicy, SessionStore
from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.auth import (
    ApiClientAuthenticator,
    AuthContext,
    CombinedAuthenticator,
    SessionAuthenticator,
)
from ocricr.api.oidc.flow import OidcClient, OidcConfig
from ocricr.api.oidc.transport import Urllib3Transport
from ocricr.api.ratelimit import TokenBucketLimiter
from ocricr.api.security import Authenticator
from ocricr.core.audit import AuditLog
from ocricr.core.clock import SystemClock
from ocricr.core.config import Environment, Settings, load_settings
from ocricr.core.crypto import DataKeyRing, ValueCipher
from ocricr.core.db import check_app_role, check_database_encoding, make_engine, system_transaction
from ocricr.core.ids import TenantId
from ocricr.core.log import configure_logging, get_logger
from ocricr.core.secrets import read_secret
from ocricr.core.services import build_keys, build_store
from ocricr.core.tables import core_tenants
from ocricr.pipeline.api import DirectoryFormCatalog
from ocricr.review.api import CatalogDefinitions

log = get_logger(__name__)


class StartupError(RuntimeError):
    pass


def build_auth(settings: Settings, engine: Engine, keys: DataKeyRing | None = None) -> AuthContext:
    """Sign-in from the ``oidc`` settings. Refuses an unknown or suspended tenant."""
    oidc = settings.oidc
    if oidc is None:
        raise StartupError("oidc settings missing")
    tenant = TenantId.parse(oidc.tenant)
    with system_transaction(engine) as conn:
        status = conn.execute(
            select(core_tenants.c.status).where(core_tenants.c.id == tenant)
        ).scalar_one_or_none()
    if status != "active":
        raise StartupError("oidc.tenant is not an active tenant")
    keys = keys or build_keys(settings, engine)
    clock = SystemClock()
    client = OidcClient(
        OidcConfig(
            issuer=oidc.issuer,
            client_id=oidc.client_id,
            client_secret=read_secret(oidc.client_secret_file).get_secret_value(),
            redirect_uri=oidc.redirect_uri,
            scopes=oidc.scopes,
            mfa_acr_values=frozenset(oidc.mfa_acr_values),
            mfa_amr_values=frozenset(oidc.mfa_amr_values),
            reauth_max_age=oidc.reauth_max_age_seconds,
            clock_skew=oidc.clock_skew_seconds,
        ),
        Urllib3Transport(
            ca_file=oidc.ca_file,
            timeout_seconds=oidc.http_timeout_seconds,
            allow_http=oidc.allow_http,
        ),
        lambda: int(clock.now().timestamp()),
    )
    policy = SessionPolicy(
        idle=timedelta(minutes=settings.api.session_idle_minutes),
        absolute=timedelta(hours=settings.api.session_absolute_hours),
    )
    return AuthContext(
        oidc=client,
        store=SessionStore(engine, ValueCipher(keys), clock, policy, AuditLog(clock)),
        tenant=tenant,
        issuer=oidc.issuer,
        groups_claim=oidc.groups_claim,
        clock=clock,
        absolute=policy.absolute,
    )


def _authenticator(auth: AuthContext | None, engine: Engine, keys: DataKeyRing) -> Authenticator:
    """API clients by bearer token always; people by session when sign-in is configured."""
    clients = ApiClientAuthenticator(
        ApiClients(engine, ValueCipher(keys), SystemClock(), AuditLog(SystemClock()))
    )
    if auth is None:
        return clients
    return CombinedAuthenticator(SessionAuthenticator(auth.store, RoleMappings(engine)), clients)


def build_app(settings: Settings, registry: CollectorRegistry) -> tuple[FastAPI, Engine]:
    engine = make_engine(settings.database, settings.environment)
    try:
        check_app_role(engine)
        check_database_encoding(engine)
    except Exception:
        engine.dispose()
        raise

    def database() -> None:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    try:
        keys = build_keys(settings, engine)
        store = build_store(settings, keys)
        auth = build_auth(settings, engine, keys) if settings.oidc is not None else None
    except Exception:
        engine.dispose()
        raise
    config = ApiConfig(
        rate_limiter=TokenBucketLimiter(
            settings.api.rate_limit_per_minute, settings.api.rate_limit_burst
        ),
        registry=registry,
        authenticator=_authenticator(auth, engine, keys),
        cipher=ValueCipher(keys),
        upload_limiter=TokenBucketLimiter(settings.api.uploads_per_minute, 10),
        max_pending_pages=settings.api.max_pending_pages,
        definitions=(
            CatalogDefinitions(DirectoryFormCatalog(settings.pipeline.forms_dir))
            if settings.pipeline.forms_source == "directory"
            else None  # the registry
        ),
        auth=auth,
        engine=engine,
        store=store,
        readiness={"database": database},
        statement_timeout_ms=settings.api.statement_timeout_ms,
        max_page_size=settings.api.max_page_size,
        docs=settings.environment is Environment.DEV,
        one_person=settings.review.one_person,
        webhook_hosts=settings.export.webhook_allowed_hosts,
    )
    return create_app(config, routers()), engine


def main() -> None:
    settings = load_settings()
    configure_logging(level=settings.logging.level, strict=settings.log_strict)
    registry = CollectorRegistry()
    app, engine = build_app(settings, registry)
    start_http_server(
        settings.api.metrics_port, addr=settings.api.metrics_address, registry=registry
    )
    tls_cert, tls_key = settings.api.tls_cert_file, settings.api.tls_key_file
    log.info("api.started", port=settings.api.port, tls=tls_cert is not None)
    try:
        uvicorn.run(
            app,
            host=settings.api.address,
            port=settings.api.port,
            proxy_headers=True,
            forwarded_allow_ips=list(settings.api.trusted_proxies),
            server_header=False,
            date_header=False,
            log_config=None,  # our JSON logging; uvicorn's records are reduced like any library's
            access_log=False,  # RequestContext writes one safe line per request
            ssl_certfile=None if tls_cert is None else str(tls_cert),
            ssl_keyfile=None if tls_key is None else str(tls_key),
        )
    finally:
        engine.dispose()
        log.info("api.stopped")
