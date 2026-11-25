"""Job handler contract (ADR 0034). Feature modules implement handlers; ``ocricr.worker`` runs them.

A handler does one stage for one reference (document, page, upload). It must be **idempotent**: the
queue delivers at least once, so a handler may run again after a crash. Handlers write outputs
write-once and enqueue follow-up jobs in the same transaction as their state change.

Failures:

- ``PermanentJobError(reason)``: retrying cannot help (unsupported file, missing data). The job is
  dead-lettered at once.
- ``RetryableJobError(reason)``: a transient problem; the job is retried with backoff.
- Any other exception is treated as retryable with the reason ``unexpected:<ExceptionType>``.
  Exception messages are never stored or logged (they may contain document content).

When a job is dead-lettered, the worker calls the handler's ``on_dead_letter`` (if it has one), so
the affected document or upload is routed to an exception state with the reason. No silent failures.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from ocricr.core.ids import JobId, TenantId
from ocricr.core.safe import SafeStr


class JobFailure(Exception):  # noqa: N818 - a family of failure signals, not an error type
    """Base of the explicit job failures. ``reason`` is a code-defined error kind."""

    def __init__(self, reason: SafeStr) -> None:
        if not isinstance(reason, SafeStr):
            raise TypeError("job failure reasons must be SafeStr error kinds")
        super().__init__(str(reason))
        self.reason = reason


class PermanentJobError(JobFailure):
    """Retrying cannot help: dead-letter now."""


class RetryableJobError(JobFailure):
    """Transient failure: retry with backoff, dead-letter after ``max_attempts``."""


@dataclass(frozen=True, slots=True)
class JobContext:
    job_id: JobId
    kind: str
    tenant: TenantId
    payload: Mapping[str, object]
    attempt: int
    started_at: datetime


@runtime_checkable
class JobHandler(Protocol):
    kind: str
    """The job kind this handler runs, e.g. ``pipeline.preprocess``."""

    def run(self, ctx: JobContext) -> None:
        """Do the work. Runs inside ``tenant_scope(ctx.tenant)``."""
        ...


@runtime_checkable
class DeadLetterAware(Protocol):
    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        """Route the job's subject to an exception state. Runs inside ``tenant_scope``."""
        ...
