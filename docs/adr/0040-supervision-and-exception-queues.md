# 0040. Supervision and exception queues

- **Status:** Accepted (step 16a; step 16b addendum: classification, manual alignment, retries)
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

## Addendum (step 16b): classification, manual alignment, retries

### What the pipeline does by hand (`pipeline.manual`)

- **Classify a page** waiting for classification:
  - as page N of a published form (checked against the registry; `identify_method: manual`);
  - as an attachment (`unidentified`, so assembly attaches it);
  - as blank;
  - or reject it.

  The upload is then assembled once nothing else in it is waiting (`assemble_if_ready`, as the
  stages do).
- **Align a form page by its four corners.**
  - The supervisor clicks where the form's corners are on the page image: top-left, top-right,
    bottom-right, bottom-left. The image is the normalized page, the same pixels registration
    and cropping use.
  - The four pairs (template page corners in mm → those pixels) give the homography
    (`corner_homography`, solved directly with NumPy).
  - Refused: fewer than four corners, corners outside the scan (2% slack for paper edges), not
    convex and clockwise, or enclosing under 20% of it.
  - The page becomes `registered` with method `manual`, and its crops are deleted (migration 0020
    lets the application do that).
  - Once every form page of the document is registered, the document goes `in_review →
    classified` (an existing transition) and is cropped again.
  - This covers both `alignment_failed` pages and pages re-aligned after an operator reported a
    wrong crop.
- **Retry a failed document** from the state it failed in, read from its event history:
  - from `classified`, the form pages that aren't registered get registration again (or the
    document is cropped, if all are);
  - from `extracted`, review routing runs again;
  - anything else is 409 `retry_not_available`.

### Three things that would have silently broken

1. **Crop objects are write-once.** A re-crop under the same key would have kept the old, wrong
   image. Crops after a manual alignment now carry that alignment's tag (a digest of the
   homography) in their key; automatic crops keep their keys.
2. **Jobs are idempotent by key, and finished jobs keep their key.** A second crop, a retried
   registration, or routing a re-cropped document would never have run. Their keys now include
   the alignment tag or the failure event.
3. **Re-routing a document review had already seen.** `review.route` now reopens it:
   - every field that isn't final gets a new round of blind keys from its new crop;
   - final values stay final, and leftover tasks are cancelled;
   - the document is back `in_review`.

### API (`/api/v1/supervision`, `exception.handle`)

| Route | Purpose |
|---|---|
| `GET /forms` | published forms and their pages, to classify by hand |
| `GET /pages/{id}/image` | the normalized page; an audited content view (`supervision.page_viewed`) |
| `POST /pages/{id}/classification` | `form_page` (with form, version, page), `attachment`, `blank` or `reject` |
| `GET /documents/{id}/pages` | the document's form pages, with status and sizes in px and mm |
| `POST /pages/{id}/alignment` | the four corners; answers whether the document is being cropped again |
| `POST /documents/{id}/retry` | resume a failed document |

- Each action is audited: `supervision.page_classified`, `page_aligned`, `document_retried`.
- Another tenant's IDs answer 404 on all five ID routes.

### Evidence (16b)

- **`backend/tests/pipeline/test_manual.py`:**
  - the corners map exactly to the template corners;
  - a straight scan gives a plain scale;
  - six kinds of bad corners are refused.
- **`backend/tests/db/test_manual_work.py`** (14 tests on PostgreSQL):
  - the form list;
  - classification: invalid forms refused, a manual form page queuing assembly, the other kinds,
    a second decision 409;
  - the audited page image;
  - aligning the last failed page queues a re-crop with its own key, while one of two waits;
  - **the wrong-crop path end to end:** report, align, crops dropped, re-routing, finals kept,
    new rounds open, keying continuing;
  - alignment refused once the document has ended;
  - retries from `extracted` and from `classified`, a second retry 409, nothing to rerun 409;
  - tenants.
- **Pipeline:** the end-to-end tests (`test_page_stages.py`) still pass with the crop and job
  keys.

## Addendum (2026-11-28): the supervision screens (step 16d-2)

### What a supervisor sees

- **`/supervision`**, each part shown only with its permission (the server checks regardless):
  - **What is waiting** (`queue.manage`): the overview counts, refreshed every 30 seconds;
  - **Exceptions** (`exception.handle`): the four queues as tabs, oldest first, "Show more" with
    the cursor; review and stopped documents link to document mode;
  - **Fields being worked on** (`queue.manage`): live leases with "Take back".
- **`/supervision/documents/{id}`** (document mode, ADR 0030):
  - fields in form order with their state and warnings, values masked by class, marks shown as
    marks;
  - **Show** reveals one masked value (audited); **Hide** forgets it. Revealed values live only
    in the component's state;
  - **Show on the page** draws the field's region on the page image;
  - **Decision:** re-key and accept only for required-field marks, reject with a reason after a
    second click, retry for failed documents. A document whose fields can't be shown (form
    unknown) still offers its decisions;
  - **Priority** 0–9 (9 first) for open work.
- Server codes (states, reasons, errors) are shown translated. A code without a message is shown
  as itself: codes are constants, never values.

### Content views are read once

The document and each page image are audited per request. Their queries never refetch on focus or
remount, and a page image leaves memory with the page (`gcTime: 0`, object URL revoked).

### Drawing a field on its page

- The page image is the normalized scan, not warped to the template. Field regions are in template
  millimetres, so `GET /documents/{id}/pages` now returns each page's **homography** (template mm →
  page px, row-major 3×3; null until aligned). It is geometry, not content.
- The page is an SVG with the image and the region as a polygon (`viewBox` in page pixels,
  `vector-effect: non-scaling-stroke`): no inline styles under the CSP.

### Evidence (16d-2)

- `backend/tests/db/test_manual_work.py`: no homography before manual alignment; the stored one
  after.
- `frontend/src/supervision/homography.test.ts`: projection, the projective divide, wrong sizes.
- `frontend/src/supervision/Supervision.test.tsx` (10 tests):
  - overview rows translated;
  - queues: tabs, cursor paging, links;
  - taking back a lease;
  - parts hidden without their permission, with no request made;
  - masking, reveal and hide, the document read once;
  - the region polygon through the homography;
  - re-key, accept and a two-step reject with its reason;
  - reject only for other exceptions, with the refusal shown;
  - retry and priority;
  - a document with an unknown form keeps its decisions.
- Chromium against the production build under the CSP: overview, queues, leases, document mode,
  a reveal, and the outline on the right box of a synthetic page. No violations.

## Addendum (2026-11-28): classification and alignment on screen (step 16d-3)

### Classifying a page

- The classification queue links each page to **`/supervision/pages/{id}/classify`**: the page
  beside the choices (a page of a published form, with its form and page; an attachment; a blank
  page; reject).
- After it, the screen says whether the upload is being put together or other pages still wait.

### Aligning a page by four corners

- In document mode, a page that failed alignment (or any page of a document stopped for a wrong
  crop) has **"Align page N by hand"**. The editor draws the form's four corners on the page
  image and they are moved:
  - by dragging (pointer events, mapped through the SVG's screen matrix into page pixels);
  - or by keyboard: 1–4 chooses a corner, the arrow keys move it (Shift further), Enter aligns,
    Esc cancels.
- The corners start from the page's current alignment where there is one (its homography applied
  to the template's corners), else just inside the scan's edges.
- They are sent clockwise from top left, rounded to pixels. The server's refusals (not clockwise,
  outside the scan, too close) are shown as messages.

### Page images are loaded once

Page images have their own query keys (`page-image`), outside the `supervision` keys that a
decision invalidates. A decision, classification or alignment refreshes the lists and the
document, never an image, so it doesn't add an audited view.

### Evidence (16d-3)

- `frontend/src/supervision/Supervision.test.tsx`:
  - the queue links a page to its classification;
  - a form page classified with form, version and page (one image view);
  - a blank page needs no form; a refusal is shown;
  - corners moved by keyboard and sent in order;
  - impossible corners refused with the reason; Esc leaves the editor;
  - an aligned page starts from its homography.
- Chromium against the production build under the CSP: a corner dragged by mouse lands exactly
  where it was dropped (in page pixels); classification sends the chosen form page. No
  violations.

## Addendum: refused pages get a queue (step 19d-1, 2026-11-29)

### Context

The step 19 no-silent-failures test (`backend/tests/db/test_no_silent_failures.py`) sends a batch
with every `synthgen` edge case through the worker's real handlers, together with a corrupt file,
a bitonal scan and an unidentifiable page. It then checks that every file, page and document ends
somewhere a person can see it, with a reason.

It found one gap. A page that QA refused (`bitonal_scan`, `resolution_too_low`), or that failed,
before it joined a document had its reason only in the database:

- its file was decoded, so it was not a refused upload;
- it had no document, so it was in no document queue;
- the batch view showed the file as decoded.

The plan's rule is that every page leaves the pipeline as a result or as a routed exception with
a reason (CLAUDE.md), so this page left silently.

### Decision

- **A fifth exception queue, `pages`:** pages rejected or failed outside any document in the
  last 30 days, newest first, with their status and reason. It sits beside refused uploads and
  uses the same window.
  - Pages of a document still show with their document.
  - `pipeline.api.refused_pages` and `refused_page_count` read the queue; `Supervision` exposes it.
- **The overview** counts refused pages (`refused_pages`).
- **The supervision screen** has the tab and the overview row. `bitonal_scan` and
  `resolution_too_low` have their own text; for example, a bitonal page shows "Scanned in black
  and white only (scan in greyscale)".

### Evidence

- **The no-silent-failures test passes.** It shows the four outcomes in their queues:
  - `page_missing` and `form_unknown` under documents;
  - `decode_failed` under uploads;
  - `bitonal_scan` under pages.

  No page is left half-way unless its document is listed, and no job is dead.
- **Frontend:** a new test covers the tab, the reason text and the overview row; 64 tests pass.
- **The OpenAPI document and the generated types** are refreshed.

## Addendum (2026-12-30): how well the computer read

The Overview page has a table of the computer's readings in finished forms: read right, corrected by people, left
for people, per field type and per critical field, for the last 24 hours or 7 days. It comes from
`GET /supervision/reading` (`queue.manage`) and the right or wrong already stored with each final value (ADR 0030
addendum). It holds counts only, never a value, and shows no percentages: a few forms can't support an accuracy
claim. `ocricr-admin proposals` still gives the full report with intervals. With 14,000 finished forms in a week
the counts took about 0.2 s in a cloud session (indicative only).
