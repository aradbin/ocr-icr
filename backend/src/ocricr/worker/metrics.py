"""Queue metrics read from PostgreSQL at scrape time (ADR 0034)."""

from __future__ import annotations

from collections.abc import Iterator

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from ocricr.core.clock import Clock
from ocricr.core.pgqueue import PostgresJobQueue


class QueueCollector(Collector):
    """Jobs per kind and state, and the age of the oldest runnable job per kind."""

    def __init__(self, queue: PostgresJobQueue, clock: Clock) -> None:
        self._queue = queue
        self._clock = clock

    def collect(self) -> Iterator[GaugeMetricFamily]:
        depth = GaugeMetricFamily(
            "ocricr_queue_jobs",
            "Unfinished and dead jobs, by kind and state.",
            labels=["kind", "state"],
        )
        age = GaugeMetricFamily(
            "ocricr_queue_oldest_queued_seconds",
            "Seconds since the oldest queued job of each kind became runnable.",
            labels=["kind"],
        )
        now = self._clock.now()
        for kind, state, count, oldest in self._queue.stats():
            depth.add_metric([kind, state], count)
            if state == "queued" and oldest is not None:
                age.add_metric([kind], max(0.0, (now - oldest).total_seconds()))
        yield depth
        yield age
