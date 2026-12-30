# 0030. Review workflow: policy and keying validation

> **Changed by ADR 0048 (2026-12-30):** checkers now work through one form at a time, in form order, and see the
> whole form while they do. Where this ADR says that operators see crops only, that keyers never see the
> document, or that tasks are ordered by field type, ADR 0048 applies instead. Blind second keys are unchanged,
> except in the demo, where one person may do every step (ADR 0050).

- **Status:** Accepted (policy and validation, step 15a-1; the task workflow follows in 15a-2 as an
  addendum)
- **Date:** 2026-11-28
- **Deciders:** human (Phase 1 plan §2 item 5, blind double keying, 2026-11-24; the four review rules
  below, 2026-11-28); agent
- **Related:** BUILD_PLAN §2.5 (field states), §3; Phase 1 plan §5.11, §5.14, step 15; threat model
  T15, T24, T26; ADRs 0006, 0027, 0029, 0036

## Context

Phase 1 has no recognition: every field is keyed by a person, from its crop (ADR 0036). The plan sets
the shape of the workflow:

- **field mode** for operators;
- **document mode** for senior verifiers and supervisors;
- **keying policy per field** from the Form Definition's `verification` mode:
  - `auto` and `always_review`: one operator;
  - `double_review`: blind double keying, approved 2026-11-24;
- **QA sampling:** `qa_sample_rate` of single-keyed fields gets a blind second key;
- **adjudication** of mismatches by a senior verifier;
- **values constrained by the Form Definition** (charset, length, char-box count, `dd/mm/yyyy` dates,
  radio options) and NFC-normalized.

It left open how the "illegible" and "empty" shortcuts resolve, what the validators named in a Form
Definition do while there are no bank rules yet, what a QA mismatch leads to, and who may
adjudicate. These are business rules (CLAUDE.md), so the human decided them.

## Decisions (human, 2026-11-28)

1. **Illegible and empty are marks.** In double keying they are compared like values.
   - An agreed mark becomes the field's final value (no text, with the mark).
   - If the field is `required`, the document goes to the supervisor exception queue
     (`required_field_illegible` or `required_field_empty`) instead of becoming `verified`. Such a
     field waits in `reviewed` until the supervisor decides (ADR 0040).
2. **Named validators warn.**
   - They run while keying. A failure shows a warning, and the operator confirms the value as
     written on the form (the paper itself may be wrong).
   - The confirmation is recorded with the action.
   - Hard rules from the bank come in Phase 2.
3. **A QA-sample mismatch goes to adjudication,** like a double-keying mismatch. Either way the
   disagreement counts in the operator-accuracy reports.
4. **The adjudicator is a senior verifier who keyed neither value:** `task.adjudicate`, and four
   eyes on every disputed value.

## Keying validation (`ocricr.validation`)

### Constraints (`keying.prepare`, hard)

Every submitted value is checked on the server. The same rules (`keying_rules`) go to the UI, which
constrains input as the operator types. Each value is NFC-composed, and control characters and
bidirectional overrides are refused.

| Field | Accepted | Written / normalization base |
|---|---|---|
| Char boxes, text line | the field's charset; at most the box count or `max_length`; upper-case charsets are upper-cased; surrounding spaces trimmed | the text |
| Date | `dd/mm/yyyy` (separators optional), a real Gregorian date, year ≥ 1900 | `ddmmyyyy` / ISO `yyyy-mm-dd` |
| Radio group | one of the option values | the value |
| Checkbox, signature, photo | true or false (ticked; present) | the flag |

- **Charsets:**
  - `digits`: ASCII digits, plus Bengali digits on Bengali or mixed-script fields;
  - `latin_upper`: A–Z, space, `.` `'` `-` (names such as `MD. RAHIM`);
  - `latin_upper_digits`: the same with digits and `/`;
  - `latin_text`: letters, digits and common punctuation;
  - `any`: any printable text.
- **Refusal codes:** `charset`, `too_long`, `date_format`, `date_invalid`, `option_unknown`,
  `invalid_character`, `value_type`, `value_missing`. An empty value is a mark, not a value.

### Plugins (`plugins`)

- **Normalizers** (no parameters), applied in the Form Definition's order after NFC:
  - `collapse_whitespace`, `uppercase`, `lowercase`, `strip_spaces`;
  - `digits_only`, which maps every Unicode decimal digit, Bengali included, to ASCII. A NID keyed
    in Bengali digits then matches one keyed in ASCII.
  - Double keys agree when their normalized values are equal.
- **Validators**, which only warn (decision 2), each with a parameter model:
  - `valid_date`, `not_in_future`;
  - `nid_format(lengths)`;
  - `bd_mobile_format`: `01[3-9]` plus 8 digits, optionally with `880`;
  - `email_format`, `positive_amount`, `integer_range(min, max)`.
  - Absent values are not validated.
- **Cross-field validators** check final values per document, also as warnings:
  - `min_age(years)` on (date of birth, reference date);
  - `values_differ` (e.g. applicant and nominee NID);
  - `nid_birth_year` on (NID number, date of birth): a 17-digit number starts with the year of birth
    (added 2026-12-29).
- **Publishing:** `check_plugins` refuses a Form Definition that names an unknown plugin, gives bad
  parameters, or gives a cross-field rule the wrong number of fields.
  - It runs in `check_bundle`, so both `ocricr-admin formdef validate` and the upload route refuse
    such a form, before it can be published (`plugins_invalid`).
  - The command line also prints which plugin is wrong.

## Evidence

- `backend/tests/validation/test_keying.py`:
  - prepared values per field type (names upper-cased and trimmed, three date spellings, flags,
    radio options, NFC composition of Bengali);
  - 15 refused inputs with their codes (too long, charset, a letter O in a NID, a bidi override, a
    NUL, 31 February, a two-digit year, an ISO date typed instead of `dd/mm/yyyy`, an unknown option,
    wrong types);
  - the rules sent to the UI;
  - Bengali digits only on Bengali-script fields;
  - property tests: accepted text never holds control or bidi characters and never exceeds its
    limit, and every real date round-trips with every separator.
- `backend/tests/validation/test_plugins.py`:
  - each normalizer on the demo form; Bengali digits to ASCII;
  - eleven validator cases, passing and warning;
  - cross-field rules: a birthday one day short of 18, an equal NID, missing values;
  - the demo form names only known plugins; unknown plugins, bad parameters and wrong arity are
    reported;
  - a property test that normalizing is idempotent.
- `backend/tests/admin/test_bundles.py`: a bundle naming an unknown validator is refused with
  `plugins_invalid` and the detail.

## Consequences

- **Single source of rules:** the UI and the server apply the same constraints. A value the server
  refuses is a bug in the UI, not a surprise for the operator.
- **Warnings don't block:** wrong data on the paper is captured as written, with a recorded
  confirmation. Phase 2 can turn chosen validators into hard rules, with the bank's approval,
  without changing the interface.
- **Marks on required fields block** a document from export until a supervisor deals with it, which
  costs supervisor time where forms are often incomplete. It can be revisited per bank.
- **New normalizers and validators** are code changes, reviewed and released. A Form Definition can
  only use what the release ships.

## Addendum (step 15a-2): the review workflow

### Data (`review_*` tables, migration 0018, forced row-level security)

- **`review_documents`:** `in_review`, `done`, or `exception` with a reason; failed cross-field rules
  as warnings.
- **`review_fields`:** the field's state (BUILD_PLAN §2.5), whether it needs one or two blind keys,
  whether it was picked for QA, the final value written and normalized (sealed), a mark, who
  produced it, and validator warnings.
  - Who produced it: a user ID, or `agreement` when two blind keys matched.
  - A check constraint keeps a final field with its producer and with either a value or a mark.
- **`review_tasks`:** a key task per blind slot, and an adjudication task on a mismatch.
  - Each task records its lease (holder, expiry), when its crop was first shown, who skipped it, and
    who finished it.
  - Constraints: a holder only while leased; a finisher only when done.
- **`review_actions`:** every action, append-only, partitioned by month like the audit log.
  - Records the actor, the value written and normalized (sealed), the mark, the warnings confirmed,
    the client's active time, and when the crop was served.
- **Grants:** the application role updates only workflow columns and can only insert actions.

### Routing (`review.route`)

- The crop stage queues it in the same transaction as the move to `extracted`.
- In one transaction with the move to `in_review`, it creates every field in `needs_review`, with
  one key task, or two:
  - for `double_review` fields;
  - for a `qa_sample_rate` draw (`secrets`) on the others.
- It runs once per document; a retried job finds the document no longer `extracted`.
- The demo form now has `double_review` on its 11 provisional critical fields, as plan §2 item 5
  said.

### Workflow (`ReviewService`)

- **Leases:** `next_tasks` renews the tasks a person holds and tops them up to **three** (pre-fetch),
  with **10-minute** leases.
  - Order: priority (adjudications first), then field type (field mode groups like fields across
    documents), then age.
  - `FOR UPDATE SKIP LOCKED` keeps parallel claims apart.
  - An expired lease is free for anyone; a skipped task is not offered again to whoever skipped
    it.
- **Blind keys:**
  - Nobody gets a field's second key while holding, or after submitting, its first.
  - One claim takes at most one slot of a field: the blind check can't see the claim's own rows,
    which a test caught when one operator got both slots of four fields.
  - Nobody sees the other key's value.
- **Submitting:**
  - Only the holder with a live lease; an adjudication only through its own route.
  - Then the keying constraints (hard, 422 with a code).
  - Then the validators: 422 `warnings_unconfirmed`, listing them, until the operator confirms.
  - The action and the task's completion are written with an audit event (`review.field_keyed`
    or `review.field_adjudicated`).
- **Resolving:**
  - One key: final (`needs_review → reviewed → final`).
  - Two keys equal in normalized value and mark: `double_reviewed → final`, produced by
    `agreement`.
  - Different: back to `needs_review`, with an adjudication task for a senior verifier who keyed
    neither. Their value is final.
- **Completing:** when every field is final, the document is checked.
  - A required field with a mark sends it to the exception queue (`required_field_illegible` or
    `required_field_empty`).
  - Otherwise cross-field rules are recorded as warnings, and the document moves to `verified`
    (export follows in step 17).
- **Wrong crop:** sends the document to the exception queue at once (`wrong_crop`) and cancels its
  open tasks. Manual alignment is step 16.
- **Content views:**
  - The crop is served only to the task's holder, and audited (`review.crop_viewed`).
  - An adjudicator's view of the two keys is audited (`review.values_viewed`).
  - Flags are audited (`review.document_flagged`).
  - Values are never logged.
- **Handling time:** the client's active time (`duration_ms`), and the server's span from the crop
  being served to submission, go with each action (plan §8 reports).
- **Dates and "today":** `not_in_future` allows one day of slack, so a form dated today in Dhaka is
  not "in the future" in UTC. Warnings only.

### API (`/api/v1/review`)

| Route | Permission | Purpose |
|---|---|---|
| `POST /tasks/next` | `task.work` | lease and list up to three key tasks |
| `POST /adjudications/next` | `task.adjudicate` | the same for adjudications |
| `GET /tasks/{id}` | `task.work` | the field: label, required, keying rules with option labels; for adjudications the two keys |
| `GET /tasks/{id}/crop` | `task.work` | the crop (PNG, `no-store`) |
| `POST /tasks/{id}`, `POST /adjudications/{id}` | `task.work`, `task.adjudicate` | submit a value or mark, confirmed warnings, active time |
| `POST /tasks/{id}/skip`, `/wrong-crop` | `task.work` | hand back; flag the document |

- **Problem responses:** they now carry constant `errors` entries; for warnings, each entry's
  `type` is the validator name. Inputs are never echoed.
- **Tenants:** another tenant's task IDs answer 404 on every route (`CROSS_TENANT_CASES`).
- **Form Definitions:** read from the registry (`RegistryDefinitions`, cached, published or retired
  versions only), or from the directory in development.

### Evidence

- **`backend/tests/db/test_review.py`** (22 tests on PostgreSQL):
  - routing, once only, and QA sampling;
  - a full blind double-keying run to `verified`, with producers and final values;
  - a mismatch adjudicated by a third person, with both keyers refused;
  - marks agreeing; a required illegible field; an optional empty field; a mark against a value;
  - four constraint refusals;
  - warnings that must be confirmed, and are recorded on actions and the field;
  - cross-field warnings;
  - values sealed at rest (the NID never appears in stored bytes);
  - pre-fetch renewal and top-up; lease expiry; skips;
  - crops for the holder only, audited;
  - wrong crop cancelling all work;
  - handling time; other tenants; "today".
- **`backend/tests/db/test_review_api.py`:**
  - field mode over HTTP: rules, crop headers, warning confirmation without echo, a charset
    refusal;
  - radio labels;
  - adjudication: 403 for operators, 404 through the key route;
  - skip and wrong crop;
  - malformed IDs;
  - six routes from another tenant.
- **Pipeline:** `test_page_stages.py` still passes with the crop stage queuing review.

## Addendum (step 15b): the field-mode screen

- **Routes:** `/review` (field mode, `task.work`) and `/adjudication` (`task.adjudicate`); the menu
  shows each only to people with the permission.
- **Pre-fetch:** `ReviewQueue` keeps the three leased tasks with their detail **and crop already
  loaded**, so after `Enter` the next field appears without a request. It then tops up behind it.
  - Crops are object URLs (`blob:`, allowed by the CSP's `img-src`), revoked when done.
  - A task given to someone else meanwhile (409 `task_not_held` or `lease_expired`) is dropped
    without fuss.
  - When nothing is waiting, the screen checks again every 20 s.
- **Constrained input** (`review/input.ts`), from the server's keying rules:
  - text is upper-cased where the charset says so, and a keystroke the pattern or length would
    refuse isn't accepted;
  - dates are masked as `dd/mm/yyyy` while typing;
  - options are chosen with number keys; ticks and presence with `Y` and `N`.
  - The server checks everything again.
- **Keys** (all listed on screen; nothing needs a mouse):

  | Key | Action |
  |---|---|
  | `Enter` | submit; after a warning, `Enter` again keeps the value as written |
  | `Alt+I`, `Alt+E` | mark illegible, empty |
  | `Alt+S` | skip |
  | `Alt+W` twice | wrong crop (the second press confirms: it sends the document to supervisors) |
  | `Alt+Z` | zoom the crop |
  | `Alt+1`, `Alt+2` | adjudication: take key 1 or 2 (dates shown back as `dd/mm/yyyy`) |

  - The work surface takes focus when the field has no text input, so these keys always reach
    it. A component test caught number keys doing nothing on choice fields before that.
- **Warnings and errors:** validator warnings and keying refusals are shown from typed messages per
  code, with a generic fallback; server text is never shown. A changed value needs confirming
  again.
- **Handling time** (`ActiveTimer`): active time from showing the field to submitting, counting the
  gaps between key and pointer events of at most 60 s (plan §5.14), sent as `duration_ms`.

### Evidence (15b)

- **Component tests:**
  - `review/FieldMode.test.tsx` (9 tests):
    - keying from the crop: a digit refused in a name, the value upper-cased, active time sent,
      the next field shown;
    - a warning, then `Enter` again with `confirmed_warnings`;
    - `Alt+I`; number keys and `N`; an empty value not sent;
    - `Alt+W` needing two presses; a lost task dropped; the empty queue;
    - adjudication showing both keys, with `Alt+2` taking the second.
  - `input.test.ts` (5 tests): the constraints, including Bengali digits only where the pattern
    allows them.
  - `activeTime.test.ts` (2 tests): idle gaps left out.
- **Real browser:** the production build, served with the CSP header, in Chromium.
  - A field keyed by typing (`md rahim` sent as `MD RAHIM`) and a radio chosen with `2`, both
    submitted with `Enter`.
  - The crop image loaded from its `blob:` URL, and there were **zero CSP violations**.

## Addendum (step 16c): document mode, masking and reveal, undo

### Document mode (`review.DocumentViews`)

- **Contents:** one document's fields in Form Definition order, each with:
  - its page and region (mm, to highlight it on the page image);
  - type, required flag, PII class and state;
  - its **final value as written**, masked for `government_id`, `financial` and `contact`
    (plan §5.11: the last three characters, e.g. `••••••••••789`);
  - its mark, producer, warnings and round;
  - and the document's form pages.
- **Fields that aren't final show no value:** keys stay blind until they agree or are decided.
- **Who:**
  - supervisors (`GET /supervision/documents/{id}`, `document.view`);
  - the senior verifier **holding an adjudication task** of the document (`GET
    /review/tasks/{id}/document` and `/page`, `task.adjudicate`). These are the "assigned
    documents" of plan §5.11; anyone else gets 409 `task_not_held`.
  - Operators never get it; they see crops only.
- **Audit:** every document view (`review.document_viewed`) and page image
  (`supervision.page_viewed`) is an audited content view.

### Reveal

- `POST /supervision/documents/{id}/reveal {field}` (`document.view`) shows one final value in
  full.
- It is audited as `review.value_revealed`, with the **field's name** as reason: a Form Definition
  identifier, never a value.
- A field that isn't final gets 409 `not_final`; an unknown one gets 404.

### Undo within 30 seconds (plan §5.11)

- `POST /review/tasks/{id}/correct` (`task.work`) replaces **your own** key **within 30 s**, while
  nothing depends on it yet:
  - the document is still `in_review`;
  - the field is in the same round;
  - no other key of it has been submitted.
- **Single-key fields** are corrected in place: same producer, still final. "Final" isn't reopened
  (BUILD_PLAN §2.5); the 30-second window is part of producing it.
- **Blind keys** can be corrected until the other key arrives; the correction is what gets
  compared.
- **Refused:**
  - a correction to a mark on a single-key **required** field (409: that's a supervisor matter);
  - someone else's key (409 `correction_not_allowed`);
  - after the window (409 `undo_window_passed`);
  - after comparison (409 `too_late`).
- **History is never rewritten:** a correction is a new `correct` action (migration 0021), audited
  as `review.field_corrected`. Resolution and the adjudicator's view take each task's latest action.

### Evidence (16c)

`backend/tests/db/test_document_mode.py` (8 tests on PostgreSQL):

- masked document view in form order: NID and mobile masked, names and ticks plain, the raw NID
  nowhere in the response, audited, 403 for operators;
- reveal with its field-name audit; unknown and not-final fields;
- no values before fields are final;
- an adjudicator's document mode and page image, refused to others and to operators;
- a single key corrected within the window (history keeps both actions), then refused after it;
- only your own key, never a required mark, still constrained;
- a blind key corrected before the second key arrives and then compared, refused after;
- another tenant gets 404 on all five routes.

## Addendum (2026-11-28): the undo and upload screens (step 16d-1)

### Undo in field mode

- **Alt+U** within 30 seconds of a submitted key reopens that field, its crop still loaded: the
  queue keeps the last submitted key task (and its crop's object URL) aside instead of discarding
  it. Enter sends `POST /review/tasks/{id}/correct`; Esc goes back to the queue without sending.
- A correction is only a new value or mark: skip, wrong crop and a second undo are not offered
  while correcting. The server's refusals (`undo_window_passed`, `too_late`,
  `correction_not_allowed`) are shown as messages.
- Adjudication has no undo (a decision is final at once), so the hint and the key are only in key
  mode. After 30 seconds Alt+U says there is nothing to undo.

### Upload screen

- `/upload` for anyone with `batch.upload`: an optional form hint from the published forms
  (`GET /batches/forms`, titles only, no layout), files by drop or a file button (the keyboard
  path), then submit.
- Each file is sent as the raw body with its name percent-encoded in `X-File-Name` (ADR 0038),
  never in the URL. The batch is created with the first file; the hint can't change after that.
- After submit, the batch is polled every 3 seconds until every upload is decoded, rejected or
  failed. Refusal reasons and send problems are shown as message codes, never server text.

### Evidence (16d-1)

- `backend/tests/db/test_forms.py`: uploaders see published forms as hints; auditors get 403.
- `frontend/src/review/FieldMode.test.tsx`: Alt+U corrects the last field and returns to the
  queue; Esc sends nothing; after 30 s nothing to undo; a refused correction says why.
- `frontend/src/upload/UploadPage.test.tsx`: one batch with the hint, file names (Bangla
  included) only in the header, the raw body; a refused file says why; polling stops once settled.
- Chromium against the production build under the CSP: upload, submit and poll, and an undo
  with the crop still loaded; no violations.

### Still to come

- **Step 16d-2:** the supervision screens, including document mode with reveal (ADR 0040
  addendum).

## Addendum (2026-11-28): adjudicators' document mode on screen (step 16d-3)

- In adjudication, **Alt+D** shows the whole document under the field:
  - every field, masked by class, the field being adjudicated highlighted;
  - the field's page with the field outlined.
- Alt+D again hides it. Both are audited views, loaded only when asked for and once per task.
- There is no reveal: adjudicators see masked values only. Revealing stays a supervisor action.
- Keyers have no document mode: a blind keyer must not see the document around the field.
- The document's pages now carry their homography here too (`GET /review/tasks/{id}/document`),
  to outline the field on its page.

Evidence:

- `backend/tests/db/test_document_mode.py` checks the homography in the adjudicator's document.
- `frontend/src/review/FieldMode.test.tsx` covers Alt+D for adjudicators (masked fields, the
  current field, the outline, loaded once) and that keyers have no Alt+D.

## Addendum 2026-12-29: machine readings as proposals (demo plan items 4 and 5)

- One key of a field (slot 1) starts from the machine's reading, marked as such on screen. The other key, an
  adjudication and a correction (undo) start empty, and the API does not send them the reading. A reading
  the keying rules would refuse is not offered.
- Nothing is final without a person's submission. Each submission that started from a reading records
  `confirmed` or `corrected`, in `review_actions` and as the reason of the `field.keyed` audit event. Each
  final field records whether the reading was `right` or `wrong` (migration 0025). No values are added.
- `ocricr-admin proposals --tenant ... [--form ID@VERSION]` prints how often readings were right per field
  type and critical field, with 95% intervals, and the handling time with and without one.
- Known limit: a person may confirm a wrong reading without looking. On double-keyed fields the other, blind
  key catches it; on single-keyed fields only the QA sample does.
