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

## Addendum: webhooks (step 17b, 2026-11-29)

### Context

Plan §5.15 asks for HTTPS only, allowlisted hosts, no redirects, optional mutual TLS, an
HMAC-SHA256 signature over the timestamp and body, an idempotency key equal to the delivery ID,
and retries with backoff through the queue (T40, T41). Three things needed deciding:

- who controls the allowlist;
- whether to sign with a shared secret or a key pair;
- how the receiver gets the secret.

### Options

1. **Allowlist:**
   - (a) per destination, in the change request;
   - (b) in the installation's settings.

   With (a), two config admins together could send data to any host. **(b)**:
   `export.webhook_allowed_hosts` is set by whoever installs and operates the platform, outside
   the API. It is checked when a destination is proposed and again at every delivery, so
   removing a host stops deliveries at once. Entries are `host` (any port) or `host:port`.
2. **Signature:**
   - (a) HMAC-SHA256 with a per-destination secret;
   - (b) an asymmetric signature (Ed25519) with the installation's key.

   (b) spares the receiver a secret, but needs our key's distribution and rotation, and gives
   no extra protection while TLS already authenticates us to the receiver (and mutual TLS, both
   ways). **(a)** is what receivers commonly support. Each destination has its own secret, so one
   leaked secret affects one receiver.
3. **Secret handover:**
   - (a) the config admin types a secret into the proposal;
   - (b) we generate it on approval, sealed, and the maker picks it up once.

   (a) puts the secret in the change request's payload and in the checker's view. **(b)** works
   like API client tokens (ADR 0038): the secret is generated on approval, sealed with
   `ValueCipher` (kept, because every signature needs it), and shown once, within 24 hours, to
   the maker of the approving request, after a recent sign-in.

### Decision

- **Destination settings:**
  - `kind: webhook`, with an `https` URL (no credentials, no fragment, no spaces; a valid port);
  - `mutual_tls` (default false);
  - no folder.
  - The kind cannot change after creation.
  - Change type `destination_rotate_secret` issues a new secret; the old one stops at once.
- **Pickup:** `POST /api/v1/export-destinations/{id}/secret` (`config.propose`) returns the
  secret once, with `Cache-Control: no-store`, and appends `admin.webhook_secret_picked_up`.
  - Anyone but the maker gets 403;
  - a second pickup gets 410 `secret_already_picked_up`;
  - a pickup after 24 hours gets 410 `secret_pickup_expired`;
  - a sign-in older than 5 minutes gets 401 `reauthentication_required`.
- **Installation settings:**
  - `export.webhook_allowed_hosts`;
  - `export.webhook_ca_file`: the bank's CA bundle, else the system store; never a bundled
    list;
  - `export.webhook_client_cert_file` and `webhook_client_key_file` for mutual TLS (both or
    neither);
  - `export.webhook_timeout_seconds` (default 10).
- **The request:** `POST` of the payload (JSON or CSV) over TLS 1.2 or later, with no proxy and
  no redirects followed.
  - **Headers:**
    - `Content-Type`;
    - `Idempotency-Key` and `X-Ocricr-Delivery`: the delivery ID, the same on every repeat;
    - `X-Ocricr-Document`;
    - `X-Ocricr-Content-Sha256`;
    - `X-Ocricr-Signature: t=<unix seconds>,v1=<hex>`.
  - **Signature:** `v1` is the HMAC-SHA256, keyed with the secret's UTF-8 bytes, over
    `"<t>.<delivery id>." + body`.
  - **What the receiver does:**
    - recompute `v1` and compare in constant time;
    - refuse a `t` far from its clock (we suggest 5 minutes);
    - treat a repeated `Idempotency-Key` as the same delivery.
- **Outcomes:**
  - 2xx: delivered;
  - 408, 429, 5xx, timeouts, refused connections and TLS failures: retried;
  - 3xx (`webhook_redirect_refused`) and other 4xx (`webhook_rejected`): refused for good;
  - a URL whose host is no longer allowlisted: `webhook_host_not_allowed`, refused for good;
  - `mutual_tls` without the client certificate configured: `client_certificate_unset`,
    refused for good.
- **What we keep:** the receiver's status is stored in the receipt, also for failures. At most
  64 KiB of its response is read and discarded; nothing it says is stored or logged.
- **The receipt's target** is the URL without its query.

### Evidence

- **`backend/tests/export/test_webhook.py`**, against a local HTTPS receiver with throwaway
  certificates:
  - the exporter contract (repeat harmless by idempotency key);
  - the signature verified the way a receiver does;
  - every header;
  - a 307 not followed (one request);
  - seven statuses classified;
  - a certificate from another authority refused before any request;
  - mutual TLS: refused without the client certificate, delivered with it, and
    `client_certificate_unset`;
  - the allowlist at delivery (empty, other host, other port, exact `host:port`);
  - a timeout;
  - a closed port;
  - a stored `http` URL never called;
  - seven bad URLs refused.
- **`backend/tests/db/test_webhooks.py`**, on PostgreSQL:
  - the secret goes once to the maker:
    - the checker gets 403;
    - a stale sign-in gets 401;
    - a second pickup gets 410;
    - the pickup is audited;
  - expiry after 24 hours;
  - a verified document posted, its signature verified with the picked-up secret, the receipt
    with status 200 and the body's SHA-256, then `exported`;
  - a 503 kept in the receipt and retried with the same idempotency key and body;
  - rotation: the new secret signs and the old one no longer does;
  - settings checked: `http` URL, host not allowlisted, folder on a webhook, missing URL,
    mutual TLS on a file drop, rotation of a file drop, kind change;
  - another tenant gets 404 on the pickup and the three decision routes.
- **The migration** (0023) downgrades by removing webhook destinations (receipts stay).

### Consequences

- **Installation:** the bank's network team allowlists each receiver host in the settings, and
  the firewall should allow only those hosts from the worker (defence in depth). The
  installation guide (step 18) documents the receiver's checks, with a code sample.
- **Rotation has no overlap:** the receiver must switch to the new secret when the maker hands
  it over, and deliveries in between are refused and retried. If banks need an overlap, a
  second, temporary signature header can be added later.

## Addendum: bulk export and the supervisor screens (step 17c, 2026-11-29)

### Context

Plan §5.15 and T42 ask for bulk exports of past documents through maker-checker, audited. Two
cases need one:

- **First deliveries:** documents verified while no required destination existed stay
  `verified` (nothing leaves by default), and need a first delivery.
- **Re-sends:** a receiver lost its copy, or a new destination needs the backlog.

Bulk export is the obvious exfiltration path (T42): one approved request sends many documents.
The plan's roles table gives "request bulk exports" to supervisors (`export.request`).

### Options

1. **Who approves:**
   - (a) a config admin;
   - (b) another supervisor.

   (a) mixes duties: config admins hold no content permission, and a bulk export moves content.
   **(b)** keeps it with the role that answers for the documents, with four eyes and a recent
   sign-in, like every approval (ADR 0029).
2. **Scope:**
   - (a) a list of document IDs;
   - (b) a destination and a verification window.

   **(b)**: supervisors think in days, and the approver sees a count, not thousands of IDs. The
   set is fixed by the window and fingerprinted, so it cannot grow between proposal and
   approval.

### Decision

- **Change type `bulk_export`:** proposed and approved with `export.request` (supervisors),
  never by the maker, and approved only after a recent sign-in.
- **Payload:**
  - an active destination;
  - `verified_after` and `verified_before`: timezone-aware instants, at most 366 days apart.
    The screen sends local midnights, so a range of days means the bank's days;
  - `include_exported` (default false: only documents still `verified`).
- **Limits:**
  - documents of the destination's form only, if it has one;
  - at most 10,000 documents per request (`bulk_export_too_large`); a larger backlog is several
    requests, each seen by two people;
  - an empty window is refused (`nothing_to_export`).
- **The diff** shows the destination's name, the document count, the window and whether
  exported documents are re-sent.
- **Stale requests:** the fingerprint covers the destination's settings and the exact document
  IDs. A request whose documents or destination changed before approval goes stale.
- **On approval,** in the same transaction:
  - one delivery per document, generation `bulk:<change id>`, `required` as the destination
    says;
  - one `export.deliver` job per document, payload `{document_id, bulk}`.
- **Delivery** works as for a document's first wave: receipts, audit events and retries.
  - A document becomes `exported` once every required destination has a delivery from any
    wave.
  - When a bulk job runs out of retries, its deliveries stay `failed` in the receipts. The
    document is left as it was: a re-send must not fail an exported document.
- **Routes:**
  - `POST /api/v1/change-requests/bulk-export` and its decision routes;
  - `GET /api/v1/bulk-exports` (requests, newest first);
  - `GET /api/v1/bulk-exports/destinations` (names and kinds only: supervisors don't see
    configuration);
  - all with `export.request`.
- **Screens (ADR 0031):**
  - **Exports** (nav, `export.request`): request a bulk export (destination, local date range,
    re-send, reason). The list shows each request's destination, count, reason and status.
    Another supervisor gets Approve and Reject (with a note), and the maker only Withdraw. A
    stale sign-in offers "Sign in again" (`/auth/login?reauth=true`).
  - **Document mode** (`exception.handle`): a **Deliveries** panel lists each receipt: the
    destination, the status with its reason translated, the receiver's HTTP status, attempts,
    target, the first 12 characters of the SHA-256 (the whole value on hover), and the time.
    This is metadata, not a content view.

### Evidence

- **`backend/tests/db/test_bulk_export.py`:**
  - a document verified with no destination goes out after a request and an approval:
    - self-approval gets 403;
    - a stale sign-in gets 401;
    - the delivery's generation and job key are checked;
    - the document ends `exported`;
    - the request is listed;
  - exported documents are re-sent only when asked: a second file, still `exported`;
  - a new document in the window makes the request stale;
  - backwards, too long and timezone-less windows, more than the maximum, and a disabled
    destination are refused;
  - only supervisors may request or list, and the destination list holds no configuration;
  - a dead bulk job leaves an exported document exported;
  - another tenant sees nothing and gets 404 on the three decision routes.
- **`frontend/src/exports/Exports.test.tsx`:**
  - the request body, with local-day instants;
  - approve with reauthentication offered;
  - the maker sees only Withdraw;
  - the nav item needs `export.request`;
  - the receipts panel: reason, status, attempts and digest.

### Consequences

- **Volume alerts** (T42, phases 1–3): every bulk delivery is counted in
  `ocricr_export_deliveries_total` and audited. An alert rule on that rate belongs with the
  monitoring setup (step 18 runbook). Nothing alerts yet.
- **Speed:** the pilot's backlog after go-live fits in a handful of requests; each document is a
  job, so a request drains at the workers' pace.

## Addendum: the pull API (step 17e, 2026-11-29; option 2 approved by the human)

### Context

Plan §5.15 lists a **pull API** (`GET /api/v1/documents/{id}/result`, and a cursor feed of
newly verified documents) for banks whose systems fetch rather than receive. The callers are
machines, which authenticate as API clients (ADR 0038). Until now API clients could only upload.

### Options

1. **A pull scope on every API client:** any client created by two system admins could read
   every verified result of its tenant. That is too broad: a scanner gateway's token would
   also read content.
2. **A `pull` destination naming one API client (chosen).** Two config admins approve it like
   any destination. The client then gains `export.pull`, checked at each authentication and
   gone the moment the destination is disabled. It sees only deliveries planned for its own
   destinations, of that destination's form.

### Decision

- **Permission:** `export.pull` is in `MACHINE_PERMISSIONS`: no role holds it (a test checks
  this), and it counts as a content permission. People see documents in document mode, never
  through the pull API.
- **Destinations:** a `kind: pull` destination with `api_client_id` (an active client), its
  format (JSON or CSV), an optional form and `required`; no folder or URL. Migration 0024
  removes pull destinations on downgrade; their receipts stay.
- **Delivery:** the export job plans a pending delivery for each pull destination and pushes
  nothing.
- **`GET /api/v1/exports/feed`** lists the client's pending deliveries, oldest first, with
  keyset pagination. Each item has the delivery and document IDs, form, version, format and
  when it was queued.
- **`GET /api/v1/documents/{id}/result`** returns the document in the destination's format,
  with `X-Ocricr-Delivery` and `X-Ocricr-Content-Sha256` headers and `Cache-Control:
  no-store`. In one transaction it also:
  - stores the receipt: SHA-256, size, target `api_client:<id>`, status 200, time;
  - appends `export.delivered` with the client as actor;
  - moves the document to `exported` if every required destination now has it.
- **Repeats:** a repeated fetch (a lost response) is served and recorded again (attempts + 1).
- **Refusals:**
  - a document the client has no delivery for answers 404, whether it doesn't exist or
    belongs to another client or tenant;
  - a document no longer `verified` or `exported` answers 409 `document_not_ready`;
  - people answer 403 on both routes (the routes refuse any subject that is not an API
    client).

### Evidence

`backend/tests/db/test_pull.py` with real API client tokens:

- without a pull destination a client gets 403 on both routes;
- the feed, then the fetch:
  - JSON with the delivery and digest headers and `no-store`;
  - the receipt holds the digest, the target and 200;
  - the document is `exported` and leaves the feed;
  - a second fetch counts a second attempt;
  - two `export.delivered` events;
- a CSV pull from an optional destination leaves the document `verified`;
- a second client with its own pull destination sees an empty feed and gets 404 for the
  first client's document; a random ID gets 404;
- every role gets 403, and disabling the destination removes the client's permission;
- invalid pull settings (no client, a folder, a client on a file drop, an unknown client);
- another tenant's client with a pull destination gets 404 and an empty feed.

`backend/tests/core/test_permissions.py` checks that no role holds a machine permission.

## Addendum (2026-12-30): downloads

A supervisor can also download one finished form as a file, recorded like a delivery receipt (ADR 0049). It is not a
delivery and does not make a document `exported`.
