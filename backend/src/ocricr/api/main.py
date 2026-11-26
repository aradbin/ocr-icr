"""``python -m ocricr.api``: serve the API with uvicorn behind nginx (ADR 0037).

Startup refuses unsafe configuration, as the worker does (ADR 0020). Metrics are served on an
internal address only.
"""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI
from prometheus_client import CollectorRegistry, start_http_server
from sqlalchemy import Engine, text

from ocricr.api.app import ApiConfig, create_app, routers
from ocricr.api.ratelimit import TokenBucketLimiter
from ocricr.core.config import Environment, Settings, load_settings
from ocricr.core.db import check_app_role, check_database_encoding, make_engine
from ocricr.core.log import configure_logging, get_logger

log = get_logger(__name__)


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

    config = ApiConfig(
        rate_limiter=TokenBucketLimiter(
            settings.api.rate_limit_per_minute, settings.api.rate_limit_burst
        ),
        registry=registry,
        engine=engine,
        readiness={"database": database},
        statement_timeout_ms=settings.api.statement_timeout_ms,
        max_page_size=settings.api.max_page_size,
        docs=settings.environment is Environment.DEV,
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
    log.info("api.started", port=settings.api.port)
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
        )
    finally:
        engine.dispose()
        log.info("api.stopped")
