# ADR 0048: Checkers see the whole form, one form at a time

Date: 2026-12-30. Status: accepted. Decider: the project owner, on 2026-12-30 ("Whole form, as designed").
Changes ADR 0030 (field mode, order of work) and Phase 1 plan §5.11 and §5.14.

## Context

Until now a checker saw one field's picture at a time, taken from many forms and grouped by field type.
Nobody but supervisors, and the senior person settling a value, saw a page. That kept each person's view of a
customer small, but it made checking hard to follow: no sense of which form this is, how much is left, or what
is written around an unclear word. The approved screen design shows the list of values, the page and
the entry box side by side.

## Options

1. **Keep single fields.** Smallest view of personal data. Unclear handwriting has no context, and
   people can't tell where they are in a form.
2. **The page only on request.** Fewer page views, but a click for each doubt, and work still jumps between
   forms.
3. **The whole form, one form at a time.** Chosen. Every checker sees every form page of the forms they
   work on.

## Decision

1. **Work is handed out by form.** A person gets the fields of one document in one role (first key, second
   key, or settling), in form order, three at a time as before, until none is left for them. While they hold a
   lease there, nobody else gets that role on that document. The other role stays open to a second person.
2. **Which form next:** the highest priority; among forms of the same priority, first one the person keyed part
   of in the last 12 hours and left, then the oldest (changed 2027-01-02, see below). Picking takes turns per tenant (an advisory lock held for the pick), so two people can't start
   the same form in the same role.
3. **What a checker may open:** `GET /review/tasks/{id}/form` and `/form/pages/{n}`, only while holding a
   live lease on a key task of that document (`task.work`; otherwise 409 `task_not_held`, or 404 for another
   tenant). They get:
   - the fields of their own role, with place on the page and open, done or skipped;
   - the form's own pages. Cards and papers behind the form stay with supervisors.
4. **Never a value.** The answer holds no reading, no typed value, no final value and nothing about the
   other person. The second person is still blind: they see the paper, not what was typed or read.
5. **Every view is audited:** opening the form (`review.document_viewed`) and each page image
   (`supervision.page_viewed`), with who and when. The screen loads each once per form, so the log shows what
   a person looked at.
6. **If the form can't be shown,** the field's own picture and entry box still work.

## Evidence

- `backend/tests/db/test_review.py`: one form at a time in form order; two people never in the same role;
  coming back to an unfinished form, unless another has a higher priority; an expired lease frees it.
- `backend/tests/db/test_document_mode.py`, `test_review_api.py`: holder only, no values in the answer, only
  form pages, audited. `backend/tests/api/test_authorization.py`: another tenant gets 404 on both routes.
- `frontend/src/review/FieldMode.test.tsx`: each view asked for once; the next form replaces the one before;
  turning a page keeps the keyboard in the entry box; entry works without the form.
- With 5,000 waiting forms (220,000 tasks), picking a form took about 45 ms in a cloud session (indicative
  only), using the index of migration 0029.

## Change of 2027-01-02: priority goes before an unfinished form

An unfinished form used to come before any priority. In the demo, someone who had keyed part of an old scan kept
getting it back, and never reached new forms a supervisor had moved ahead. Setting a priority is a person's
decision, so it now wins. A form someone is keying at that moment isn't interrupted: this applies when they hold
no work. Who may get which form or value doesn't change. With one person, a value sent back still goes before
all of this (ADR 0050).

With 5,000 waiting forms (225,000 tasks), picking a form takes about 150 ms in a cloud session, for someone coming
back as for someone starting (indicative only).

## Consequences

- **More personal data on more screens.** An operator now sees a customer's name, NID, photo and signature
  together. What limits it: only forms they are working on, only while they hold the work, every view
  recorded, no download and no list to browse. Alerts on unusual viewing (threat T25) matter more now.
- **A bank may want the narrower view.** Showing pages per bank or per form type is not built; it would be a
  setting approved by two people.
- Keying many fields of one type in a row, across forms, is gone. Handling time is measured per task as before,
  so the two can be compared.
- A person who skips a field finishes the rest of that form first; the skipped field then waits for
  someone else.
- A form left half done waits until its lease ends (10 minutes) before anyone else can go on with it.
