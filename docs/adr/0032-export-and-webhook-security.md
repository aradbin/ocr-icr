# 0032. Export: destinations, formats, receipts and file drop

- **Status:** Accepted (step 17a). Webhooks (17b), the pull API and bulk export (17c) follow as
  addenda.
- **Date:** 2026-11-29
- **Deciders:** human (Phase 1 plan approval, §5.15, §5.12); agent
- **Related:** Phase 1 plan §4.3, §5.15, §7, step 17; BUILD_PLAN §4.2 item 4; threat model T40,
  T42, T43, T60; ADRs 0006, 0020, 0028, 0029, 0030, 0034, 0039, 0040

## Context

Verified documents have to reach the bank's systems. The plan asks for:

- an `Exporter` plugin interface: `deliver(document result, destination) → receipt`;
- JSON (the canonical `DocumentResult`) and CSV (one row per document, configured columns);
- file-drop, webhook and pull destinations, configured per tenant and form through maker-checker;
- a receipt per delivery with the payload's SHA-256;
- `exported` after the first successful delivery to every required destination, and final
  failures in the export exception queue;
- nothing leaving the premises by default (CLAUDE.md rule 2).

This ADR covers the parts every destination shares, and the file drop. These needed deciding:

- where the result comes from, and how a document reaches export;
- how a retried job avoids delivering twice;
- what "every required destination" means when destinations change;
- how a file drop stays inside its tenant, and never shows a partial file;
- how the CSV behaves when people open it in a spreadsheet.

## Options

1. **The result:**
   - (a) store each document's `DocumentResult` as a blob at verification;
   - (b) assemble it from the tables when it is needed.

   (a) duplicates state that keeps changing (history, exports), and stores one more copy of
   every value. **(b)**, as plan §7 says: `pipeline` and `review` each expose a read of what they
   own (`document_record`, `review_record`), and `export` builds the result. Values leave their
   seals only there, in memory.
2. **Jobs:**
   - (a) one job per delivery;
   - (b) one job per document that delivers to every destination.

   (a) multiplies jobs and makes "every required destination is done" a race between jobs.
   **(b)** keeps it in one place. Each delivery's outcome is committed on its own, so a failed
   destination never loses another's receipt, and a retry skips what was delivered. One slow
   destination delays the others of the same document, which is acceptable at Tier S.
3. **Idempotency:**
   - (a) skip by "already delivered" only;
   - (b) also give every delivery a stable ID and make exporters idempotent per ID.

   A crash between a delivery and its receipt repeats it whatever we do. **(b)** makes the
   repeat harmless: a file drop replaces its own file (the name holds the delivery ID), and a
   webhook carries the ID as its idempotency key (17b).
4. **Required destinations:**
   - (a) whatever is required when the job finishes;
   - (b) a snapshot per delivery when it is planned.

   **(b):** each delivery records `required` when it is planned. A destination disabled before
   its delivery was made cancels that delivery (`destination_disabled`). It then no longer holds
   the document back. With no required destination the document stays `verified`.
5. **File-drop folders:**
   - (a) absolute paths;
   - (b) paths below `<drop_root>/<tenant id>/`, like watched folders (ADR 0039).

   **(b)**, for the same reason: no approved destination can reach another tenant's files or
   any directory the worker can write.

## Decision

### Destinations (`admin_export_destinations`, migration 0022)

- **A destination holds:**
  - its name, unique among active ones;
  - its kind: `file_drop` (webhook in 17b), fixed once created;
  - its format: `json` or `csv`;
  - an optional `form_id`: only that form's documents, every form if unset;
  - `required` (default true);
  - for file drops, a folder: 1–4 plain segments. Folders of active destinations may not
    overlap, compared case-insensitively;
  - for CSV: `csv_columns` (field names, every field in form order if empty) and `csv_dialect`
    (`plain` or `excel`).
- **Validation:** CSV settings are refused for JSON. Columns need a `form_id` whose published
  versions have those fields. A `form_id` must be published.
- **Change types** `destination_create`, `destination_update` and `destination_disable` are
  proposed with `config.propose` and approved with `config.approve` by another config admin,
  after a recent sign-in (ADR 0029). Updates list only the changed settings. The fingerprint
  covers every destination of the tenant. The database grant leaves `kind` and `tenant_id`
  unchangeable.
- **Routes:**
  - `GET /api/v1/export-destinations` needs `config.read`;
  - `POST /api/v1/change-requests/destination-create|update|disable`, and the decision routes
    from the factory.
- **Setting:** `export.drop_root` (absolute). While it is unset, file-drop deliveries fail with
  `drop_root_unset`, so they are visible instead of skipped.

### The `export.deliver` job

- **Queued** with the move to `verified`, in its transaction (`ReviewService.verify`, also after
  a supervisor's accept). Up to 10 attempts with the queue's backoff (2 s doubling, at most
  10 min: about 17 minutes).
- **Plan:** one `export_deliveries` row per active destination of the document's form, unique
  per `(document, destination, generation)`. The generation is `verified`; bulk exports get
  their own in 17c.
- **Deliver:** the result is built once, rendered once per format and column set, and passed to
  the destination kind's exporter. Each outcome is written with an audit event in its own
  transaction:
  - delivered: `export.delivered`, and the receipt (format, SHA-256, size, target, response
    status, time);
  - failed: `export.delivery_failed`, with the reason code.
- **Failures:** the job fails with the first reason. It is retried if any failure is retryable,
  and dead-lettered otherwise.
- **Dead letter:** the document moves to `failed` with `export_failed` and appears in the
  supervisors' document exception queue (ADR 0040). Each delivery keeps its own reason, shown by
  `GET /api/v1/supervision/documents/{id}/deliveries` (`exception.handle`; metadata only). The
  supervisor's retry resumes at `verified` with a new export job, and deliveries already made
  are not repeated.
- **Finish:** when every required, non-cancelled delivery is made, the document moves to
  `exported`, with an `export.deliver` stage run.
- **Metric:** `ocricr_export_deliveries_total{kind, outcome}` counts attempts by kind and
  outcome (`delivered`, `retry`, `failed`).
- **Receipts are evidence (T43):** the application role may insert receipts and record attempts,
  but never delete them or change what a delivery was for (column grants).

### The `Exporter` interface (`export.api`)

- **Signature:** `deliver(Delivery, Payload) -> Receipt`.
- **`Delivery`:** the tenant, the delivery ID, the document ID and the destination's settings.
- **`Payload`:** bytes, content type, extension and SHA-256.
- **Rules:**
  - failures are `DeliveryError(SafeStr reason, retryable)`;
  - a repeated delivery ID must be harmless;
  - payloads, names built from them and remote error messages are never logged.
- **Contract tests** in `backend/tests/export/contract.py`; every exporter must pass them.

### Formats

- **JSON:** the canonical `DocumentResult` with values, provenance and review history: UTF-8,
  sorted keys, no whitespace. The same document always gives the same bytes.
- **CSV:** RFC 4180 (UTF-8, CRLF), a header and one row. The fixed columns are `document_id`,
  `form_id`, `form_version` and `verified_at`, then one column per configured field, each with
  its final normalized value. Marked fields are empty, and checkboxes are `true`/`false`.
- **`excel` dialect:** for people opening the file in a spreadsheet: a UTF-8 byte-order mark (so
  Bangla reads correctly), and a leading apostrophe on cells starting with `=`, `+`, `-`, `@`,
  tab or carriage return, unless they are plain numbers (CSV injection). `plain` changes
  nothing, for machines.
- **Additive schema changes** (still the 0.1 line; the 1.0.0 freeze is step 17d):
  - `ReviewAction.action` gains `key` and `adjudicate`;
  - `FinalValue` gains `mark`;
  - `Classification.method` gains `template`;
  - `DocumentResult` gains `warnings` (failed cross-field rules).
- **Codes from older stages** that are not schema slugs (`unexpected:TypeError`) are mapped to
  slugs (`unexpected.typeerror`).

### File drop

- **Name:** `<document id>.<delivery id>.<json|csv>` in `<drop_root>/<tenant id>/<folder>`.
- **Confinement:**
  - the tenant's directory must exist (the installer creates it);
  - missing folders below it are created (mode 750);
  - a symlink, a file in the way, or a path resolving outside the tenant's directory fails with
    `drop_folder_unavailable` (retryable).
- **Atomic:**
  - write a hidden `.tmp-<random>` (`O_EXCL`, `O_NOFOLLOW`, mode 640);
  - `fsync` it, rename it to the final name, then `fsync` the folder;
  - a failed write removes the temporary file (`drop_write_failed`, retryable).

## Evidence

- **`backend/tests/export/`:**
  - JSON round trip and determinism;
  - CSV columns, order, marks and booleans, unknown columns refused;
  - the `excel` dialect: BOM, formulas neutralized, negative numbers kept;
  - code-to-slug mapping;
  - the file drop passes the exporter contract: exact bytes, repeat harmless, modes 640 and 750,
    no temporary files left;
  - no root, a relative root, a missing tenant directory (not created), a symlink to another
    directory, a file in the way, a failed write, and a destination without a folder.
- **`backend/tests/db/test_export.py`, on PostgreSQL:**
  - verification queues the job with 10 attempts;
  - with no destination nothing leaves and the document stays `verified`;
  - the JSON file is the canonical result:
    - every field's final normalized value matches the review;
    - double-keyed values are produced by the `agreement` rule;
    - each key is in the review history;
    - the receipt's SHA-256 matches the file;
    - the document is `exported` with a stage run and one `export.delivered` event;
    - a repeated job changes nothing;
  - CSV with configured columns in the `excel` dialect, and a destination of another form not
    used;
  - only optional destinations: delivered, still `verified`;
  - one destination failing:
    - retried, with the other's receipt kept and audited;
    - dead-lettered to `failed`/`export_failed`;
    - the supervisor's retry queues a new job and delivers only the missing one;
  - a destination disabled meanwhile is cancelled, and the document is exported;
  - the application role cannot delete receipts;
  - receipts through the API for supervisors only, and 404 for another tenant;
  - destinations: four eyes, self-approval refused, the update diff, `nothing_to_change`,
    reuse after disabling;
  - refused proposals: a taken name, overlapping folders (also by case), an unknown form,
    a missing folder, CSV settings on JSON, columns without a form, webhook (not yet), unknown
    columns of a published form;
  - eight bad folder strings;
  - only config admins may propose; operators can't list;
  - another tenant sees nothing and gets 404 on all ten routes with IDs (in
    `CROSS_TENANT_CASES`).

## Consequences

- **Nothing is exported by default.** An installation exports only after two config admins
  approve a destination. File drops also need `export.drop_root` and the tenant's directory,
  created by the installer with the bank's share permissions (runbook, step 18).
- **Retention:** exported files stay in the drop folder until the bank's system collects them.
  The installation guide (step 18) will tell banks to move or delete them on pickup, as for
  watched folders.
- **Bulk exports:** documents verified while no required destination existed stay `verified`.
  A bulk export (17c, maker-checker, T42) delivers them later.
- **Volume:** each document's result is built once per job and rendered once per format. At
  pilot volumes that is cheap next to keying.
