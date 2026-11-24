# 0005. Job queue: PostgreSQL-backed for the MVP

- **Status:** Accepted for the approach. The implementation (our own adapter or a library) is chosen
  in a Phase 1 spike against the contract tests and benchmarks.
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
