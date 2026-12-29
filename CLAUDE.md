# CLAUDE.md

On-premise OCR (printed) + ICR (handwritten) data-capture platform for Bangladeshi banks, later government
agencies. Scanned paper forms → validated structured data, with human verification.

- **Strategic plan (source of truth):** `docs/BUILD_PLAN.md`. Section 2 lists fixed decisions: do not reopen
  them without human approval.
- **Current work:** the **demo release** (`docs/plans/demo.md`, ADR 0043, 2026-12-29): automatic reading with
  ready-made models, a person confirming every value, and a demo kit. Collection waves 0 and 1
  (`docs/data/handwriting-collection.md`, phase-0 step 14 onwards) run alongside. Phases 0a and 1a are complete.
  The consent form still needs legal review and a Bangla translation before any session. Collected data
  is handled like real data and never enters cloud sessions. There is no pilot bank before an RFP (ADR 0042).
- **Postponed work and its triggers:** ADR 0043. Before any bank uses the product for real work: accuracy
  targets met, penetration test findings fixed, backups, recovery and failover tested.
- Do not write product code for a phase before its one-page plan is approved. Update these lines when the
  phase or plan status changes.

## Hard rules (never break these)

1. **No real customer data in this repository or in cloud sessions**: not in fixtures, screenshots, logs,
   test output or commit messages. Synthetic data only. Real forms are handled only inside the controlled
   environment (bank or secured lab).
2. **Nothing leaves the premises at runtime:** no calls to external AI/OCR APIs, telemetry or model hubs.
   Models ship with the release.
3. **Check the license before adding any dependency, model, dataset, font or tool**, and record it in
   `docs/licenses.md`. Allowed by default: Apache-2.0, MIT, BSD, PostgreSQL, OFL, PSF-2.0. MPL/LGPL/EPL
   only for development tools that are never shipped or modified (ADR 0013). Anything else (GPL,
   AGPL, SSPL, BSL, source-available, research-only, or weak copyleft in shipped code) → stop and ask.
   Known exclusions: MinIO, Redis ≥ 7.4, HashiCorp Vault (BSL), PyMuPDF and Ghostscript (AGPL).
4. **Models load only from signed, hash-verified ONNX or safetensors artifacts.** Never pickle.
5. **PII never appears in logs, traces, metric labels, error messages or crash dumps.**
6. **Never hard-code a form, model or language.** Use Form Definitions and the plugin interfaces
   (BUILD_PLAN §4.2).
7. Do not change the fixed decisions in BUILD_PLAN §2 without approval.

## Workflow

- Work on a branch; small focused PRs with tests. Never commit directly to `master`.
- Merge routine PRs yourself once every CI check passes (ADR 0043). Leave to the human any PR that touches the
  "Stop and ask" list below, spending, BUILD_PLAN or this file.
- Research before designing; benchmark at least two candidates on our data before choosing a model or
  significant library.
- Write an ADR (`docs/adr/NNNN-title.md`: context, options, evidence, decision, consequences) only for
  decisions that are hard to undo or rest on a benchmark or licence choice, in the same PR as the change.
- New modules start from their interface and tests. Respect module boundaries (BUILD_PLAN §2.1).
- Database changes only through versioned, reversible migrations.
- Report metrics per field type and per critical field, never only averages (BUILD_PLAN §8).
- Every page leaves the pipeline as a result or as a routed exception with a reason. No silent failures.

## Stop and ask the human

Phase plans; copyleft or source-available dependencies, research-only datasets or models; changes to
BUILD_PLAN §2; accuracy targets and claims, critical-field lists and business rules; anything touching real customer
data, security controls or the threat model; model promotion and threshold changes.

## Environment notes

- Cloud sessions are ephemeral: commit and push work before stopping.
- Cloud sessions have no GPU. Model training runs elsewhere (BUILD_PLAN open question 8).
- Performance numbers measured in cloud sessions or shared CI runners are indicative only. Budgets are
  measured on the agreed reference hardware.

## Repository layout and commands

Layout and module rules: ADR 0002 (`docs/adr/0002-monorepo-and-module-boundaries.md`). Python 3.13 and
toolchain: ADR 0003. Dependencies are managed with `uv`; never `pip install` into the environment.

```bash
make sync      # uv sync --locked --all-groups
make check     # format check, lint, mypy --strict, import contracts, tests, license and media gates
make scan      # gitleaks (full history) and OSV-Scanner; downloads pinned binaries to .tools/
uv run perfbench run --out perf.json   # benchmarks; CI compares base vs change (ADR 0017)
make fmt       # auto-format and auto-fix lint
uv run synthgen generate --form forms/demo-aof --count 20 --seed 1 --out out/synth  # synthetic data
uv run synthgen sheets|specimens|simulate ...   # handwriting collection: sheets, props, rehearsal scans (ADR 0044)
uv run anonymize pair ...                       # pair collected scans with their sheets (tools/synthgen/README.md)
uv run evalharness run --dataset out/synth/manifest.json --predictions <dir> --forms forms --out out/report
uv run modelkit fetch|keygen|sign|verify ...   # package and sign a reading model (ADR 0045, tools/modelkit/README.md)
uv run labeling export|serve|agreement|build ...   # golden-set labeling (ADR 0007, docs/data/labeling-guide.md)
make migrate   # Alembic upgrade as the migration role (OCRICR_DATABASE__* settings)
uv run python -m ocricr.worker   # worker loop; Prometheus metrics on 127.0.0.1:9464 (ADR 0034)
uv run python -m ocricr.api      # HTTP API on 127.0.0.1:8000, metrics on :9465 (ADR 0037)
make openapi                     # refresh docs/api/openapi.v1.json after changing routes (CI checks it)
make api-types                   # then refresh frontend/src/api/schema.ts from it (CI checks it)
make frontend                    # pinned Node + pnpm, Biome, tsc, Vitest, build + CSP check, npm licence gate
uv run ocricr-admin tenants create --code demo-bank --name "Demo Bank"   # prints ten_...
uv run ocricr-admin roles bootstrap --tenant ten_... --map GROUP=ROLE   # first role mappings (ADR 0027)
uv run ocricr-admin audit verify --tenant ten_... [--anchors log.jsonl]  # recompute an audit chain
uv run ocricr-admin partitions --months 12   # create coming monthly partitions (migration role)
uv run ocricr-admin formdef validate forms/demo-aof   # check a form; `formdef bundle DIR --out F` to upload
uv run ocricr-admin formdef preview forms/demo-aof --out p.html [--scan 1=scan.png]   # draw the layout
make migration-sql             # full migration SQL for a DBA to review, no connection needed
make images images-smoke       # build the app and decoder images and smoke-test them (ADR 0033)
make images-sign-test          # sign with a throwaway key and verify offline (ADR 0010)
deploy/compose/stack.sh up     # Tier S stack, TLS on every hop; then `stack.sh tenant CODE NAME`
deploy/compose/stack-test.sh   # start, check and remove the stack (images tagged :dev)
make dev-up                    # dev stack: Keycloak (synthetic users), seeded via the API; OCRICR_DEV_S3=1 for SeaweedFS
deploy/compose/e2e-test.sh     # Playwright end to end on the dev stack (OCRICR_E2E_CHROMIUM=<binary> if preinstalled)
make demo-bundle               # offline demo kit for one server (deploy/demo/README.md)
deploy/demo/test.sh out/demo/ocricr-demo-*.tar [--browser]   # test it on a clean machine, no network
OCRICR_TEST_PG=postgresql+pg8000://<superuser>@localhost/postgres uv run pytest backend/tests/db
eval "$(scripts/start-test-s3.sh)"   # local SeaweedFS for the S3 storage tests (ADR 0004)
scripts/fuzz-decoder.sh [sessions] [runs]   # atheris fuzzing of the intake decoder (ADR 0022)
uv add --package ocricr <pkg>   # runtime dependency: record it in docs/licenses.md first
uv add --dev <pkg>              # development tool: same rule
cd frontend && pnpm add [-D] <pkg>   # npm package (PATH=.tools/node/bin): row in docs/licenses.md first
```

Adding a dependency: add a row to `docs/licenses.md` (CI fails otherwise) and, if its metadata is
ambiguous or its license is not allowlisted, an entry in `licenses/policy.toml`. Any image or PDF
committed must be synthetic and listed in a `PROVENANCE.toml` (ADR 0011).

Frontend (ADR 0031): `frontend/`, React + TypeScript 7, react-intl, TanStack Query, React Router,
openapi-fetch. Every UI string is a typed message ID in `src/i18n/en.json` (ICU MessageFormat); no
literal strings, no inline styles or scripts (strict CSP), no third-party assets. API types are
generated, never hand-edited. pnpm resolves only versions at least 14 days old and runs no install
scripts; new npm packages need the same licence check and register row as Python ones.

Feature modules import each other only via `ocricr.<module>.api`; `ocricr.core` imports nothing else
from `ocricr`.

Kernel conventions (ADR 0012):
- Log with `ocricr.core.log.get_logger(__name__).info("dotted.event", key=value)`. Field values must
  be safe values (`ocricr.core.safe`): IDs, enums, small numbers, `SafeStr`. Never plain `str`, never
  exception messages. No `print()`.
- Use the typed IDs in `ocricr.core.ids`, never raw UUIDs or strings.
- Tenant-scoped code runs inside `tenant_scope()`; storage and queue calls take a `TenantId`.
- Job payloads carry references (IDs), never document content.
- Job handlers (`ocricr.core.jobs`) are idempotent and signal failure with `PermanentJobError` /
  `RetryableJobError(SafeStr reason)`. Document state changes go through
  `pipeline.api.DocumentLifecycle`, with next jobs enqueued in the same transaction (ADR 0034).
- New storage or queue backends must pass the contract tests in `backend/tests/core/`.
- Untrusted file bytes are parsed only in the sandboxed decoder (`ingestion.api.SocketDecoder` /
  `SandboxDecoder`, ADR 0022), never in the API or worker process.
- Personal data at rest goes through `EncryptedObjectStore` (objects) or `ValueCipher` (database
  values), ADR 0021. Secrets are read from files (`ocricr.core.secrets`), never env variables.
- Configuration that needs four eyes (role mappings, Form Definitions, sources, destinations, API
  clients, review policy, thresholds) changes only through a `ChangeKind` in maker-checker
  (`admin.ChangeRequests`, ADR 0029), never by direct writes.
- Security-relevant actions (views of content, changes, decisions, sign-ins) append a
  `core.audit.AuditEvent` in the same transaction as the action (ADR 0028). No field values in
  events: typed IDs, constant reason codes and outcomes only.
- API routes (ADR 0037) declare exactly one `requires(Permission.X)`, `authenticated()` (own
  session only) or `public()` (the app refuses to start otherwise). They fail with
  `ApiError(status, "constant_code")`, never echo input, and query through
  `ocricr.api.db.transaction` (tenant-scoped, short statement timeout). Sensitive actions also call
  `api.auth.require_recent_auth` (ADR 0026). Lists use `page_params` cursor pagination. New
  recognizers pass `backend/tests/recognition/` (ADR 0036). Models are opened only with
  `ml.api.load_model`; keep onnxruntime below 1.29 (telemetry, ADR 0045).
- Machine clients authenticate with API client bearer tokens (ADR 0038). They upload, and pull
  results (`export.pull`) only while a pull destination approved through maker-checker names them
  (ADR 0032); no role ever holds `export.pull`. Upload
  file names travel in the `X-File-Name` header, never the URL, and are stored only sealed.
- Watched-folder sources (ADR 0039) name folders relative to `<ingestion.watch_root>/<tenant id>/`,
  never absolute paths; only the worker holding `WatchLeader` touches the folders.
- Exports (ADR 0032) go only to destinations approved through maker-checker; file drops name
  folders relative to `<export.drop_root>/<tenant id>/`. Exporters implement `export.api.Exporter`,
  pass `backend/tests/export/contract.py`, and are idempotent per delivery ID. Webhooks reach only
  `export.webhook_allowed_hosts` (installation settings, never the API).

Database (ADR 0020): SQLAlchemy Core, no ORM. Each module defines its tables in its own `tables`
module, prefixed with the module name. Migrations in `backend/migrations/` spell out their DDL, name
constraints with `op.f()` and always have a downgrade. Tenant-scoped tables get `tenant_id` plus
`tenant_isolation_sql` (forced RLS) and are used only via `tenant_transaction()` inside `tenant_scope()`.
Never log or return database exception messages: PostgreSQL quotes values in them.

Schemas (ADR 0006): Form Definition, document result and dataset manifest live in
`ocricr.core.schemas`. After changing one, run `make schemas` to refresh `docs/schemas/` (CI checks
it). Never edit the compatibility fixtures in `backend/tests/fixtures/schemas/` to make a change pass.
Coordinates in Form Definitions are millimetres from the template page's top-left corner, y down.
