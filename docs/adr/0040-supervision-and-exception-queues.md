# 0040. Supervision and exception queues

- **Status:** Accepted (step 16a; classification, manual alignment and retries follow in 16b)
- **Date:** 2026-11-28
- **Deciders:** human (supervisor decisions on required-field marks: re-key, accept or reject,
  2026-11-28); agent
- **Related:** BUILD_PLAN §2.5 (lifecycle), §10 (no silent failures); Phase 1 plan §5.6, §5.14,
  step 16; threat model T22, T26; ADRs 0024, 0025, 0028, 0030, 0034

## Context

Steps 5–15 stop documents and pages for a person in several places, each with a reason code:

- **Classification:** pages `needs_classification`, where two templates look alike (ADR 0025).
- **The pipeline's own stops:** documents `in_review` with `form_unknown`, `page_missing`,
  `alignment_failed` or `page_failed` (ADRs 0024, 0025).
- **Failures:** documents `failed` after retries (ADR 0034).
- **Review:** documents flagged with `wrong_crop`, or `required_field_illegible` /
  `required_field_empty` (ADR 0030).
- **Intake:** refused uploads.

Supervisors need to see these queues with counts and ages, decide, and move work between people
(plan §5.14). Two open points:

- **The decisions on required-field marks** (a business rule): the human chose *re-key*, *accept*
  or *reject*.
- **Re-keying a value that is already `final`** would need `final → needs_review`, which the
  lifecycle in BUILD_PLAN §2.5 (a fixed decision) does not have.

## Decision

### The lifecycle stays as BUILD_PLAN §2.5 has it

- A required field whose keys agree on a mark is **not made final**. It stays in `reviewed`, holding
  the agreed mark, and the document goes to the exception queue once everything else is final.
- The supervisor's decision then uses existing transitions only:
  - **re-key:** `reviewed → needs_review`, the one allowed for mismatches;
  - **accept:** `reviewed → final`, produced by the supervisor, with the mark kept;
  - **reject:** the document goes `in_review → rejected`.

### Re-keying uses rounds

- `review_fields` and `review_tasks` carry a `round` (migration 0019). Task uniqueness is now
  (document, field, round, kind, slot).
- Re-keying moves the field to the next round, with its blind key tasks at priority 1.
  - **Nobody who keyed the field before is offered them** (`skipped_by`).
  - Resolution, the blind check and adjudication only see the current round.
- Earlier rounds stay as history: actions are never deleted.

### Queues (`review.Supervision`, `GET /api/v1/supervision/...`)

- **Overview** (`queue.manage`), each with counts and the oldest item:
  - review tasks open and leased, per kind;
  - review exceptions per reason;
  - documents per pipeline state, and reason where the pipeline stopped them;
  - pages waiting for classification;
  - uploads refused in the last 30 days.
- **`exceptions?queue=review|documents|classification|uploads`** (`exception.handle`): each item
  has its ID, state, reason and since when.
  - The first three are oldest first; refused uploads are newest first.
  - Cursor pagination.
  - The `pipeline` and `ingestion` modules provide the views of their own tables (`pipeline.queues`,
    `Intake.refused`) through their public APIs.
- **`tasks`** (`queue.manage`): live leases, with who holds what since when.

### Decisions and reassignment

- **`POST documents/{id}/decision`** (`exception.handle`), audited as
  `supervision.exception_decided` with the decision as its reason code:
  - `rekey` and `accept` apply only to `required_field_*` exceptions;
  - `reject` needs a reason code (`unreadable`, `incomplete`, `wrong_form`, `duplicate`, `other`),
    and works for any review exception and any document the pipeline stopped `in_review`;
  - it ends the document `rejected` with `rejected_<code>`, and cancels its open work;
  - anything else is 409 `decision_not_available`; classification, manual alignment and retries
    of failed documents are step 16b.
- **`POST tasks/{id}/release`** (`queue.manage`): takes a task back from whoever holds it
  (`supervision.task_released`).
- **`POST documents/{id}/priority`** (0–9, `queue.manage`): moves a document's open work ahead
  (`supervision.priority_changed`).
- **Tenants:** another tenant's IDs answer 404, and a test covers each route (`CROSS_TENANT_CASES`).

### Two bugs found on the way

1. **`pipeline_pages.status` was `varchar(16)`, but `needs_classification` has 20 characters.**
   - A page that identification found ambiguous could never have been saved. The job would have
     failed and the page dead-lettered as `failed`, instead of reaching a supervisor.
   - No test had stored one until the classification queue test did.
   - Migration 0019 widens the column to 32 and recreates its checks. Its downgrade turns such
     pages back into `unidentified` with their reason.
2. **Keyset pagination compared `(time, id)` as a row** (`tuple_`), which binds typed IDs without
   their column type, so the second page of a list failed.
   - `core.db.keyset_after` spells the comparison out column by column; every list uses it now.

## Evidence

`backend/tests/db/test_supervision.py` (12 tests on PostgreSQL), plus the updated review tests:

- **Overview:** counts of open and leased tasks, document states, classification and refused
  uploads.
- **Review exceptions:** listed oldest first across two pages with a cursor.
- **Re-key:** the field moves to round 2 and needs review; the two earlier keyers are not offered
  it; two new people key it; it resolves by agreement and the document is verified; audited.
- **Accept:** the field is final with its mark, produced by the supervisor, and the document is
  verified.
- **Reject:** a reason is required (and refused on other decisions); the document ends rejected
  with `rejected_incomplete`; a second decision gets 409.
- **What isn't decidable yet:** wrong crop can only be rejected; a document still in review isn't
  an exception.
- **Pipeline stops:** a `form_unknown` document is listed, can't be re-keyed, and is rejected.
- **Other queues:** a page waiting for classification (which exposed the column bug) and a refused
  upload, listed and counted.
- **Release:** the holder's submit then fails with `task_not_held`; releasing twice gets 409;
  audited.
- **Priority:** moves a later document's work ahead of an earlier one; out of range gets 422.
- **Tenants:** another tenant gets 404 on all three ID routes, sees no exceptions, and changes
  nothing.
- **Operators** get 403 on the overview.

## Consequences

- **"Final" stays final:** a final value never changes. A required field with an agreed mark
  becomes final only when a supervisor accepts it, and an accepted mark records the supervisor as
  its producer.
- **The decision codes are constants,** shown translated in the supervisor screens (16d). A bank
  that needs other rejection reasons gets them through a release, not configuration.
- **Step 16b** adds the remaining decisions:
  - classifying pages (then the upload is assembled);
  - four-point manual alignment for `alignment_failed` pages and wrong crops, then re-cropping and
    review in a new round;
  - retrying failed documents from where they stopped.
