"""Contract tests for JobQueue. Every backend must be added to the ``make_queue`` fixture."""

from collections.abc import Callable
from datetime import timedelta

import pytest

from ocricr.core.clock import FakeClock
from ocricr.core.ids import DocumentId, JobId, TenantId
from ocricr.core.queue import (
    InMemoryJobQueue,
    JobNotFoundError,
    JobQueue,
    JobSpec,
    JobState,
    LeaseLostError,
    exponential_backoff,
)
from ocricr.core.safe import SafeStr, UnsafeValueError

BACKENDS: dict[str, Callable[[FakeClock], JobQueue]] = {"memory": InMemoryJobQueue}
LEASE = timedelta(seconds=30)
TENANT = TenantId.new()
KIND = "pipeline.preprocess"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(params=sorted(BACKENDS))
def queue(request: pytest.FixtureRequest, clock: FakeClock) -> JobQueue:
    return BACKENDS[request.param](clock)


def spec(key: str = "preprocess:doc1", max_attempts: int = 3, **payload: object) -> JobSpec:
    return JobSpec(KIND, TENANT, key, payload or {"document_id": DocumentId.new()}, max_attempts)


def test_enqueue_is_idempotent_per_tenant(queue: JobQueue) -> None:
    first = queue.enqueue(spec())
    assert queue.enqueue(spec()) == first
    other_tenant = JobSpec(KIND, TenantId.new(), "preprocess:doc1")
    assert queue.enqueue(other_tenant) != first


def test_claim_complete(queue: JobQueue) -> None:
    job_id = queue.enqueue(spec())
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    assert claimed.job_id == job_id
    assert claimed.attempt == 1
    assert queue.state(job_id) is JobState.RUNNING
    assert queue.claim([KIND], lease=LEASE) is None  # leased jobs are invisible
    queue.complete(claimed)
    assert queue.state(job_id) is JobState.SUCCEEDED
    with pytest.raises(LeaseLostError):
        queue.complete(claimed)


def test_claim_filters_by_kind_and_orders_fifo(queue: JobQueue, clock: FakeClock) -> None:
    queue.enqueue(JobSpec("other.kind", TENANT, "o1"))
    a = queue.enqueue(spec("a"))
    clock.advance(timedelta(seconds=1))
    b = queue.enqueue(spec("b"))
    first, second = queue.claim([KIND], lease=LEASE), queue.claim([KIND], lease=LEASE)
    assert first is not None
    assert second is not None
    assert (first.job_id, second.job_id) == (a, b)
    assert queue.claim([KIND], lease=LEASE) is None


def test_retry_with_backoff_then_dead_letter(queue: JobQueue, clock: FakeClock) -> None:
    job_id = queue.enqueue(spec(max_attempts=2))
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    assert queue.fail(claimed, reason=SafeStr("decode_error"), retryable=True) is JobState.QUEUED
    assert queue.claim([KIND], lease=LEASE) is None  # backoff not elapsed
    clock.advance(exponential_backoff(1))
    retry = queue.claim([KIND], lease=LEASE)
    assert retry is not None
    assert retry.attempt == 2
    assert queue.fail(retry, reason=SafeStr("decode_error"), retryable=True) is JobState.DEAD
    assert queue.dead_letters(TENANT) == [(job_id, "decode_error")]
    assert queue.dead_letters(TenantId.new()) == []


def test_non_retryable_failure_goes_straight_to_dead_letter(queue: JobQueue) -> None:
    job_id = queue.enqueue(spec())
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    assert queue.fail(claimed, reason=SafeStr("unsupported"), retryable=False) is JobState.DEAD
    assert queue.state(job_id) is JobState.DEAD


def test_expired_lease_is_reclaimed_and_old_worker_fenced(
    queue: JobQueue, clock: FakeClock
) -> None:
    queue.enqueue(spec())
    stale = queue.claim([KIND], lease=LEASE)
    assert stale is not None
    clock.advance(LEASE)
    fresh = queue.claim([KIND], lease=LEASE)
    assert fresh is not None
    assert fresh.attempt == 2
    with pytest.raises(LeaseLostError):
        queue.complete(stale)
    with pytest.raises(LeaseLostError):
        queue.fail(stale, reason=SafeStr("x"), retryable=True)
    queue.complete(fresh)


def test_last_attempt_dying_dead_letters_the_job(queue: JobQueue, clock: FakeClock) -> None:
    job_id = queue.enqueue(spec(max_attempts=1))
    assert queue.claim([KIND], lease=LEASE) is not None
    clock.advance(LEASE)
    assert queue.claim([KIND], lease=LEASE) is None
    assert queue.state(job_id) is JobState.DEAD
    assert queue.dead_letters(TENANT) == [(job_id, "lease_expired")]


def test_heartbeat_extends_lease(queue: JobQueue, clock: FakeClock) -> None:
    queue.enqueue(spec())
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    clock.advance(LEASE - timedelta(seconds=1))
    extended = queue.heartbeat(claimed, lease=LEASE)
    clock.advance(timedelta(seconds=10))
    assert queue.claim([KIND], lease=LEASE) is None
    queue.complete(extended)
    with pytest.raises(LeaseLostError):
        queue.heartbeat(extended, lease=LEASE)


def test_payload_must_be_references_only() -> None:
    with pytest.raises(UnsafeValueError, match="customer_name"):
        spec(customer_name="Md. Rahim")
    with pytest.raises(TypeError):
        spec().payload["x"] = 1  # type: ignore[index]


@pytest.mark.parametrize(
    ("kind", "key", "attempts"),
    [("Bad Kind", "k", 3), (KIND, "has space", 3), (KIND, "", 3), (KIND, "k", 0), (KIND, "k", 101)],
)
def test_spec_validation(kind: str, key: str, attempts: int) -> None:
    with pytest.raises(ValueError, match=r"kind|key|max_attempts"):
        JobSpec(kind, TENANT, key, {}, attempts)


def test_failure_reason_must_be_safe(queue: JobQueue) -> None:
    queue.enqueue(spec())
    claimed = queue.claim([KIND], lease=LEASE)
    assert claimed is not None
    with pytest.raises(TypeError):
        queue.fail(claimed, reason="free text", retryable=True)  # type: ignore[arg-type]


def test_unknown_job_and_bad_lease(queue: JobQueue) -> None:
    with pytest.raises(JobNotFoundError):
        queue.state(JobId.new())
    with pytest.raises(ValueError, match="lease"):
        queue.claim([KIND], lease=timedelta(0))


def test_backoff_is_capped() -> None:
    assert exponential_backoff(1) == timedelta(seconds=2)
    assert exponential_backoff(20) == timedelta(minutes=10)


def test_claim_from_another_queue_is_unknown(queue: JobQueue, clock: FakeClock) -> None:
    other = InMemoryJobQueue(clock)
    other.enqueue(spec())
    foreign = other.claim([KIND], lease=LEASE)
    assert foreign is not None
    with pytest.raises(JobNotFoundError):
        queue.complete(foreign)
