# ADR 0047: Forms list and document numbers

Date: 2026-12-29. Status: accepted (part of the screen design the project owner approved).

## Context

People could not see where a form was. Supervisors had counts per queue; the person who uploaded a
file saw only that its pages were accepted. Documents were known by a 36-character ID that nobody
can say on the phone.

## Decision

1. **Numbers.** Every document gets a number, 1, 2, ... within its tenant, when it is created. A
   counter row per tenant (`pipeline_document_numbers`) is raised in the transaction that creates
   the document, so a rollback leaves no gap. Migration 0028 numbers existing documents, oldest
   first. The number is a label: the API still addresses documents by ID.
2. **Stages.** A document shows in one stage, the earliest with work left: being read, first check,
   second person, to settle; or stopped, finished, rejected. The stage is computed from the pipeline
   state and the open review tasks, never stored, so it cannot disagree with them.
3. **What the list shows.** Number, form type, when received, stage, how many values are done, and
   the reason a form stopped. Never a value, a customer name or a file name.
4. **Who sees what.** `GET /documents` needs `queue.manage` (supervisors, who already see every
   queue). `GET /documents/mine` needs `batch.upload` and returns only documents from the caller's
   own batches, the rule `GET /batches` already has. No role gained a permission, and opening a form
   still needs `document.view`.
5. **Counts** are shown only for stages with work left. Finished documents only grow in number, so
   counting them on every refresh would get slower for ever.

## Options considered

- *A global sequence*: simpler and without the counter lock, but numbers would have gaps and show
  one tenant how busy the others are.
- *Storing the stage on the document*: a faster filter, but one more thing every review action must
  keep right.

## Consequences

- Creating documents of one tenant takes turns on one row, for the length of the assembly
  transaction. Another tenant is never affected.
- With 100,000 documents, 5,000 of them under review, the list took about 0.1 s and a stage filter
  about 0.5 s in a cloud session (indicative only). If backlogs grow far beyond that, store the
  stage.
- A file still being decoded has no document yet, so it shows on the Upload page and not here.
