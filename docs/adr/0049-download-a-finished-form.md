# ADR 0049: A supervisor can download one finished form

Date: 2026-12-30. Status: accepted. Decider: the project owner, on 2026-12-30 ("Supervisors, always
recorded"). Adds to ADR 0032 (export) and ADR 0030 (document mode).

## Context

Finished values left the app only through destinations and the pull API, both approved by two people.
Someone who needs one customer's form had no way to get it, and could not see how each value was decided
or what happened to the form. The approved screen design has a finished form page with a download and a
history.

## Options

1. **No download.** Safest, but people would copy values by hand or take photos of the screen, unrecorded.
2. **Two people for each download,** like a bulk export. Too heavy for a single form.
3. **One form at a time, by supervisors, after a recent sign-in, always recorded.** Chosen.

## Decision

1. **Who:** `POST /supervision/documents/{id}/download` needs `document.view` (supervisors only) and a sign-in
   within the re-authentication window (5 minutes by default), like approving a change (ADR 0026).
2. **What:** one document that is `verified` or `exported`; anything else is 409 `document_not_finished`. The
   file holds every value in full, unmasked:
   - `csv`: every field in form order, in the `excel` dialect (Bangla reads right, no formula injection);
   - `json`: the canonical `DocumentResult`, as destinations get it, with every keyed value and who keyed it.
3. **Recorded first:** in the transaction that builds the file, a row in `export_downloads` (who, when, format,
   SHA-256, size) and the audit event `export.document_downloaded`. If either fails, nothing is sent. The
   application can add receipts, never change or delete them.
4. **Not a delivery:** the document's state doesn't change, and required destinations still have to get it.
5. **Many forms** still go through bulk export, approved by a second person. There is no "download all".
6. **History:** `GET /supervision/documents/{id}/history` (`document.view`) lists what happened and when, with
   every download and who took it. It holds no values, and doesn't name who keyed what.
7. **How each value was decided** (`one` person, two who `agreed`, or `settled`) and whether the computer had
   read it right are part of the document view. Values there stay masked as before.

## Evidence

- `backend/tests/db/test_downloads.py`: every other role gets 403; an old sign-in gets 401; an unfinished form
  409; another tenant 404; none of these leaves a receipt. The file matches the final values and its receipt;
  receipts can't be changed; history and decisions after a disagreement.
- `frontend/src/supervision/Supervision.test.tsx`: the download, the sign-in link, the history, and no button on
  an unfinished form. A real download in Chromium with the production Content Security Policy.

## Consequences

- **A file on a supervisor's computer is outside our control.** We know who took it and its SHA-256, not where it
  goes next. The bank's rules for personal data on workstations apply (T25).
- A supervisor could take many forms one by one. Each is recorded, and the request rate limit applies, but
  nothing stops or reports it yet: alerts on unusual volumes are still to be built (T25).
- A bank that wants no downloads needs a setting, which is not built.
