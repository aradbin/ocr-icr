# 0039. Watched-folder sources

- **Status:** Accepted
- **Date:** 2026-11-28
- **Deciders:** human (Phase 1 plan approval, §5.4, §5.12); agent
- **Related:** Phase 1 plan §5.4, §5.12, step 13; threat model T01, T06, T22, T29; ADRs 0022,
  0028, 0029, 0034, 0038

## Context

Branch scanners at Bangladeshi banks usually drop files on a network share. The plan asks for
watched-folder sources with these rules:

- **polling**, because filesystem events are unreliable on network shares;
- a file is complete once its size and modification time are stable for two polls;
- `processing/`, then `done/` or `failed/` (or delete);
- each source has its tenant, a default form hint and a quota;
- sources are created through maker-checker.

Three things needed deciding:

- how a source names its folder without letting an admin reach arbitrary paths, or another tenant's
  files;
- how several workers avoid picking up the same file;
- how a crash between steps never loses or duplicates a file.

## Options

1. **Folder configuration:**
   - (a) an absolute path per source;
   - (b) a path relative to a per-tenant directory under one installation root.

   With (a), anyone who can get a source approved can read any directory the worker can, including
   another tenant's share. **(b) confines every source to `<watch_root>/<tenant id>/` by
   construction.** The installer creates that directory, and its share permissions, per tenant.
2. **Several workers:**
   - (a) per-source locks on every poll;
   - (b) one leader for all folders.

   **(b)** keeps the stability observations in one process, and lets a file be renamed without
   racing another worker's recovery. Leadership is a session-level PostgreSQL advisory lock. It is
   released when the leader stops or its connection drops, and another worker takes over at its
   next poll.
3. **Crash safety:**
   - (a) move files back to the inbox on restart;
   - (b) a random token in the `processing/` name, recorded on the upload.

   (a) duplicates files that were received just before the crash. **(b) makes recovery exact**:
   on every poll, a file in `processing/` whose token has an upload is finished; one without is
   received again.

## Decision

### Configuration (`admin_ingestion_sources`, migration 0017)

- **A source holds:**
  - its name;
  - its folder: 1–4 plain segments (letters, digits, `.`, `_`, `-`, not starting with `.`), with
    `processing`, `done` and `failed` reserved;
  - an optional form hint, which must be a published Form Definition;
  - `max_pending_pages` (2,000 by default);
  - `after_success`: `move` (the default) or `delete`;
  - its status: `active` or `disabled`.
- **Uniqueness:** names are unique among active sources. Folders may not overlap: the same, a
  parent or a child, compared case-insensitively for Windows shares. A partial unique index backs
  this up.
- **Change types** `source_create`, `source_update` and `source_disable` are proposed with
  `config.propose` and approved with `config.approve` by a different config admin, as for Form
  Definitions. The update diff lists only the changed settings. The fingerprint covers every
  source of the tenant.
- **Routes:**
  - `GET /api/v1/ingestion-sources` needs `config.read`;
  - `POST /api/v1/change-requests/source-create|source-update|source-disable`;
  - decision routes from the factory (ADR 0029).
- **Setting:** `ingestion.watch_root` (absolute). Workers watch nothing while it is unset.
  `ingestion.watch_poll_seconds` is 10 by default.

### The watcher (`ingestion.FolderWatcher`, a thread in the worker)

- **Each poll**, for every active source of every active tenant:
  1. **Resolve the folder.** It must resolve, symlinks included, to a directory inside the
     tenant's directory. Otherwise the source is skipped with `watch.folder_unavailable`, and the
     other sources carry on.
  2. **Create the subfolders.** `processing/`, `done/` and `failed/` are created (mode 750) if
     missing; a subfolder that exists as anything but a real directory makes the source
     unavailable.
  3. **Finish interrupted files.** Files already in `processing/` are finished (see crash
     safety).
  4. **Pick up new files.** A regular, non-hidden file directly in the folder is picked up when
     its size and `mtime_ns` equal the previous poll's. Directories, symlinks and dotfiles are
     ignored.
     - It is first renamed to `processing/<16 hex token>_<name>`, with the name cut to 200 bytes
       if needed. A rename that loses to a deletion is skipped.
     - It is then opened with `O_NOFOLLOW` and checked to be a regular file. Its bytes are streamed
       into `Intake.receive` as the upload's `source_ref` (the token), with the original name
       (sealed) and an `intake.upload_received` audit event (actor kind `system`, the source ID
       as actor), all in the upload's transaction.
     - **Outcomes:**
       - accepted for checks: `done/`, or deleted;
       - refused while streaming (`file_too_large`): `failed/`;
       - unreadable: `failed/`;
       - a file in `processing/` without our token prefix: `failed/`.
  5. **Batch.** One batch per source and poll (channel `watched_folder`, with the source's form
     hint and ID), submitted at the end of the poll.
- **Quota:** before each file, the tenant's pending pages plus undecoded uploads are compared with
  the source's `max_pending_pages`. At or over it, pickup pauses with `watch.quota_reached`, and
  files simply wait in the folder.
- **Crash safety:**
  - A file is in exactly one of the inbox, `processing/`, `done/` or `failed/`.
  - Storage or database failures leave it in `processing/`, and the next poll finishes it: an
    upload with its token exists, so it is moved on, not received again.
  - A unique partial index on `(tenant_id, source_ref)` guarantees one upload per file.
- **No PII in logs** (T06): events carry the source ID, upload ID and an outcome
  (`watch.file`), never names.
- **Metric:** `ocricr_watch_files_total{outcome}` counts files by outcome.
- **Downstream:** the intake path is unchanged. Type checks, decoding in the sandboxed decoder
  (ADR 0022) and the pipeline follow from the queued safety job, as for any upload.

## Evidence

`backend/tests/db/test_sources.py`, on PostgreSQL and a temporary filesystem:

- **Configuration:**
  - create, update (with the diff) and disable, with four eyes; self-approval refused;
  - a folder reusable after its source is disabled;
  - overlapping folders (parent, child, other case), a taken name and an unknown form hint
    refused;
  - twelve bad folder strings refused: absolute, `..`, hidden, empty segments, too deep, reserved,
    backslash, too long;
  - a published form accepted as the hint;
  - only config admins may propose; operators can't list;
  - another tenant sees nothing and gets 404 on all nine decision routes (in `CROSS_TENANT_CASES`).
- **Watcher:**
  - a file is taken only after two equal polls, not while it grows;
  - the upload, its sealed Bengali name, the batch (channel, source, submitted) and the audit
    event;
  - no second upload on later polls;
  - dotfiles, directories and symlinks ignored;
  - too-large files to `failed/`, others deleted when configured;
  - the quota pauses pickup;
  - recovery: a received file is finished without a second upload, an unreceived one is
    received, a foreign one goes to `failed/`;
  - a storage failure is retried from `processing/` on the next poll;
  - a symlink escaping into another tenant's directory and a missing folder are skipped, and the
    other sources still run;
  - only one leader; the loop polls only while leading and releases the lock on stop.

## Consequences

- **Installation:** the installer creates `<watch_root>/<tenant id>/` per tenant and shares it to
  that bank's scanners only. Its runbook says so, and the folder names in sources are relative to
  it.
- **Retention:** with `after_success: move`, original scans stay in `done/` on the share. Banks
  either choose `delete`, or purge `done/` and `failed/` under their retention policy. The
  data-handling guide will say so with the installation guide (step 19).
- **Throughput:** one worker does all folder I/O. At pilot volumes (a few thousand pages a day),
  that is far below what one thread can stream. If it ever isn't, sources can be split across
  leaders by lock key.
- **Later:** a file's later rejection (unsupported type, decoder refusal) shows on the batch and
  in the exception queue, not by moving the file back to `failed/`. The file was already accepted
  at `done/`.
