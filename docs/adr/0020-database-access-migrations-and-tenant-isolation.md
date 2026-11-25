# 0020. Database access, migrations and tenant isolation in PostgreSQL

- **Status:** Accepted. Driver confirmed by the queue benchmark (ADR 0005 addendum): pg8000.
- **Date:** 2026-11-24
- **Deciders:** human (Phase 1 plan approval, §5.1); agent
- **Related:** BUILD_PLAN §2.2, §4.2 item 6, §5.2, §6.2; Phase 1 plan §5.1 and §7; ADRs 0002, 0005,
  0006, 0009, 0012, 0019; threat model T22, T28, T33, T60

## Context

Phase 1 adds the first database. Every later table depends on the conventions set here:
- how modules own tables;
- how migrations are written and checked (CLAUDE.md: versioned and reversible);
- how tenant isolation is enforced (T22).

BUILD_PLAN fixes PostgreSQL. ADR 0012 made storage and queue contracts synchronous; the database layer
follows.

## Options

**Access layer**

| Option | Notes |
|---|---|
| **SQLAlchemy 2.1 Core** (MIT) | Explicit SQL built in Python; typed; no hidden loading across module boundaries; per-row control needed for field-value encryption (Phase 1 plan §5.3) |
| SQLAlchemy ORM | Convenient, but lazy loading and identity maps make it easy to cross module boundaries and to load encrypted columns by accident |
| Raw SQL through the driver | Most control, but no schema metadata for migration drift checks |

**Driver** (licenses checked 2026-11-24)

| Option | License | Notes |
|---|---|---|
| **pg8000** 1.31.6 | BSD-3-Clause | Pure Python. Its SCRAM dependency **scramp is MIT-0**, which is not on the allowlist (see below) |
| psycopg 3.3.9 | **LGPL-3.0-only** | The standard driver: C speedups, pipeline mode. Shipping it needs approval (not requested yet, Phase 1 plan §2) |
| asyncpg 0.32 | Apache-2.0 | Async only; our storage, queue and workers are synchronous (ADR 0012) |

**Tenant isolation**

| Option | Notes |
|---|---|
| **`tenant_id` filters in code plus PostgreSQL row-level security** | A missing filter in one query no longer leaks another tenant's rows |
| Filters in code only | One forgotten `WHERE` is a cross-tenant leak (T22) |
| Schema or database per tenant | Strong separation, but migrations and pooling multiply per tenant; banks are single-tenant installs in the MVP, so this buys little now |

## Evidence

Tested on PostgreSQL 18.7 locally; CI runs 18 and 19.0 in service containers.

- **RLS works as intended:**
  - in a `tenant_transaction()`, reads see only the scoped tenant;
  - an insert for another tenant fails the policy's `WITH CHECK`;
  - without the setting, a tenant table looks empty;
  - a pooled connection reused after the transaction carries no tenant (the setting is
    transaction-local).
- **Errors and PII:**
  - SQLAlchemy puts bound parameters into exception messages unless `hide_parameters=True`; with it,
    a canary value never appears.
  - **PostgreSQL's own error text can still quote values**, e.g. `invalid input syntax for type
    integer: "<value>"`, and unique-violation details. So hiding parameters is not enough. Exception
    messages must never be logged or returned to API clients. The safe logger already drops them
    (ADR 0012), and a test now checks this with a real database error.
- **Naming convention trap:** with a naming convention on the metadata, Alembic also applies it to
  constraint names written in migrations, which produced `ck_core_tenants_ck_core_tenants_status`.
  Autogenerate's drift check does not compare check constraints, so it missed this. Migrations now
  wrap explicit names in `op.f()`. A new test creates the table definitions in a scratch schema and
  compares every constraint name and definition with the migrated schema. It fails on the bug and
  passes on the fix.
- **pg8000 settings:** pg8000 passes `statement_timeout` in the startup packet; the test reads back
  `30s`. TLS uses an `ssl.SSLContext` built from the bank's CA file only, with host name verification.
- **pg8000 TLS default trap:** pg8000 treats `ssl_context=None` as "try TLS **without verifying the
  certificate**, and fall back to plaintext". So `tls=disable` passes `False` explicitly, and a test
  checks the session is really plaintext. `tls=require` passes the verified context, and a test checks
  `CERT_REQUIRED`, host name checking and TLS ≥ 1.2.
- **Encoding:** a cluster created with the C locale defaults to `SQL_ASCII`, which stores bytes
  unchecked. psycopg then returns bytes and SQLAlchemy fails. `check_database_encoding()` refuses any
  database that isn't UTF-8 (BUILD_PLAN §4.3), and is called at startup with `check_app_role()`.
- **Driver speed (queue spike, ADR 0005 addendum):** pg8000 is about 30% slower per call than psycopg,
  and still 5× above the provisional throughput target.

## Decision

1. **SQLAlchemy Core and Alembic** (MIT). One `MetaData` (`ocricr.core.db.metadata`) with a naming
   convention. Each module defines its tables in its own `tables` module with a module prefix
   (`core_tenants`, later `review_tasks`). Other modules never read them except through the owning
   module's `api`.
2. **Migrations** live in `backend/migrations/` (Alembic, one linear history, files `vNNNN_*.py`):
   - each migration spells out its DDL (no imports of table definitions) and names constraints with
     `op.f()`;
   - each has a real downgrade.

   CI runs upgrade → downgrade to base → upgrade, autogenerate drift against the metadata, and the
   constraint comparison above. `make migration-sql` prints the full SQL, so a bank DBA can review it
   or run it themselves.
3. **Roles:**
   - privileges are granted to the group role `ocricr_app` (created by the first migration if the DBA
     has not created it);
   - the application logs in as a member of it: no superuser, no `BYPASSRLS`, owns nothing. The api
     and worker call `check_app_role()` and `check_database_encoding()` at startup and refuse to run
     otherwise;
   - migrations run as a separate owner role.

   Passwords come only from mounted secret files (`password_file`, ADR 0009).
4. **Tenant isolation:**
   - every tenant-scoped table has `tenant_id` and a forced RLS policy on the transaction-local
     setting `app.tenant_id` (`tenant_isolation_sql`); `FORCE` makes it apply to the owner too;
   - code reaches tenant tables only through `tenant_transaction()` inside `tenant_scope()`;
   - a test fails if any table with a `tenant_id` column lacks a forced policy;
   - registries that are not tenant-scoped (e.g. `core_tenants`) are read through
     `system_transaction()`, and the application role may only read them.
5. **TLS is required in production** and verified against the bank's CA (`ca_file`); `tls=disable` is
   refused when `environment=prod`.
6. **Typed IDs in columns:** `TypedId(TenantId)` stores the UUID and returns the typed ID; binding the
   wrong ID type fails.
7. **Driver: pg8000**, confirmed by the queue benchmark (ADR 0005 addendum). psycopg is faster but
   would need approval to ship (LGPL-3.0); revisit only if a budget on reference hardware is missed.
8. **PostgreSQL 18** is the target; CI also tests 19. Service images are referenced by tag for now and
   pinned by digest with the container image policy (Phase 1 step 18).

**Resolved 2026-11-25 (ADR 0019 addendum: MIT-0 approved).** `scramp` (pg8000's SCRAM-SHA-256
implementation) is licensed **MIT-0**,
the MIT license without the attribution clause, which makes it more permissive than MIT. It is not on
the allowlist, so it is marked `pending` in `licenses/policy.toml`. The gate reports it, but it does not
fail. If MIT-0 is not approved, the alternatives are psycopg (LGPL, needs approval) or asyncpg (would
make the data layer async).

## Consequences

- A forgotten tenant filter returns nothing instead of another tenant's data. A forgotten
  `tenant_transaction()` shows up as empty results in tests, not as a leak.
- Each new tenant-scoped table needs `tenant_isolation_sql` in its migration and the right grants. The
  RLS guard test and the constraint comparison fail otherwise.
- The audit table (step 11) will grant only `SELECT, INSERT` to `ocricr_app`, which gives T33's
  "no update or delete" at the database level.
- Database tests need a PostgreSQL server (`OCRICR_TEST_PG`). They are skipped locally without it, but
  never in CI (`OCRICR_TEST_PG_REQUIRED=1`).
