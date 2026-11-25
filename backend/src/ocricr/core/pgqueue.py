"""PostgreSQL-backed ``JobQueue`` (ADR 0005 addendum, ADR 0020).

One table, ``core_jobs``. Claiming uses ``SELECT … FOR UPDATE SKIP LOCKED`` so concurrent workers
never take the same job. A claimed job's ``available_at`` moves to its lease expiry, so a single
index serves both new jobs and jobs whose worker died. Every claim gets a fresh random lease token;
``heartbeat``, ``complete`` and ``fail`` only act on a row that still holds that token and an
unexpired lease, which fences stale workers (T12).

Time comes from the injected ``Clock`` (contract tests use a fake clock). Production uses the system
clock: hosts must be NTP-synchronized, and leases (tens of seconds) are far longer than normal skew.

``core_jobs`` is deliberately **not** tenant-scoped by row-level security: workers claim jobs across
tenants before entering a tenant scope. It holds references only (enforced at enqueue, T13), and
``dead_letters`` filters by tenant explicitly.
"""

from __future__ import annotations

import math
import secrets
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final

from sqlalchemy import Connection, Engine, and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.ids import EntityId, JobId, TenantId
from ocricr.core.queue import (
    ClaimedJob,
    DeadJob,
    JobNotFoundError,
    JobSpec,
    JobState,
    LeaseLostError,
    exponential_backoff,
)
from ocricr.core.safe import SafeStr
from ocricr.core.tables import core_jobs

_LEASE_EXPIRED: Final = SafeStr("lease_expired")
_MAX_CLAIM_SCAN: Final = 20
"""Expired last attempts dead-lettered per claim call before giving up for this call."""


# ---------------------------------------------------------------- payload codec


def encode_payload(payload: Mapping[str, object]) -> dict[str, Any]:
    """JSON form of a safe-value payload, tagged so it decodes to the same types.

    Enum members are stored as their value and decode as ``SafeStr``.
    """
    return {key: _encode(value) for key, value in payload.items()}


def _encode(value: object) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return {"$s": str(SafeStr(value.value))}
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("payload floats must be finite")
        return value
    if isinstance(value, SafeStr):
        return {"$s": str(value)}
    if isinstance(value, EntityId):
        return {"$id": str(value)}
    if isinstance(value, datetime):
        return {"$dt": value.isoformat()}
    if isinstance(value, timedelta):
        return {"$td": (value.days * 86_400 + value.seconds) * 1_000_000 + value.microseconds}
    if isinstance(value, tuple | list | frozenset):
        kind = type(value).__name__
        return {"$seq": [_encode(v) for v in value], "$k": kind}
    raise TypeError(f"type {type(value).__name__} cannot be stored in a job payload")


def decode_payload(data: Mapping[str, Any]) -> dict[str, object]:
    return {key: _decode(value) for key, value in data.items()}


def _decode(value: Any) -> object:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, dict) and len(value) == 1:
        ((tag, inner),) = value.items()
        if tag == "$s":
            return SafeStr(inner)
        if tag == "$id":
            return EntityId.parse_any(inner)
        if tag == "$dt":
            return datetime.fromisoformat(inner)
        if tag == "$td":
            return timedelta(microseconds=inner)
    if isinstance(value, dict) and set(value) == {"$seq", "$k"}:
        items = [_decode(v) for v in value["$seq"]]
        factory: Callable[[list[object]], object] = {
            "tuple": tuple,
            "list": list,
            "frozenset": frozenset,
        }[value["$k"]]
        return factory(items)
    raise ValueError("unrecognized payload encoding")


# ---------------------------------------------------------------- queue


class PostgresJobQueue:
    """``JobQueue`` on PostgreSQL. ``engine`` is the application role's engine."""

    def __init__(
        self,
        engine: Engine,
        clock: Clock,
        backoff: Callable[[int], timedelta] = exponential_backoff,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._backoff = backoff

    # -- enqueue

    def enqueue(self, spec: JobSpec, *, conn: Connection | None = None) -> JobId:
        """Enqueue, or return the existing job for ``(tenant, idempotency_key)``.

        Pass ``conn`` to enqueue in the caller's transaction, together with the state change that
        caused the job, so neither can be lost without the other.
        """
        if conn is not None:
            return self._enqueue(conn, spec)
        with self._engine.begin() as own:
            return self._enqueue(own, spec)

    def _enqueue(self, conn: Connection, spec: JobSpec) -> JobId:
        now = self._clock.now()
        job_id = JobId.new(self._clock)
        statement = (
            pg_insert(core_jobs)
            .values(
                id=job_id,
                tenant_id=spec.tenant,
                kind=spec.kind,
                idempotency_key=spec.idempotency_key,
                payload=encode_payload(spec.payload),
                max_attempts=spec.max_attempts,
                state=JobState.QUEUED.value,
                attempts=0,
                available_at=now,
                enqueued_at=now,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
            .returning(core_jobs.c.id)
        )
        inserted = conn.execute(statement).scalar_one_or_none()
        if inserted is not None:
            return inserted  # type: ignore[no-any-return]
        existing = conn.execute(
            select(core_jobs.c.id).where(
                core_jobs.c.tenant_id == spec.tenant,
                core_jobs.c.idempotency_key == spec.idempotency_key,
            )
        ).scalar_one()
        return existing  # type: ignore[no-any-return]

    # -- claim

    def claim(self, kinds: Collection[str], *, lease: timedelta) -> ClaimedJob | None:
        if lease <= timedelta(0):
            raise ValueError("lease must be positive")
        kinds = list(kinds)
        if not kinds:
            return None
        with self._engine.begin() as conn:
            for _ in range(_MAX_CLAIM_SCAN):
                now = self._clock.now()
                row = conn.execute(
                    select(core_jobs)
                    .where(
                        core_jobs.c.kind.in_(kinds),
                        core_jobs.c.state.in_([JobState.QUEUED.value, JobState.RUNNING.value]),
                        core_jobs.c.available_at <= now,
                    )
                    .order_by(core_jobs.c.available_at, core_jobs.c.enqueued_at)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                ).one_or_none()
                if row is None:
                    return None
                if row.state == JobState.RUNNING.value and row.attempts >= row.max_attempts:
                    # The last allowed attempt died without reporting back.
                    self._kill(conn, row.id, _LEASE_EXPIRED, now)
                    continue
                token = secrets.token_hex(16)
                expires = now + lease
                conn.execute(
                    update(core_jobs)
                    .where(core_jobs.c.id == row.id)
                    .values(
                        state=JobState.RUNNING.value,
                        attempts=row.attempts + 1,
                        lease_token=token,
                        lease_expires_at=expires,
                        available_at=expires,
                    )
                )
                spec = JobSpec(
                    row.kind,
                    row.tenant_id,
                    row.idempotency_key,
                    decode_payload(row.payload),
                    row.max_attempts,
                )
                return ClaimedJob(row.id, spec, row.attempts + 1, token, expires)
        return None

    # -- lease holders

    def _held(self, conn: Connection, job: ClaimedJob, now: datetime) -> Any:
        row = conn.execute(
            select(core_jobs).where(core_jobs.c.id == job.job_id).with_for_update()
        ).one_or_none()
        if row is None:
            raise JobNotFoundError("unknown job")
        if (
            row.state != JobState.RUNNING.value
            or row.lease_token != job.lease_token
            or row.lease_expires_at is None
            or row.lease_expires_at <= now
        ):
            raise LeaseLostError("lease no longer held")
        return row

    def heartbeat(self, job: ClaimedJob, *, lease: timedelta) -> ClaimedJob:
        with self._engine.begin() as conn:
            now = self._clock.now()
            self._held(conn, job, now)
            expires = now + lease
            conn.execute(
                update(core_jobs)
                .where(core_jobs.c.id == job.job_id)
                .values(lease_expires_at=expires, available_at=expires)
            )
        return ClaimedJob(job.job_id, job.spec, job.attempt, job.lease_token, expires)

    def complete(self, job: ClaimedJob) -> None:
        with self._engine.begin() as conn:
            now = self._clock.now()
            self._held(conn, job, now)
            conn.execute(
                update(core_jobs)
                .where(core_jobs.c.id == job.job_id)
                .values(
                    state=JobState.SUCCEEDED.value,
                    lease_token=None,
                    lease_expires_at=None,
                    finished_at=now,
                )
            )

    def fail(self, job: ClaimedJob, *, reason: SafeStr, retryable: bool) -> JobState:
        if not isinstance(reason, SafeStr):
            raise TypeError("failure reason must be a SafeStr (a code-defined error kind)")
        with self._engine.begin() as conn:
            now = self._clock.now()
            row = self._held(conn, job, now)
            if not retryable or row.attempts >= row.max_attempts:
                self._kill(conn, job.job_id, reason, now)
                return JobState.DEAD
            conn.execute(
                update(core_jobs)
                .where(core_jobs.c.id == job.job_id)
                .values(
                    state=JobState.QUEUED.value,
                    lease_token=None,
                    lease_expires_at=None,
                    last_reason=str(reason),
                    available_at=now + self._backoff(row.attempts),
                )
            )
            return JobState.QUEUED

    def _kill(self, conn: Connection, job_id: JobId, reason: SafeStr, now: datetime) -> None:
        conn.execute(
            update(core_jobs)
            .where(core_jobs.c.id == job_id)
            .values(
                state=JobState.DEAD.value,
                lease_token=None,
                lease_expires_at=None,
                last_reason=str(reason),
                finished_at=now,
            )
        )

    # -- inspection

    def state(self, job_id: JobId) -> JobState:
        with self._engine.connect() as conn:
            value = conn.execute(
                select(core_jobs.c.state).where(core_jobs.c.id == job_id)
            ).scalar_one_or_none()
        if value is None:
            raise JobNotFoundError("unknown job")
        return JobState(value)

    def unrouted_dead_letters(self, kinds: Collection[str], *, limit: int = 100) -> list[DeadJob]:
        kinds = list(kinds)
        if not kinds:
            return []
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(core_jobs)
                .where(
                    core_jobs.c.state == JobState.DEAD.value,
                    core_jobs.c.routed_at.is_(None),
                    core_jobs.c.kind.in_(kinds),
                )
                .order_by(core_jobs.c.enqueued_at)
                .limit(limit)
            ).all()
        return [
            DeadJob(
                r.id,
                JobSpec(
                    r.kind,
                    r.tenant_id,
                    r.idempotency_key,
                    decode_payload(r.payload),
                    r.max_attempts,
                ),
                r.attempts,
                SafeStr(r.last_reason or "unknown"),
            )
            for r in rows
        ]

    def mark_routed(self, job_id: JobId) -> None:
        with self._engine.begin() as conn:
            found = conn.execute(
                update(core_jobs)
                .where(core_jobs.c.id == job_id)
                .values(routed_at=self._clock.now())
                .returning(core_jobs.c.id)
            ).scalar_one_or_none()
        if found is None:
            raise JobNotFoundError("unknown job")

    def stats(self) -> list[tuple[str, str, int, datetime | None]]:
        """(kind, state, count, oldest available_at) for unfinished and dead jobs (metrics)."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(
                    core_jobs.c.kind,
                    core_jobs.c.state,
                    func.count(),
                    func.min(core_jobs.c.available_at),
                )
                .where(
                    core_jobs.c.state.in_(
                        [s.value for s in (JobState.QUEUED, JobState.RUNNING, JobState.DEAD)]
                    )
                )
                .group_by(core_jobs.c.kind, core_jobs.c.state)
            ).all()
        return [(r[0], r[1], int(r[2]), r[3]) for r in rows]

    def prune_succeeded(self, older_than: timedelta) -> int:
        """Delete succeeded jobs finished before ``now - older_than`` (keeps the table small).

        A maintenance task: needs an engine of the owner role, because the application role may not
        delete jobs.
        """
        cutoff = self._clock.now() - older_than
        with self._engine.begin() as conn:
            result = conn.execute(
                delete(core_jobs).where(
                    core_jobs.c.state == JobState.SUCCEEDED.value,
                    core_jobs.c.finished_at < cutoff,
                )
            )
        return int(result.rowcount)

    def dead_letters(self, tenant: TenantId) -> list[tuple[JobId, SafeStr]]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(core_jobs.c.id, core_jobs.c.last_reason)
                .where(
                    and_(
                        core_jobs.c.tenant_id == tenant,
                        core_jobs.c.state == JobState.DEAD.value,
                    )
                )
                .order_by(core_jobs.c.enqueued_at)
            ).all()
        return [(r.id, SafeStr(r.last_reason or "unknown")) for r in rows]


__all__ = ["PostgresJobQueue", "decode_payload", "encode_payload"]
