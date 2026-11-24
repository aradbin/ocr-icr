# 0005. Job queue: PostgreSQL-backed for the MVP

- **Status:** Accepted. Implementation chosen in the Phase 1 spike: our own PostgreSQL adapter (see the
  addendum).
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, which leaned this way); agent
- **Related:** BUILD_PLAN §2.1, §2.2, §4.1; ADR 0012 (queue contract), ADR 0017 (benchmarks)

## Context

Pipeline stages run as queued, idempotent jobs. The `JobQueue` contract (ADR 0012) requires:
- idempotent enqueue per tenant
- leases with **fencing tokens** (a stale worker can't commit)
- heartbeats
- exponential backoff
- dead-letter with a reason code
- payloads that hold references only

BUILD_PLAN §2.2 allows a PostgreSQL-backed queue for the MVP, or Valkey (never Redis ≥ 7.4).

## Options (checked 2026-11-24 on PyPI and the projects' repositories)

| Option | Licence | Latest | Fit |
|---|---|---|---|
| **Own adapter on PostgreSQL** (`SELECT … FOR UPDATE SKIP LOCKED`, one jobs table) | ours | — | Maps one-to-one onto our contract, including fencing tokens and tenant-scoped idempotency keys. No new service. About 200–300 lines, all covered by the existing contract tests. |
| **Procrastinate** | MIT | 3.12.0 (Nov 2026) | Mature PostgreSQL task queue with retries, locks, periodic tasks, sync and async. Its own job model and worker loop: our semantics (fencing, reference-only payloads, dead-letter reasons) need glue. The project is asking for more maintainers. |
| **PgQueuer** | MIT | 2.1.0 (Nov 2026) | Lean PostgreSQL queue on `SKIP LOCKED` with `LISTEN/NOTIFY`. Fast-moving API. |
| **Celery + Valkey** | BSD-3-Clause / BSD | 5.7.0 | Industry standard, but adds a Valkey service to operate, back up and secure at every tier, and its acknowledgement model doesn't give fencing. |
| arq (Redis protocol) | MIT | 0.28.0 (Apr 2026) | Needs Valkey; slower release cadence. |
| Dramatiq | LGPL | — | Weak copyleft in shipped code: needs approval. |

Sources: PyPI metadata for each package; [Procrastinate docs](https://procrastinate.readthedocs.io/);
[PgQueuer](https://github.com/janbjorge/PgQueuer).

## Decision

- **The queue lives in PostgreSQL** for the MVP. PostgreSQL is already required, backed up,
  replicated (Tier M) and secured, and transactional enqueue (job and state change in one
  transaction) removes a class of lost-job bugs.
- **Phase 1 spike, at least two candidates** (BUILD_PLAN §1 rule 2): our own `SKIP LOCKED` adapter and
  Procrastinate, both behind `JobQueue`, both run through the contract tests and the performance
  suite. Target: sustained throughput at twice the bank's peak volume on the reference hardware,
  claim latency, and recovery after a killed worker. The one that passes with less glue wins; the
  result is recorded as an addendum here.
- **Valkey** is not used for now; it would only be added for a cache, by a later ADR.

## Consequences

- No extra service at Tier S or M.
- PostgreSQL load grows with job volume. Jobs are small (references only); the jobs table is
  time-partitioned or pruned, and monitored from Phase 1.
- Tier L (government scale) may need a dedicated broker; that's a Phase 7 decision.

## Addendum (2026-11-24): implementation chosen in the Phase 1 spike

**Decision: our own `SELECT … FOR UPDATE SKIP LOCKED` adapter (`ocricr.core.pgqueue.PostgresJobQueue`)
on pg8000.** Procrastinate is not adopted.

### Evidence

`scripts/spikes/queue_benchmark.py` measured 2,000 jobs on PostgreSQL 18.7, on a 4-core cloud container
(indicative only, not reference hardware). Each worker is a separate process doing claim → complete in a
loop.

| Candidate | Enqueue/s | Claim+complete/s, 1 worker | Claim+complete/s, 4 workers | Claim p50 / p95 (4 workers) |
|---|---|---|---|---|
| **Own adapter, pg8000** | 495–540 | 162 | 580 | 2.9 / 4.6 ms |
| Own adapter, psycopg 3.3.9 | 745–800 | 221 | 754 | 2.3 / 3.5 ms |
| Procrastinate 3.12.0 (psycopg) | 730–785 | 252 | 601 | 3.1 / 5.5 ms |

All three exceed the provisional target of 100 jobs/s (Phase 1 plan §5.2) by 5× or more. A page
generates about ten jobs, so pg8000 with 4 workers handles about 58 pages per second. That is far above
a single bank's AOF volume. psycopg is about 30% faster per call; that doesn't justify asking for an
LGPL approval now.

**How well each fits the `JobQueue` contract** (ADR 0012):

| Requirement | Own adapter | Procrastinate |
|---|---|---|
| Idempotent enqueue per `(tenant, key)`, also after the job finished | Unique index; `ON CONFLICT DO NOTHING` | `queueing_lock` only deduplicates while a job is queued; a finished job can be enqueued again |
| Fencing tokens (stale worker can't complete) | Random token per claim, checked under row lock | None. Stalled jobs are retried by worker heartbeat; a slow original worker can still finish |
| Retries with our backoff, dead-letter with a reason code | Yes | Retry strategies exist; failure reasons are exception text, which may hold PII (ADR 0012 forbids storing it) |
| Reference-only payloads | Checked at enqueue (`check_safe_mapping`) | Arbitrary JSON |
| Enqueue in the caller's transaction | `enqueue(spec, conn=...)` | Possible with a shared psycopg connection |
| License | Ours | MIT, but **requires psycopg (LGPL-3.0)** in shipped code |

Making Procrastinate meet the contract would mean wrapping or replacing most of its job model. The
adapter is about 250 lines, all exercised by the shared contract tests.

### Tests

- The 15 shared contract tests now run against both `InMemoryJobQueue` and PostgreSQL, plus a new
  payload round-trip test.
- PostgreSQL-specific tests:
  - 8 concurrent workers over 200 jobs: every job is processed exactly once;
  - enqueue inside a transaction that is rolled back leaves no job;
  - **a worker process killed with SIGKILL mid-lease**: its job is reclaimed after the lease as attempt 2;
  - the application role can't delete jobs.

### Design notes

- `core_jobs` is **not** under row-level security: workers claim across tenants before entering a
  tenant scope. It holds references only (checked at enqueue, T13). The RLS guard test requires such
  exemptions to carry a written reason in `Table.info["rls_exempt"]`.
- A claimed job's `available_at` moves to its lease expiry, so one partial index
  (`kind, available_at, enqueued_at WHERE state IN ('queued','running')`) serves both new jobs and jobs
  whose worker died.
- Time comes from the injected clock. Production uses the system clock; hosts must be NTP-synchronized.
  Leases (tens of seconds) dwarf normal skew.
- Payloads are stored as tagged JSON that decodes to the same types: typed IDs, `SafeStr`, datetimes,
  timedeltas, sequences. Enum members arrive as `SafeStr` values.
- Wake-up by `LISTEN/NOTIFY` (polling as fallback) comes with the worker runtime (Phase 1 step 4).
- Pruning of finished jobs (retention of `succeeded` rows) is added with the worker runtime, and is
  measured there.
