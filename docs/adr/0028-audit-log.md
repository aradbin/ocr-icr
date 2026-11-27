# 0028. Audit log

- **Status:** Accepted
- **Date:** 2026-11-27
- **Deciders:** human (Phase 1 plan approval, §5.13); agent
- **Related:** Phase 1 plan §5.13, §10; threat model T33 (tampering with the audit trail), T20, T25;
  ADRs 0012, 0020, 0026, 0027

## Context

Banks must be able to show who did what to which document, and that nobody rewrote the record
afterwards. The plan fixes the outline:

- an append-only table partitioned by month, with no field values;
- a hash chain per tenant;
- an application role that can only insert and select;
- anchors in the log stream every 10 minutes and at shutdown;
- a verify command and an auditor endpoint;
- a benchmark against "every view is audited" at peak load.

It left open whether the chain is per tenant or global, and how to anchor.

## Options

- **Per-tenant chain** (chosen) or **one global chain.**
  - A global chain serializes every append of every tenant on one lock.
  - Its verification would also need to read every tenant's events, which crosses the row-level
    security every other table relies on.
  - Per-tenant chains keep verification inside one tenant's scope and let tenants append in
    parallel; the benchmark below shows that matters.
- **Anchoring:** to the structured log stream (chosen, plan §5.13), or to an external timestamping
  service. The latter breaks "nothing leaves the premises" (CLAUDE.md rule 2) unless the bank runs
  one. Direct SIEM export (syslog, CEF) is Phase 3.

## Decision

- **`core_audit_events`** (migration 0012):
  - partitioned by month on `at`; 24 monthly partitions are created up front;
  - forced row-level security on the parent **and on every partition**, as defence in depth;
  - columns: tenant, sequence number, time, event type, actor kind (`user`, `api_client`,
    `system`, `anonymous`) and actor ID, targets (a map of typed IDs), outcome (`success`,
    `failure`, `denied`), a constant reason code, request ID, client address, and hash;
  - **no field values**, ever.
- **The application role may only `INSERT` and `SELECT`** the events. It holds no grant at all on
  the partitions, so it reaches them only through the parent and its policy (T33).
  `core_audit_chain_heads` takes inserts, plus updates of seq, hash and time only.
- **Hash chain per tenant:**
  - `hash = SHA-256(previous hash ‖ canonical JSON)`, where the canonical JSON is versioned and has
    sorted keys, compact separators, UTC times in microseconds and typed IDs as text.
  - The first event chains from 32 zero bytes.
  - `AuditLog.append` runs **inside the caller's transaction** with a row lock on the tenant's
    chain head, so an action and its audit record commit together or not at all, and concurrent
    appends form one gap-free chain.
  - The client address is stored as validated text rather than `inet`, because the database's
    rendering of `inet` values (`/32`) would change the hashed bytes.
- **Fail closed:** there is no default partition. An event for a month without a partition fails,
  and with it the action, rather than going unaudited.
  - `ocricr-admin partitions --months N` (migration role) creates the coming months of every
    partitioned table. Banks schedule it monthly.
  - The worker warns in the log 60 days before the last partition of any table ends, and logs an
    error once it has (`core.partitions`).
- **Anchoring:** the worker writes each tenant's head (`audit.anchor`: tenant, sequence number and
  hash) to the log stream at start, every 10 minutes (`worker.audit_anchor_seconds`) and at
  shutdown.
  - Two kernel types keep these log fields PII-safe: `Digest` (exactly 64 lowercase hex characters)
    and `Count` (a counter that may exceed the integer cap meant to catch identifiers).
- **Verification:** both ways recompute the tenant's chain and report `hash_mismatch` (edited
  event), `sequence_gap` (deleted event), `head_mismatch`, or `anchor_mismatch` (truncated or
  consistently rewritten chain).
  - `ocricr-admin audit verify --tenant ... [--anchors export.jsonl]` also checks the anchors found
    in an exported log stream.
  - `GET /api/v1/audit/verify` (`audit.read`) returns the head, for comparison with the SIEM.
  - Every verification is itself audited.
- **Events recorded now:**
  - sign-in success and failure, with the reason code (`mfa_missing`, `login_unknown`, …);
  - sign-out and replaced sessions;
  - re-authentication;
  - session expiry (`idle_timeout`, `absolute_timeout`);
  - the role bootstrap;
  - audit verification.

  Views of pages, crops and unmasked values, keyed values, task assignment, exceptions, change
  requests and exports are added by the steps that build them, in the same transaction as the action.

## Evidence

- **Tests:** `backend/tests/db/test_audit.py`, against PostgreSQL. They cover:
  - chaining, per-tenant isolation and request and client context;
  - 8 concurrent writers producing one gap-free chain of 200 events;
  - tampering detected:
    - an edited event;
    - a deleted event;
    - a truncated chain with a forged head (caught only by anchors);
    - a chain rewritten consistently by an insider who recomputes the hashes (caught only by
      anchors);
  - the application role refused update, delete, truncate, direct partition writes and head
    re-keying;
  - partitions failing closed and being extended, with forced RLS on the new ones;
  - the horizon warnings;
  - anchors in the log and the CLI checking them;
  - the sign-in events end to end;
  - the auditor route.
- **Benchmark** (`OCRICR_BENCH=1 pytest backend/tests/db/test_audit_benchmark.py`; cloud session,
  4 cores; indicative only):

  | Writers | Tenants | Appends per second |
  |---|---|---|
  | 1 process, 1 to 16 threads | 1 | 215 (limited by the Python client, not the lock) |
  | 4 processes | 1 | **310** (the chain lock serializes) |
  | 4 processes | 4 | 949 |

  Each append here is its own transaction, so this is a lower bound: in production it shares the
  action's commit. A large pilot (100 operators, a crop view every 3 seconds each) needs about 33
  appends per second per tenant, so batching appends (the plan's fallback) is not needed. It is
  revisited with the bank's volumes (plan §2 item 6), measured on the reference hardware.

## Consequences

- An insider with full database access can still rewrite the chain consistently. Only the anchors,
  stored outside the database in the bank's SIEM, catch that. Banks must forward the log stream,
  and the installation guide (step 18) says so.
- Partitions need monthly maintenance; forgetting it eventually blocks audited actions, by design.
  The 60-day warning gives operators time.
- Audit retention (dropping old partitions under the migration role) follows the bank's policy and
  comes with the retention jobs. The application can never delete events.
- One more indexed row lock per audited action, per tenant. Events from different tenants never
  wait for each other.

## Addendum (step 11c): one partitioning scheme for the append-only tables

As ADR 0034 planned, `pipeline_document_events` and `pipeline_stage_runs` are partitioned by month
too (migration 0013), so the three append-only tables share one scheme and one maintenance command.

- **Partition keys:** `at` for document events, `started_at` for stage runs. Partitions run from
  2026-01 to 2028-10 (the audit log's horizon); `ocricr-admin partitions` extends all three.
- **Conversion:** each table is rebuilt as a partitioned table and its rows copied, keeping IDs.
  The identity continues after the largest one, and the downgrade rebuilds the plain tables with
  their rows. Both directions are tested with rows of two tenants.
- **Policies and grants:** forced row-level security on parents and partitions, and insert and
  select only for the application role, as before.
- **Catalog-driven helpers:** `core.partitions` finds partitioned tables in the PostgreSQL
  catalog, so `core` needs no list of other modules' tables.
- **PostgreSQL 18 detail:** named NOT NULL constraints collide while the old and new tables
  coexist. The migration gives them their usual names back, and the schema-drift test confirms
  it.
