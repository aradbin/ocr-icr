# 0025. Form identification and page assembly

- **Status:** Accepted. Matching thresholds are provisional until checked on real scans in 1b.
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.6); agent
- **Related:** BUILD_PLAN §2.4 (QR code per form version), §4.4 (mixed versions, out-of-order and
  missing pages, attachments); ADRs 0006, 0034, 0035

## Context

Preprocessed pages must be identified as a page of a published Form Definition, or as something
else. Then the pages of an upload must be grouped into documents. A batch can hold several forms,
attachments (NID photocopies), blank backs, pages out of order, missing pages and mixed versions.
Anything the machine can't decide goes to a person with a reason.

## Options

**QR decoding** (checked 2026-11-26 on synthetic scans of the demo form: clean, typical and harsh
profiles at 150, 200 and 300 DPI, with random rotation):

| Option | License | Decoded | Time per page |
|---|---|---|---|
| **zxing-cpp 3.2.0** | Apache-2.0, self-contained wheel | 54/54 | about 9 ms |
| OpenCV `QRCodeDetector` (opencv-python-headless 5.1) | Apache-2.0, but the wheel bundles FFmpeg (LGPL) and OpenSSL 1.1 (ADR 0019) | 54/54 | about 123 ms |
| pyzbar | MIT wrapper around zbar (LGPL) | not tested: LGPL in shipped code | — |

(`scripts/spikes/qr_decoders.py`; OpenCV only in a throwaway environment.)

**Template matching:**
- **Thumbnail correlation:** the prototype from ADR 0017, tuned below.
- Feature matching (ORB and similar): it belongs to registration (step 8, ADR 0024), and is
  heavier than needed to tell form pages apart.

## Decision

**Identification (`pipeline.identify`), per preprocessed page:**
1. **QR code** (zxing-cpp). A payload equal to a published form's `qr_payload` names the form and
   version, and the page carrying the QR anchor. Template matching decides if several pages carry
   one.
2. **Template matching.** The page and every template page become 62 × 88 thumbnails: deskewed by
   the QA skew, box-resized and blurred by 1 pixel. They are correlated over ±2 thumbnail pixels of
   shift (about ±7 mm).
   - A best score of at least **0.4**, with a lead of at least **0.1** over the runner-up,
     identifies the page.
   - Below 0.4 the page is `unidentified`.
   - A closer race means `needs_classification`: two templates look alike, and a supervisor
     decides.

**Assembly (`pipeline.assemble`), per upload, once no page is in progress or waiting for a
supervisor.** The rules are in `ocricr.pipeline.assembly`:
- page 1 of a form starts a document;
- later pages join the nearest preceding document of the same form and version that lacks them, or
  the nearest following one;
- unidentified pages become attachments of the neighbouring document;
- an upload with no identified page becomes one document of unknown form;
- blank, rejected and failed pages join no document, and keep their own status and reason.

**Documents:**
- A complete document moves `received → preprocessed → classified`, with its form and version, and
  each form page gets a `pipeline.register` job (step 8).
- A document with a problem moves `received → preprocessed → in_review`, with a reason:
  `page_missing`, `page_duplicate` or `form_unknown`. Supervisors resolve these (step 16).

**Exactly-once assembly:** every transaction that settles a page first locks all pages of its upload
(in a fixed order), then checks whether any page is still in progress. So the last stage to finish
queues assembly once, and concurrent stages can't deadlock. Assembly itself is idempotent: pages that
already belong to a document are left alone.

**Form catalog:** `FormCatalog` is the interface. Until the registry with maker-checker publishing
exists (step 12), `DirectoryFormCatalog` loads `pipeline.forms_dir/*/form.yaml`. It verifies each
template image against the SHA-256 in its Form Definition, and refuses two definitions of the same
form version.

## Evidence (synthetic scans; all in tests)

- **Page 1** is identified by its QR code in every typical and harsh scan at 200 and 300 DPI. With
  the QR printed but scrambled (unreadable), template matching still identifies it.
- **Page 2** is identified by template matching in every one of those scans.
- **Thumbnail tuning.** The prototype's sharp, unshifted thumbnails failed on 6 of 20 harsh or
  low-resolution page-2 scans: thin rules no longer overlap after a few millimetres of scanner
  offset. With a 1-pixel blur and a ±2-pixel shift search:
  - form pages score 0.69 or more against their own template, leading the other page by 0.36 or
    more;
  - attachment pages score at most 0.19.

  Hence 0.4 and 0.1.
- **Attachments** (synthetic identity-card copies) are never taken for form pages.
- **Assembly rules:**
  - one complete document with an attachment and a blank back;
  - two documents in one file, and pages out of order;
  - a missing page, including one caused by a rejected page;
  - a duplicate page, mixed versions;
  - attachments before the form, an upload with no form at all, an upload with nothing usable;
  - waiting while a page is in progress or with a supervisor.
- **End to end** (PostgreSQL, worker): a TIFF of page 1, blank back, page 2 and attachment becomes
  one classified document, with register jobs for its two form pages. Missing pages and unknown
  forms go to review with their reasons. A repeated assembly changes nothing.
- **Speed** (cloud container, indicative only): about 20 ms per page. Loading the catalog takes
  about 1.2 s once per worker.

## Consequences

- **Assembly scope.** It works per upload. Assembling across the files of one batch (front pages and
  back pages scanned as separate files) needs a "batch complete" signal. It comes with the batch API
  (step 13), behind the same rules.
- **Title text.** `title_text` identification hints (Form Definition) need OCR; they are not used
  until recognition exists (Phase 2).
- **Similar versions.** Two form versions that differ only in small print can't be told apart by
  thumbnails. Without a QR code they end in `needs_classification`. That supports the
  recommendation to banks: a QR code per form version (BUILD_PLAN §2.4).

## Addendum (2026-12-29): alignment decides between look-alike pages

An 8-page bank form with a wide coloured binding strip on every page showed a gap. The strip dominates
the thumbnail, so pages 3, 5 and 7 (and 4 and 6) score alike, and handwriting narrows the lead further:
filled pages led by 0.08 to 0.12 where blank ones led by 0.12 to 0.18. Any page below 0.1 waited for a
supervisor.

- **Change:** without a clear lead, the page is registered (ADR 0024) against each template within the
  0.1 margin, four at most. It is identified only if exactly one registration is accepted and its line
  agreement leads by the same 0.1. Otherwise it is `needs_classification`, as before. Neither 0.4, 0.1
  nor the registration threshold changed.
- **Evidence** (simulated scans of filled pages): the right page agreed 0.96 or more in every tie, the
  similar ones 0.42 or less. All eight pages of the form are now identified in 24 of 24 scans.
- **Similar versions** still go to a person: both fit.
- **Cost:** 1 to 6 seconds for each template tried (cloud container, indicative), only for pages that
  would otherwise wait for a person.
- **Not solved:** a page almost covered by dark photos can score higher on another page by a clear
  lead. It then fails registration and goes to a person.
- `formsetup try` now fills the pages before scanning them; blank ones had hidden the problem.

## Addendum (2026-12-29): black and white pages unlike every thumbnail

A 1-bit scan loses the shading that dominates a thumbnail, and a smaller print shifts the rest. The
correlation of filled pages then fell below 0.4 (0.27 for a page of the demo form), so they counted as
attachments.

- **Change:** a page scanned with 1 bit per pixel whose best correlation is below 0.4 is registered
  against its four best templates. It is identified only if exactly one registration is accepted and
  leads by 0.1, as for look-alike pages. Greyscale pages, 0.4 and 0.1 are unchanged.
- **Evidence** (simulated, 8-page form printed at 94.5%): 16 of 16 pages identified at two 1-bit settings,
  10 of 16 before. Attachments and blank backs stay unidentified.
- **Cost:** four registrations, up to about 20 s in a cloud session, only for such pages.
