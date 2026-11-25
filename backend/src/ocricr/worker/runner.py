"""The worker loop: claim a job, run its handler, report the outcome (ADR 0034).

- Handlers run inside ``tenant_scope`` of the job's tenant, in an OpenTelemetry span with safe
  attributes, while a heartbeat thread extends the lease.
- ``PermanentJobError`` dead-letters at once; ``RetryableJobError`` and unexpected exceptions retry
  with backoff. Only the exception *type* of an unexpected error is recorded, never its message.
- Dead letters are routed by a sweep (``route_dead_letters``), not inline. This covers jobs whose
  worker died on the last attempt, and survives a crash between failing a job and routing it.
- When a job finished, the next claim happens at once (the job just enqueued is usually the next
  stage of the same document). Only an idle worker sleeps, with backoff up to ``max_idle``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Sequence
from datetime import timedelta
from typing import Final

from opentelemetry import trace
from prometheus_client import CollectorRegistry, Counter, Histogram

from ocricr.core.clock import Clock
from ocricr.core.jobs import (
    DeadLetterAware,
    JobContext,
    JobHandler,
    PermanentJobError,
    RetryableJobError,
)
from ocricr.core.log import get_logger
from ocricr.core.queue import ClaimedJob, JobQueue, JobState, LeaseLostError
from ocricr.core.safe import SafeStr
from ocricr.core.telemetry import safe_attributes
from ocricr.core.tenancy import tenant_scope

log = get_logger(__name__)
tracer = trace.get_tracer("ocricr.worker")

DURATION_BUCKETS: Final = (0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)


class WorkerMetrics:
    """Prometheus metrics of one worker process. Labels are job kinds and outcomes only."""

    def __init__(self, registry: CollectorRegistry) -> None:
        self.jobs = Counter(
            "ocricr_jobs",
            "Jobs run, by kind and outcome (succeeded, retry, dead, lease_lost).",
            ["kind", "outcome"],
            registry=registry,
        )
        self.duration = Histogram(
            "ocricr_job_duration_seconds",
            "Handler run time, by kind.",
            ["kind"],
            buckets=DURATION_BUCKETS,
            registry=registry,
        )
        self.routed = Counter(
            "ocricr_dead_letters_routed",
            "Dead-lettered jobs routed to an exception state, by kind.",
            ["kind"],
            registry=registry,
        )


class _Heartbeat:
    """Extends a job's lease every third of the lease while its handler runs."""

    def __init__(self, queue: JobQueue, job: ClaimedJob, lease: timedelta) -> None:
        self._queue = queue
        self._job = job
        self._lease = lease
        self._stop = threading.Event()
        self.lost = False
        self._thread = threading.Thread(target=self._beat, daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _beat(self) -> None:
        interval = self._lease.total_seconds() / 3
        while not self._stop.wait(interval):
            try:
                self._job = self._queue.heartbeat(self._job, lease=self._lease)
            except LeaseLostError:
                self.lost = True
                log.warning("job.lease_lost", job_id=self._job.job_id)
                return


class Worker:
    def __init__(
        self,
        queue: JobQueue,
        handlers: Iterable[JobHandler],
        clock: Clock,
        metrics: WorkerMetrics,
        *,
        lease: timedelta = timedelta(seconds=60),
        max_idle: float = 2.0,
    ) -> None:
        self._queue = queue
        self._clock = clock
        self._metrics = metrics
        self._lease = lease
        self._max_idle = max_idle
        self._handlers: dict[str, JobHandler] = {}
        for handler in handlers:
            if handler.kind in self._handlers:
                raise ValueError("two handlers for the same job kind")
            self._handlers[handler.kind] = handler
        self.kinds: Sequence[str] = sorted(self._handlers)

    # -- one job

    def run_once(self) -> bool:
        """Claim and run one job. Returns False if there was nothing to do."""
        job = self._queue.claim(self.kinds, lease=self._lease)
        if job is None:
            return False
        kind = job.spec.kind
        handler = self._handlers[kind]
        ctx = JobContext(
            job.job_id, kind, job.spec.tenant, job.spec.payload, job.attempt, self._clock.now()
        )
        attributes = safe_attributes(
            {
                "job.id": job.job_id,
                "job.kind": SafeStr(kind),
                "job.attempt": job.attempt,
                "tenant.id": job.spec.tenant,
            }
        )
        started = time.perf_counter()
        with (
            tenant_scope(job.spec.tenant),
            tracer.start_as_current_span(f"job {kind}", attributes=attributes) as span,
            _Heartbeat(self._queue, job, self._lease) as heartbeat,
        ):
            failure: tuple[SafeStr, bool] | None = None
            try:
                handler.run(ctx)
            except PermanentJobError as exc:
                failure = (exc.reason, False)
            except RetryableJobError as exc:
                failure = (exc.reason, True)
            except Exception as exc:  # noqa: BLE001 - any handler error must end as a job outcome
                failure = (SafeStr(f"unexpected:{type(exc).__name__}"), True)
                log.error("job.unexpected_error", exc=exc, job_id=job.job_id, kind=SafeStr(kind))
            self._metrics.duration.labels(kind).observe(time.perf_counter() - started)
            outcome = self._report(job, failure)
            if heartbeat.lost:
                outcome = "lease_lost"
            span.set_attribute("job.outcome", outcome)
        self._metrics.jobs.labels(kind, outcome).inc()
        log.info("job.finished", job_id=job.job_id, kind=SafeStr(kind), outcome=SafeStr(outcome))
        return True

    def _report(self, job: ClaimedJob, failure: tuple[SafeStr, bool] | None) -> str:
        try:
            if failure is None:
                self._queue.complete(job)
                return "succeeded"
            reason, retryable = failure
            state = self._queue.fail(job, reason=reason, retryable=retryable)
            return "dead" if state is JobState.DEAD else "retry"
        except LeaseLostError:
            # Another worker took the job over; its result counts, ours is discarded.
            return "lease_lost"

    # -- dead letters

    def route_dead_letters(self, *, limit: int = 100) -> int:
        """Route unrouted dead jobs of this worker's kinds. Returns how many were routed."""
        routed = 0
        for dead in self._queue.unrouted_dead_letters(self.kinds, limit=limit):
            handler = self._handlers[dead.spec.kind]
            if isinstance(handler, DeadLetterAware):
                ctx = JobContext(
                    dead.job_id,
                    dead.spec.kind,
                    dead.spec.tenant,
                    dead.spec.payload,
                    dead.attempts,
                    self._clock.now(),
                )
                try:
                    with tenant_scope(dead.spec.tenant):
                        handler.on_dead_letter(ctx, dead.reason)
                except Exception as exc:  # noqa: BLE001 - retried on the next sweep
                    log.error("job.routing_failed", exc=exc, job_id=dead.job_id)
                    continue
            self._queue.mark_routed(dead.job_id)
            self._metrics.routed.labels(dead.spec.kind).inc()
            routed += 1
        return routed

    # -- loop

    def run(self, stop: threading.Event, *, sweep_every: float = 30.0) -> None:
        idle = 0.05
        last_sweep = 0.0
        while not stop.is_set():
            if time.monotonic() - last_sweep >= sweep_every:
                self.route_dead_letters()
                last_sweep = time.monotonic()
            if self.run_once():
                idle = 0.05
                continue
            stop.wait(idle)
            idle = min(idle * 2, self._max_idle)
