# 0038. Batch upload API and API clients

- **Status:** Accepted
- **Date:** 2026-11-27
- **Deciders:** human (Phase 1 plan approval, §5.4, §5.9, §5.10); agent
- **Related:** Phase 1 plan §5.4, §5.9, §5.10, §5.12, step 13; threat model T01, T06, T22, T29;
  ADRs 0012, 0022, 0026, 0027, 0028, 0029, 0037

## Context

Step 13 opens the ways documents enter the system after the internal `Intake` service of step 5:

- the upload screen (step 14) and bank systems, through the REST API;
- the watched folder (step 13b).

The plan sets the API's shape: create a batch, send its files, submit it. It sets the rules for
machine clients: OAuth client credentials from the bank's IdP where supported, otherwise in-app API
clients that:

- use high-entropy tokens stored only as SHA-256 hashes;
- are scoped to ingestion for one tenant;
- are created and rotated through maker-checker.

It also requires quotas: rate limits per user and per API client, and pending pages per tenant (T29).

## Options

1. **Machine credentials:**
   - (a) OAuth client credentials from the bank's IdP;
   - (b) in-app API clients;
   - (c) mutual TLS client certificates.

   (a) depends on an IdP we don't have yet, and each bank's IdP differs. (c) puts certificate
   management on the bank and needs TLS termination to forward the client identity. **(b) works
   everywhere.** (a) can be added beside it once the pilot bank's IdP is known (open question for
   1b).
2. **File transfer:**
   - (a) `multipart/form-data`;
   - (b) the raw file as the request body.

   (a) needs a multipart parser in front of the size check, and puts the file name in the body
   where frameworks log and echo it. **(b) streams straight into the encrypted store**, with the size
   checked chunk by chunk. The name travels in an `X-File-Name` header (percent-encoded), never in
   the URL, which proxies log.

## Decision

### API clients (`admin.ApiClients`, table `admin_api_clients`, migration 0016)

- **Token:** `ocr1.<tenant>.<client>.<secret>`, with 32 random bytes of secret (`secrets`,
  base64url).
  - Only a SHA-256 of the secret is stored (unique), compared in constant time.
  - The tenant and client parts aren't secret: they let the lookup run under the tenant's
    row-level security, so a token can never resolve in another tenant.
  - Clients authenticate with `Authorization: Bearer <token>`.
- **Lifecycle through maker-checker** (ADR 0029), with three change types: `api_client_create`,
  `api_client_rotate` and `api_client_revoke`.
  - Both proposing and approving need `system.admin`, from two different people. The fingerprint
    covers every client of the tenant.
  - On approval, the new token is sealed with `ValueCipher` and kept for **24 hours**.
  - `POST /api/v1/api-clients/{id}/token` returns it **once**, only to the **maker** of the approving
    request, after a recent sign-in (ADR 0026). The sealed copy is then erased and the pickup is
    audited.
  - The checker never sees the token. A token that is never picked up expires; a rotation issues a
    new one.
  - Rotation replaces the secret, and the old token stops working at once. Revocation is final.
  - `GET /api/v1/api-clients` lists clients: name, status, times, and whether a pickup is pending.
    It never shows a token or a hash.
- **What a client may do:** `batch.upload` only, for its own tenant.
  - A client has no session, so it can never pass re-authentication, and machine principals are
    refused by every change route.
  - `last_used_at` is updated at most once a minute.
- **One credential per request:** a request with an `Authorization` header is an API client and
  nothing else (`CombinedAuthenticator`). A bad bearer token is a 401 even if a session cookie is
  also present. Session requests are resolved as before, with CSRF. Bearer requests need no CSRF
  token, because browsers never attach them on their own.

### Batches (`/api/v1/batches`, `batch.upload`)

- **Flow:**
  - `POST /batches` `{form_hint?}` creates an `open` batch. The channel is `upload` for people and
    `api` for clients.
  - `POST /batches/{id}/files` takes one file as the raw body and returns the upload: ID, status,
    reason code, size, page count.
  - `POST /batches/{id}/submit` closes the batch. Further files or a second submit get 409
    `batch_closed`.
  - `GET /batches/{id}` shows the batch and each upload's status, never file names.
- **Streaming:** the body is read chunk by chunk from a worker thread (an `anyio.from_thread` bridge)
  into `Intake.receive`. That writes to the encrypted store and counts as it goes.
  - A declared `Content-Length` over the limit is refused with 413 before reading.
  - A chunked body that grows past it is recorded as a `rejected` upload with reason
    `file_too_large`, so the sender sees which file failed.
  - Nothing is decoded in the API process (ADR 0022). Type checks and decoding follow in the worker,
    as before.
- **File names** (T06) are percent-decoded, stripped of directories and control characters, and
  capped at 255 characters. They are stored only sealed with the upload: never logged, never
  returned.
- **Audit:** `intake.upload_received` is appended in the transaction that records the upload, and
  `intake.batch_submitted` on submit. Each has the actor (user or API client) and the batch and
  upload IDs.
- **Quotas (T29):**
  - **Uploads per user or client:** `api.uploads_per_minute`, 60 by default with a burst of 10,
    answered with 429 and `Retry-After`.
  - **Pending pages per tenant:** `api.max_pending_pages`, 20,000 by default. Before each file, the
    tenant's decoded pages not yet in a document or a final status, plus its uploads not yet
    decoded, are counted. At or over the limit, the answer is 429 `quota_exceeded` with
    `Retry-After: 300`. A partial index (`ix_pipeline_pages_pending`) keeps the count cheap.
  - The general per-principal API rate limit (ADR 0037) still applies on top.
- **Migration 0016:**
  - `admin_api_clients`, with forced row-level security; the application role may update only the
    lifecycle columns.
  - Batch `status`, `form_hint` and `submitted_at` columns. Existing batches become `submitted`.
  - The partial index on pending pages.
  - A downgrade.

## Evidence

`backend/tests/db/test_ingestion_api.py`, through the API and PostgreSQL:

- **Issuing and pickup:**
  - a client is issued through four eyes;
  - the checker can't pick up the token, and neither can the maker without a recent sign-in;
  - the maker picks it up once, then 410;
  - only the hash remains;
  - the token works, and the pickup is audited;
  - a pickup after 24 hours gets 410.
- **Rotation and revocation:** each ends the old token at once; revoking twice is refused.
- **Clients:**
  - names are unique among active clients;
  - a client gets 403 on every route except uploads, including change proposals;
  - malformed, unknown and forged tokens get 401, even next to a valid session.
- **Batch flow:**
  - create, then stream a file with a Bengali Windows path as its name: the stored name is sealed and
    cleaned, and absent from the response;
  - submit, then 409 for late files and a second submit;
  - batch detail;
  - both audit events.
- **Limits:**
  - 413 on a declared oversize body, a `rejected` upload on a streamed one;
  - the pending-pages quota, per tenant;
  - the upload rate limit, per principal;
  - roles without `batch.upload` refused;
  - unknown and malformed batch IDs get 404.
- **File-name cleaning:** traversal, Windows paths, control characters, invalid UTF-8, length.
- **Tenants:** another tenant gets 404 on every batch, API-client and API-client change route. The
  cross-tenant registry (ADR 0027) lists them, and the generated authorization tests cover the new
  routes for every role.

## Consequences

- Bank systems can upload without an IdP integration. Each installation's system admins issue,
  rotate and revoke clients with four eyes, and a token passes through exactly one person, once.
- A lost token can't be shown again: it is rotated.
- OAuth client credentials from the bank's IdP can be added later as another authenticator, if the
  pilot bank wants them.
- Batch-level behaviour (assembling documents across the files of one batch, and using the form
  hint) stays with the pipeline. For now the hint is stored, and identification still decides.
- The watched folder (step 13b) reuses `Intake` and batches, with its own source configuration
  through maker-checker.

## Addendum: what became of each file (2026-12-29)

A tester's black-and-white scan was refused six seconds after the upload, and the Upload page kept
showing "Received, checking…": it asked for news only after "Submit the batch", called a file whose
pages were all refused "8 pages read", and forgot everything on a refresh.

- **Each upload carries its pages' outcomes** (`pages`: outcome, reason code, count): `processing`,
  `accepted`, `supervisor`, `refused` or `blank`. They come from the page and its document
  (`pipeline.api.page_outcomes`). `decoded` only says that the file could be opened.
- **`GET /batches`** lists the caller's own batches, newest first, with cursor pagination. Another
  person's or client's batches never appear (ASVS V8.2.2). Migration 0027 adds the index.
- **The Upload page** follows every file from the moment it arrives, shows refusals with their reason,
  goes on with an open batch after a refresh, and lists the ten latest batches.
- **File names are still never returned** (T06). The page keeps them in memory, until a refresh or
  sign-out. After that a file is shown by its number in the batch and its size.
