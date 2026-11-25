"""Job queue interface for idempotent, retryable pipeline jobs (BUILD_PLAN §2.1, §4.1).

The backend (PostgreSQL-backed or Valkey-backed) is chosen in ADR 0005 and implemented in Phase 1.
``InMemoryJobQueue`` is the reference implementation used by the contract tests.

Semantics every backend must provide:

- **Idempotent enqueue:** the same ``(tenant, idempotency_key)`` returns the existing job.
- **Leases:** a claimed job is invisible to other workers until its lease expires. A worker that
  dies loses the lease and the job is claimed again; that counts as an attempt.
- **Retries with backoff**, then **dead-letter** after ``max_attempts``.
- **Stale workers are fenced:** completing or failing with an expired or superseded lease raises
  ``LeaseLostError``.
- **Payloads carry references only** (IDs, enums, numbers, SafeStr), never document content or PII;
  enforced at enqueue time.
- **Dead letters are routed:** every dead job, whether its handler failed or its worker died on the
  last attempt, stays in ``unrouted_dead_letters`` until ``mark_routed`` confirms its subject was
  moved to an exception state (ADR 0034). Routing must be idempotent: two workers may route the
  same job.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol

from ocricr.core.clock import Clock
from ocricr.core.ids import JobId, TenantId
from ocricr.core.safe import SafeStr, check_safe_mapping

_KIND_RE: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
_IDEMPOTENCY_RE: Final = re.compile(r"^[A-Za-z0-9_.:/\-]{1,200}$")


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    DEAD = "dead"


class QueueError(Exception):
    pass


class LeaseLostError(QueueError):
    """The worker's lease expired or was superseded; it must stop and not write results."""


class JobNotFoundError(QueueError):
    pass


@dataclass(frozen=True, slots=True)
class JobSpec:
    kind: str
    """Dotted snake_case job type, e.g. ``pipeline.preprocess``."""
    tenant: TenantId
    idempotency_key: str
    """Stable key derived from IDs, e.g. ``preprocess:doc_<hex>:v1``."""
    payload: Mapping[str, object] = field(default_factory=dict)
    max_attempts: int = 5

    def __post_init__(self) -> None:
        if not _KIND_RE.fullmatch(self.kind):
            raise ValueError("job kind must be dotted snake_case")
        if not _IDEMPOTENCY_RE.fullmatch(self.idempotency_key):
            raise ValueError("idempotency key must be 1-200 chars from [A-Za-z0-9_.:/-]")
        if not 1 <= self.max_attempts <= 100:
            raise ValueError("max_attempts must be between 1 and 100")
        check_safe_mapping(self.payload)
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))


@dataclass(frozen=True, slots=True)
class DeadJob:
    job_id: JobId
    spec: JobSpec
    attempts: int
    reason: SafeStr


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    job_id: JobId
    spec: JobSpec
    attempt: int
    """1 for the first run."""
    lease_token: str
    lease_expires_at: datetime


class JobQueue(Protocol):
    def enqueue(self, spec: JobSpec) -> JobId: ...

    def claim(self, kinds: Collection[str], *, lease: timedelta) -> ClaimedJob | None:
        """Claim the oldest runnable job of one of ``kinds``, or None if there is none."""
        ...

    def heartbeat(self, job: ClaimedJob, *, lease: timedelta) -> ClaimedJob:
        """Extend the lease. Raises LeaseLostError if the lease is no longer held."""
        ...

    def complete(self, job: ClaimedJob) -> None: ...

    def fail(self, job: ClaimedJob, *, reason: SafeStr, retryable: bool) -> JobState:
        """Record a failure; returns QUEUED (will retry) or DEAD."""
        ...

    def state(self, job_id: JobId) -> JobState: ...

    def dead_letters(self, tenant: TenantId) -> list[tuple[JobId, SafeStr]]:
        """Dead jobs of a tenant with their last failure reason."""
        ...

    def unrouted_dead_letters(self, kinds: Collection[str], *, limit: int = 100) -> list[DeadJob]:
        """Dead jobs of ``kinds`` whose subject has not yet been routed to an exception state."""
        ...

    def mark_routed(self, job_id: JobId) -> None:
        """Record that a dead job's subject was routed. Idempotent."""
        ...


def exponential_backoff(attempt: int) -> timedelta:
    """Delay before retry after ``attempt`` failures: 2s, 4s, 8s ... capped at 10 minutes."""
    return min(timedelta(seconds=2**attempt), timedelta(minutes=10))


@dataclass(slots=True)
class _Job:
    job_id: JobId
    spec: JobSpec
    state: JobState
    available_at: datetime
    enqueued_at: datetime
    attempts: int = 0
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    last_reason: SafeStr | None = None
    routed: bool = False


class InMemoryJobQueue:
    """Reference implementation for tests. Not for production: single process, no persistence."""

    def __init__(
        self, clock: Clock, backoff: Callable[[int], timedelta] = exponential_backoff
    ) -> None:
        self._clock = clock
        self._backoff = backoff
        self._jobs: dict[JobId, _Job] = {}
        self._by_key: dict[tuple[TenantId, str], JobId] = {}

    def enqueue(self, spec: JobSpec) -> JobId:
        existing = self._by_key.get((spec.tenant, spec.idempotency_key))
        if existing is not None:
            return existing
        now = self._clock.now()
        job_id = JobId.new(self._clock)
        self._jobs[job_id] = _Job(job_id, spec, JobState.QUEUED, now, now)
        self._by_key[(spec.tenant, spec.idempotency_key)] = job_id
        return job_id

    def _runnable(self, job: _Job, now: datetime) -> bool:
        if job.state is JobState.QUEUED:
            return job.available_at <= now
        return (
            job.state is JobState.RUNNING
            and job.lease_expires_at is not None
            and job.lease_expires_at <= now
        )

    def claim(self, kinds: Collection[str], *, lease: timedelta) -> ClaimedJob | None:
        if lease <= timedelta(0):
            raise ValueError("lease must be positive")
        now = self._clock.now()
        candidates = [
            j for j in self._jobs.values() if j.spec.kind in kinds and self._runnable(j, now)
        ]
        for job in sorted(candidates, key=lambda j: (j.available_at, j.enqueued_at)):
            if job.state is JobState.RUNNING and job.attempts >= job.spec.max_attempts:
                # The last allowed attempt died without reporting back.
                self._kill(job, SafeStr("lease_expired"))
                continue
            job.attempts += 1
            job.state = JobState.RUNNING
            job.lease_token = secrets.token_hex(16)
            job.lease_expires_at = now + lease
            return ClaimedJob(job.job_id, job.spec, job.attempts, job.lease_token, now + lease)
        return None

    def _held(self, claimed: ClaimedJob) -> _Job:
        job = self._jobs.get(claimed.job_id)
        if job is None:
            raise JobNotFoundError("unknown job")
        if (
            job.state is not JobState.RUNNING
            or job.lease_token != claimed.lease_token
            or job.lease_expires_at is None
            or job.lease_expires_at <= self._clock.now()
        ):
            raise LeaseLostError("lease no longer held")
        return job

    def heartbeat(self, job: ClaimedJob, *, lease: timedelta) -> ClaimedJob:
        held = self._held(job)
        held.lease_expires_at = self._clock.now() + lease
        return ClaimedJob(job.job_id, job.spec, job.attempt, job.lease_token, held.lease_expires_at)

    def complete(self, job: ClaimedJob) -> None:
        held = self._held(job)
        held.state = JobState.SUCCEEDED
        held.lease_token = None
        held.lease_expires_at = None

    def fail(self, job: ClaimedJob, *, reason: SafeStr, retryable: bool) -> JobState:
        if not isinstance(reason, SafeStr):
            raise TypeError("failure reason must be a SafeStr (a code-defined error kind)")
        held = self._held(job)
        held.lease_token = None
        held.lease_expires_at = None
        held.last_reason = reason
        if not retryable or held.attempts >= held.spec.max_attempts:
            self._kill(held, reason)
        else:
            held.state = JobState.QUEUED
            held.available_at = self._clock.now() + self._backoff(held.attempts)
        return held.state

    def _kill(self, job: _Job, reason: SafeStr) -> None:
        job.state = JobState.DEAD
        job.last_reason = reason
        job.lease_token = None
        job.lease_expires_at = None

    def state(self, job_id: JobId) -> JobState:
        job = self._jobs.get(job_id)
        if job is None:
            raise JobNotFoundError("unknown job")
        return job.state

    def unrouted_dead_letters(self, kinds: Collection[str], *, limit: int = 100) -> list[DeadJob]:
        dead = [
            j
            for j in sorted(self._jobs.values(), key=lambda j: j.enqueued_at)
            if j.state is JobState.DEAD and not j.routed and j.spec.kind in kinds
        ]
        return [
            DeadJob(j.job_id, j.spec, j.attempts, j.last_reason or SafeStr("unknown"))
            for j in dead[:limit]
        ]

    def mark_routed(self, job_id: JobId) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            raise JobNotFoundError("unknown job")
        job.routed = True

    def dead_letters(self, tenant: TenantId) -> list[tuple[JobId, SafeStr]]:
        return [
            (j.job_id, j.last_reason or SafeStr("unknown"))
            for j in sorted(self._jobs.values(), key=lambda j: j.enqueued_at)
            if j.spec.tenant == tenant and j.state is JobState.DEAD
        ]
