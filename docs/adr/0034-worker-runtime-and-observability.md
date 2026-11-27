# 0034. Worker runtime, dead-letter routing and observability

- **Status:** Accepted
- **Date:** 2026-11-25
- **Deciders:** human (Phase 1 plan approval, §4.3, §5.16); agent
- **Related:** BUILD_PLAN §2.1, §2.5, §4.1, §6.2, §10; ADRs 0005, 0012, 0020; threat model T12, T14,
  T60

## Context

Pipeline stages run as idempotent jobs on the PostgreSQL queue (ADR 0005). Phase 1 step 4 adds what
every stage needs:
- the worker loop;
- the document lifecycle (BUILD_PLAN §2.5: every transition logged);
- per-stage timings;
- tracing and metrics.

It also adds a guarantee: a job that fails for good leaves its document in an exception state with a
reason, never only in a log (BUILD_PLAN §10).

## Decisions

**Handler contract** (`ocricr.core.jobs`, so feature modules implement handlers without importing the
worker):
- one `kind` per handler and a `run(ctx)` that is idempotent; failures are signalled by exception type:
  - `PermanentJobError(reason)`: dead-letter now;
  - `RetryableJobError(reason)`: retry with backoff;
  - any other exception: retry, recorded as `unexpected:<ExceptionType>`.
- Reasons are `SafeStr` error kinds. Exception messages are never stored, logged or put on spans; a
  test with a canary message checks all three.

**Worker loop** (`ocricr.worker`):
- claim → run inside `tenant_scope` and a span → complete or fail;
- a heartbeat thread extends the lease every third of the lease;
- if the lease was lost anyway, the result is discarded (`lease_lost`) and the job's new holder wins.
  The queue's fencing tokens enforce this (T12).
- When work was found, the next claim is immediate: a finished stage usually enqueued the next stage of
  the same document. Only an idle worker sleeps, backing off from 50 ms to 2 s.
- **`LISTEN/NOTIFY` is not used:** pg8000 only reads notifications when it reads from the socket, so
  waiting for one still needs polling. With the immediate re-claim, the idle back-off adds at most 2 s
  when a document arrives on an idle system, well inside the 30 s budget.

**Dead-letter routing by sweep**, not inline:
- The queue keeps every dead job "unrouted" until `mark_routed` (new queue contract methods, both
  backends, migration 0004). This covers two cases:
  - a handler that failed;
  - **a worker that died on the last attempt**, whose job is dead-lettered by the next claim without
    any handler running.
- Workers sweep unrouted dead letters of their kinds (every 30 s) and call the handler's
  `on_dead_letter`. A routing failure leaves the job unrouted for the next sweep.
- Routing must be idempotent.
- `pipeline.api.DocumentFailureRouting` moves the job's document to `failed` with the job's reason.
  Documents that already ended (exported, rejected) keep their state.
- The supervisors' exception queue (step 16) lists documents in `failed` and `rejected` with their
  reasons.

**Document lifecycle** (`pipeline.api.DocumentLifecycle`, tables `pipeline_documents`,
`pipeline_document_events`, `pipeline_stage_runs`, all under row-level security):
- transitions are checked against `ocricr.core.schemas.lifecycle`;
- a transition to the current state is a no-op, so retried jobs are harmless;
- every transition is written as an event with its actor and reason;
- **the follow-up jobs are enqueued in the same transaction**: a test rolls one back and finds neither
  the state change nor the job;
- events and stage runs are insert-only for the application role.

**Observability:**
- **Tracing:** OpenTelemetry API and SDK (Apache-2.0). One span per job, with attributes built by
  `safe_attributes`: dotted keys, safe values only. **No exporter is configured by default**, so
  nothing leaves the premises; a bank can add an exporter for its own collector later
  (`configure_tracing(processors=...)`).
- **Metrics:** `prometheus-client` (Apache-2.0 AND BSD-2-Clause) on an internal address
  (`worker.metrics_address`, default `127.0.0.1:9464`):
  - `ocricr_jobs_total{kind,outcome}`;
  - `ocricr_job_duration_seconds{kind}`;
  - `ocricr_dead_letters_routed_total{kind}`;
  - read from the database at scrape time: `ocricr_queue_jobs{kind,state}` and
    `ocricr_queue_oldest_queued_seconds{kind}`.

  Labels are job kinds, states and outcomes only. Tenant and document IDs stay out of labels
  (unbounded cardinality; and the per-document timings belong in `pipeline_stage_runs`).

**Startup:** `python -m ocricr.worker` refuses to start with a database role that could bypass
row-level security, or a non-UTF-8 database (ADR 0020). It stops cleanly on SIGTERM.

**Queue maintenance:** `PostgresJobQueue.prune_succeeded(older_than)` deletes old finished jobs. It
runs under the owner role, because the application role may not delete jobs. The schedule comes with
the deployment work (step 18).

## Deferred, with reasons

- **Monthly partitioning** of `pipeline_document_events` and `pipeline_stage_runs` (Phase 1 plan §5.1)
  is deferred to step 11. That is when the audit log, the largest append-only table, is designed, and
  all three get one partitioning scheme and maintenance job. Before any real data exists (1b), a later
  migration can convert the tables. **Done in step 11c** (migration 0013, ADR 0028 addendum).
- **OTLP exporter:** its package pulls in protobuf and an HTTP client stack; it will be added and
  license-checked when a bank asks to send traces to its own collector.

## Consequences

- New pipeline stages only implement `run` (plus `DocumentFailureRouting` when the payload has a
  document), register in `ocricr.worker.main.handlers`, and get leases, retries, routing, spans and
  metrics for free.
- A handler must not swallow errors to "keep going": it either finishes its work or raises, so the
  document ends in a result or an exception with a reason.
