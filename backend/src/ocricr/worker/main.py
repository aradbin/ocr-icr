"""``python -m ocricr.worker``: run pipeline jobs until SIGTERM (ADR 0034).

Startup refuses unsafe configuration: a database role that could bypass row-level security, or a
non-UTF-8 database (ADR 0020). Metrics are served on an internal address only.
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Sequence
from types import FrameType

from prometheus_client import CollectorRegistry, start_http_server
from sqlalchemy import Engine

from ocricr.core.clock import SystemClock
from ocricr.core.config import Settings, load_settings
from ocricr.core.db import check_app_role, check_database_encoding, make_engine
from ocricr.core.jobs import JobHandler
from ocricr.core.log import configure_logging, get_logger
from ocricr.core.pgqueue import PostgresJobQueue
from ocricr.worker.metrics import QueueCollector
from ocricr.worker.runner import Worker, WorkerMetrics

log = get_logger(__name__)


def handlers(engine: Engine) -> Sequence[JobHandler]:
    """The job handlers of all modules. Pipeline stages are added here as they are built."""
    return ()


def build_worker(settings: Settings, registry: CollectorRegistry) -> tuple[Worker, Engine]:
    engine = make_engine(settings.database, settings.environment)
    try:
        check_app_role(engine)
        check_database_encoding(engine)
    except Exception:
        engine.dispose()
        raise
    clock = SystemClock()
    queue = PostgresJobQueue(engine, clock)
    registry.register(QueueCollector(queue, clock))
    worker = Worker(queue, handlers(engine), clock, WorkerMetrics(registry))
    return worker, engine


def main() -> None:
    settings = load_settings()
    configure_logging(level=settings.logging.level, strict=settings.log_strict)
    registry = CollectorRegistry()
    worker, engine = build_worker(settings, registry)
    start_http_server(
        settings.worker.metrics_port, addr=settings.worker.metrics_address, registry=registry
    )
    stop = threading.Event()

    def on_signal(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log.info("worker.started", kinds=tuple(worker.kinds) or None)
    try:
        worker.run(stop)
    finally:
        engine.dispose()
        log.info("worker.stopped")


if __name__ == "__main__":
    main()
