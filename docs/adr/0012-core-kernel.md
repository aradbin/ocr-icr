# 0012. Core kernel: typed IDs, safe values, PII-safe logging, storage and queue contracts

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval); agent
- **Related:** BUILD_PLAN §2.1, §2.2, §4.1, §4.2 item 6, §5.2; ADR 0002; ADRs 0004 (storage) and
  0005 (queue) will choose backends against the contracts defined here.

## Context

Phase 0 plan §4.2–§4.3 and step 3 of the work breakdown call for a small shared kernel in
`ocricr.core`: configuration, IDs, tenancy, a PII-safe logger, and storage and queue *interfaces*
(no production backends until ADRs 0004 and 0005). Everything later builds on these, so they must
encode the platform's rules (tenant isolation, idempotent jobs, no PII in logs) rather than leave them
to each module.

## Decisions

### Runtime libraries

**Pydantic v2** (MIT) for schemas and validation, **pydantic-settings** (MIT) for configuration. Both
are already implied by FastAPI (fixed in BUILD_PLAN §2.2) and are the standard for typed settings.
Alternative considered: stdlib dataclasses plus a hand-written env loader; rejected because the
Phase 0 schemas (Form Definition, result) need Pydantic's JSON Schema export anyway. Their dependency
`typing_extensions` is PSF-2.0, pending the allowlist decision in ADR 0003.

### Identifiers (`core.ids`)

- One class per entity (`TenantId`, `BatchId`, `DocumentId`, `PageId`, `JobId`, `UserId`), so mypy
  rejects mixing them, and they never compare equal across types.
- UUIDv7 (RFC 9562): time-ordered for index locality; implemented locally because `uuid.uuid7` is
  only in Python 3.14+ (ADR 0003 keeps us on 3.13).
- Text form `<3-letter prefix>_<32 hex>`; parsing checks the prefix. Parse errors never echo input.
- Pydantic integration: IDs validate from and serialize to their text form.

### Safe values (`core.safe`)

Rather than detecting PII in text, which is unreliable, only value types that cannot carry document
content are accepted in logs, metric labels and job payloads:

- `None`, `bool`, `float`, `int` with |value| < 10⁹ (NIDs, mobile and account numbers are long digit
  strings, easily passed as ints by mistake);
- enum members, typed IDs, aware `datetime`, `timedelta`;
- `SafeStr`: identifier-like code-defined strings (`[A-Za-z0-9_.:/-]{1,128}`, no run of 6+ digits);
- short sequences of the above.

**Plain `str` is never accepted.** Error messages name the field, never the value.

### Logging (`core.log`)

- `log.info("dotted.event_name", **safe_fields)`; JSON lines to stderr; tenant added from context.
- **Strict mode** (development and tests, default unless `environment=prod`): unsafe fields raise at
  the call site, so mistakes are caught by tests. **Production**: unsafe fields are replaced by
  `[redacted]` and listed in `redacted_fields`; logging never crashes the service.
- **Exceptions are logged as type, cause-chain types and stack frames only, never messages or
  locals**, because messages routinely contain the offending data.
- **Third-party records:** arguments are always dropped; the message template is kept in
  development and dropped in production (a library may embed data with an f-string). Python warnings
  are routed through the same path.
- Known residual risk: code that calls stdlib `logging` directly bypasses the field check. Mitigation:
  ruff bans `print`; a lint rule against direct `logging` use in `ocricr` will be added with the first
  module that needs logging, and the Phase 2 security gate adds automated PII-in-log tests over
  pipeline runs.

### Tenancy (`core.tenancy`)

A context variable holds the current tenant; `tenant_scope()` sets it for a request or job and
`require_tenant()` fails fast outside a scope.

### Storage contract (`core.storage`)

Synchronous `ObjectStore` protocol: `put/get/head/delete/list`, every call scoped by `TenantId`.

- **Write-once by default**; overwriting needs `overwrite=True` (originals must never change).
- Keys are validated relative paths (`ObjectKey`), built from IDs and code-defined names; no `..`,
  empty or absolute segments, no upload file names.
- Every object records size and SHA-256.
- Bytes in and out for now; streaming is added when the first backend needs it (multi-hundred-page
  PDFs), behind the same protocol.
- `InMemoryObjectStore` is the reference implementation; contract tests run against every backend.

Synchronous because workers are synchronous and FastAPI can run sync calls in its thread pool; an
async variant can wrap it later if profiling shows a need.

### Queue contract (`core.queue`)

`JobQueue` protocol with the semantics BUILD_PLAN §4.1 requires:

- **Idempotent enqueue** on `(tenant, idempotency_key)`.
- **Leases with fencing tokens:** a stale worker's `complete`/`fail` raises `LeaseLostError`, so it
  cannot overwrite a newer attempt's results. `heartbeat` extends a lease.
- **Retries with exponential backoff** (2 s doubling, capped at 10 min) and **dead-letter** after
  `max_attempts`; a lease that expires on the last attempt dead-letters the job.
- **Payloads carry references only** (safe values), checked at enqueue. Failure reasons are
  `SafeStr` error kinds.
- `InMemoryJobQueue` is the reference implementation; contract tests run against every backend.

## Consequences

- Phase 1 backends (filesystem/S3 storage, PostgreSQL or Valkey queue) must pass the existing
  contract tests by adding themselves to the test fixtures.
- Developers must wrap code-defined strings in `SafeStr` to log them; this is deliberate friction.
- `int` fields of 10⁹ or more cannot be logged; byte counts above 1 GB must be logged as floats
  (e.g. megabytes). Intake size limits keep this rare.
