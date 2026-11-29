"""Worker loop: outcomes, heartbeats, dead-letter routing, metrics, spans, PII safety (ADR 0034)."""

from __future__ import annotations

import io
import logging
import threading
import time
from collections.abc import Iterator
from datetime import timedelta

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import CollectorRegistry

from ocricr.core import log as log_module
from ocricr.core.clock import FakeClock, SystemClock
from ocricr.core.ids import DocumentId, JobId, TenantId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import configure_logging, is_strict
from ocricr.core.queue import InMemoryJobQueue, JobSpec, JobState
from ocricr.core.safe import SafeStr, UnsafeValueError
from ocricr.core.telemetry import safe_attributes
from ocricr.core.tenancy import require_tenant
from ocricr.worker import runner
from ocricr.worker.runner import Worker, WorkerMetrics

KIND = "pipeline.test_stage"
CANARY = "CANARY Md. Rahim 1990123456789"
TENANT = TenantId.new()


class Recorder:
    kind = KIND

    def __init__(self, behaviour: object = None, sleep: float = 0.0) -> None:
        self.behaviour = behaviour
        self.sleep = sleep
        self.seen: list[tuple[JobContext, TenantId]] = []
        self.routed: list[tuple[JobId, SafeStr]] = []
        self.fail_routing = False

    def run(self, ctx: JobContext) -> None:
        self.seen.append((ctx, require_tenant()))
        time.sleep(self.sleep)
        if isinstance(self.behaviour, BaseException):
            raise self.behaviour

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        if self.fail_routing:
            raise RuntimeError("routing target unavailable")
        self.routed.append((ctx.job_id, reason))


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(runner, "tracer", provider.get_tracer("test"))
    return exporter


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level, saved_strict = list(root.handlers), root.level, is_strict()
    buffer = io.StringIO()
    configure_logging(level="INFO", strict=True, stream=buffer)
    yield buffer
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    log_module.set_strict(saved_strict)


def make(
    handler: Recorder, clock: FakeClock | SystemClock | None = None, **kw: object
) -> tuple[Worker, InMemoryJobQueue, CollectorRegistry]:
    clock = clock or FakeClock()
    queue = InMemoryJobQueue(clock)
    registry = CollectorRegistry()
    worker = Worker(queue, [handler], clock, WorkerMetrics(registry), **kw)  # type: ignore[arg-type]
    return worker, queue, registry


def count(registry: CollectorRegistry, outcome: str) -> float:
    return registry.get_sample_value("ocricr_jobs_total", {"kind": KIND, "outcome": outcome}) or 0.0


def spec(key: str = "k1", max_attempts: int = 3) -> JobSpec:
    return JobSpec(KIND, TENANT, key, {"document_id": DocumentId.new()}, max_attempts)


def test_success_runs_in_the_jobs_tenant_and_is_counted(spans: InMemorySpanExporter) -> None:
    handler = Recorder()
    worker, queue, registry = make(handler)
    job_id = queue.enqueue(spec())
    assert worker.run_once() is True
    assert worker.run_once() is False
    assert queue.state(job_id) is JobState.SUCCEEDED
    ((ctx, tenant),) = handler.seen
    assert tenant == TENANT
    assert ctx.attempt == 1
    assert count(registry, "succeeded") == 1
    (span,) = spans.get_finished_spans()
    assert span.name == f"job {KIND}"
    assert span.attributes is not None
    assert span.attributes["job.outcome"] == "succeeded"
    assert span.attributes["tenant.id"] == str(TENANT)


def test_permanent_failure_dead_letters_and_is_routed_once() -> None:
    handler = Recorder(PermanentJobError(SafeStr("file_type_unsupported")))
    worker, queue, registry = make(handler)
    job_id = queue.enqueue(spec())
    worker.run_once()
    assert queue.state(job_id) is JobState.DEAD
    assert count(registry, "dead") == 1
    assert handler.routed == []  # routing happens in the sweep, not inline
    assert worker.route_dead_letters() == 1
    assert handler.routed == [(job_id, "file_type_unsupported")]
    assert worker.route_dead_letters() == 0


def test_retryable_and_unexpected_failures_retry() -> None:
    clock = FakeClock()
    handler = Recorder(RetryableJobError(SafeStr("storage_unavailable")))
    worker, queue, registry = make(handler, clock)
    job_id = queue.enqueue(spec(max_attempts=2))
    worker.run_once()
    assert queue.state(job_id) is JobState.QUEUED
    assert count(registry, "retry") == 1
    handler.behaviour = ValueError(CANARY)
    clock.advance(timedelta(seconds=2))
    worker.run_once()
    assert queue.dead_letters(TENANT) == [(job_id, "unexpected:ValueError")]


def test_unexpected_error_text_never_reaches_logs_reasons_or_spans(
    logs: io.StringIO, spans: InMemorySpanExporter
) -> None:
    handler = Recorder(ValueError(CANARY))
    worker, queue, _ = make(handler)
    queue.enqueue(spec(max_attempts=1))
    worker.run_once()
    worker.route_dead_letters()
    assert "job.unexpected_error" in logs.getvalue()
    assert "ValueError" in logs.getvalue()
    assert CANARY not in logs.getvalue()
    assert all(CANARY not in str(r) for r in handler.routed)
    for span in spans.get_finished_spans():
        assert CANARY not in str(span.attributes)
        assert all(CANARY not in str(e.attributes) for e in span.events)


def test_heartbeat_keeps_a_long_job_leased() -> None:
    handler = Recorder(sleep=1.0)
    lease = timedelta(seconds=0.3)
    worker, queue, registry = make(handler, SystemClock(), lease=lease)
    queue.enqueue(spec())
    claimed_by_other: list[object] = []

    def try_claim() -> None:
        time.sleep(0.6)  # past the original lease, inside the heartbeat-extended one
        claimed_by_other.append(queue.claim([KIND], lease=lease))

    other = threading.Thread(target=try_claim)
    other.start()
    worker.run_once()
    other.join()
    assert claimed_by_other == [None]
    assert count(registry, "succeeded") == 1


def test_failed_routing_is_retried_on_the_next_sweep() -> None:
    handler = Recorder(PermanentJobError(SafeStr("decode_failed")))
    worker, queue, _ = make(handler)
    queue.enqueue(spec())
    worker.run_once()
    handler.fail_routing = True
    assert worker.route_dead_letters() == 0
    handler.fail_routing = False
    assert worker.route_dead_letters() == 1


def test_lease_lost_result_is_discarded() -> None:
    clock = FakeClock()

    class Slow(Recorder):
        def run(self, ctx: JobContext) -> None:
            clock.advance(timedelta(seconds=120))  # lease expires; another worker takes over
            assert queue.claim([KIND], lease=timedelta(seconds=60)) is not None

    handler = Slow()
    worker, queue, registry = make(handler, clock)
    queue.enqueue(spec())
    worker.run_once()
    assert count(registry, "lease_lost") == 1


def test_run_loop_processes_until_stopped() -> None:
    handler = Recorder()
    worker, queue, registry = make(handler, SystemClock())
    for n in range(5):
        queue.enqueue(spec(f"k{n}"))
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    deadline = time.monotonic() + 5
    while count(registry, "succeeded") < 5 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert count(registry, "succeeded") == 5


def test_one_handler_per_kind() -> None:
    with pytest.raises(ValueError, match="same job kind"):
        Worker(
            InMemoryJobQueue(FakeClock()),
            [Recorder(), Recorder()],
            FakeClock(),
            WorkerMetrics(CollectorRegistry()),
        )


def test_span_attributes_must_be_safe() -> None:
    with pytest.raises(UnsafeValueError, match="name"):
        safe_attributes({"name": CANARY})
    assert safe_attributes({"pages": 3, "stage": SafeStr("crop"), "none": None}) == {
        "pages": 3,
        "stage": "crop",
    }


def test_failure_reasons_must_be_safe() -> None:
    with pytest.raises(TypeError):
        PermanentJobError(CANARY)  # type: ignore[arg-type]


def test_the_start_event_logs_the_job_kinds_under_strict_logging(logs: io.StringIO) -> None:
    """Found in step 18d: strict logging (every environment but production) refused the kinds
    as plain ``str``, so the worker died at start in the development stack."""
    from ocricr.worker.main import log_started

    log_started(["pipeline.decode", "export.deliver"])
    log_started([])
    lines = [line for line in logs.getvalue().splitlines() if "worker.started" in line]
    assert len(lines) == 2
    assert '"kinds":["pipeline.decode","export.deliver"]' in lines[0]
