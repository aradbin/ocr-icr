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

from ocricr.core.audit import anchor_all
from ocricr.core.clock import SystemClock
from ocricr.core.config import Settings, load_settings
from ocricr.core.db import check_app_role, check_database_encoding, make_engine
from ocricr.core.log import configure_logging, get_logger
from ocricr.core.partitions import check_horizons
from ocricr.core.safe import SafeStr
from ocricr.ingestion.api import FolderWatcher, WatchLeader, watch_loop
from ocricr.worker.metrics import QueueCollector
from ocricr.worker.runner import Worker, WorkerMetrics
from ocricr.worker.wiring import build_services, build_watcher, handlers

log = get_logger(__name__)


def build_worker(settings: Settings, registry: CollectorRegistry) -> tuple[Worker, Engine]:
    worker, engine, _ = build(settings, registry)
    return worker, engine


def build(
    settings: Settings, registry: CollectorRegistry
) -> tuple[Worker, Engine, FolderWatcher | None]:
    engine = make_engine(settings.database, settings.environment)
    try:
        check_app_role(engine)
        check_database_encoding(engine)
        clock = SystemClock()
        services = build_services(settings, engine, clock)
        watcher = build_watcher(settings, services, clock, registry)
    except Exception:
        engine.dispose()
        raise
    registry.register(QueueCollector(services.queue, clock))
    worker = Worker(
        services.queue, handlers(services, clock, registry), clock, WorkerMetrics(registry)
    )
    return worker, engine, watcher


def anchor_loop(engine: Engine, stop: threading.Event, interval: float) -> None:
    """Every ``interval`` seconds: write each tenant's audit chain head to the log stream and
    check the partition horizons (ADR 0028). Errors are logged, never fatal."""
    while not stop.wait(interval):
        anchor_once(engine)


def anchor_once(engine: Engine) -> None:
    try:
        anchor_all(engine)
        check_horizons(engine, SystemClock().now())
    except Exception as exc:  # noqa: BLE001 - anchoring must not stop the worker
        log.error("audit.anchor_failed", exc=exc)


def log_started(kinds: Sequence[str]) -> None:
    """Job kinds are code-defined identifiers: safe to log (strict logging refuses plain str)."""
    log.info("worker.started", kinds=tuple(SafeStr(kind) for kind in kinds) or None)


def main() -> None:
    settings = load_settings()
    configure_logging(level=settings.logging.level, strict=settings.log_strict)
    registry = CollectorRegistry()
    worker, engine, watcher = build(settings, registry)
    start_http_server(
        settings.worker.metrics_port, addr=settings.worker.metrics_address, registry=registry
    )
    stop = threading.Event()

    def on_signal(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log_started(worker.kinds)
    anchor_once(engine)
    anchors = threading.Thread(
        target=anchor_loop,
        args=(engine, stop, settings.worker.audit_anchor_seconds),
        name="audit-anchor",
        daemon=True,
    )
    anchors.start()
    watching = None
    if watcher is not None:
        watching = threading.Thread(
            target=watch_loop,
            args=(watcher, WatchLeader(engine), stop, settings.ingestion.watch_poll_seconds),
            name="folder-watch",
            daemon=True,
        )
        watching.start()
    try:
        worker.run(stop)
    finally:
        stop.set()
        anchors.join(timeout=5)
        if watching is not None:
            watching.join(timeout=30)
        anchor_once(engine)  # at shutdown too, so the last events are anchored
        engine.dispose()
        log.info("worker.stopped")


if __name__ == "__main__":
    main()
