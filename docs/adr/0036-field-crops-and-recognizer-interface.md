# 0036. Field crops and the Recognizer interface

- **Status:** Accepted. The presence threshold (0.01, from the ADR 0017 prototype) is unchanged and
  provisional until calibrated on real scans in 1b.
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.7); agent
- **Related:** BUILD_PLAN §4.1 (traceability), §4.2 item 2 (Recognizer plugin interface); Phase 1
  plan §4.3, §5.7, §7, §8 and step 8; ADRs 0002, 0017, 0018, 0021, 0024

## Context

After registration (ADR 0024), every field of a document must be cut out for the people who key
it and for the recognizers that later read it:

- Operators should see straight crops of the same size for every document, ready before they ask
  (the next field within 300 ms, plan §10).
- Each crop must be traceable to its place on the page (`FieldLocation`).
- Crops hold personal data, so they are stored like any other personal data.

Phase 1 reads only one thing by machine: whether a photo or signature is present. It must do that
through the same interface that Phase 2's models will use, so that interface is designed now.

## Decision

### Crops (`pipeline.cropping`, stage `pipeline.crop`)

- **Geometry:** each field's region plus a **2 mm margin** is warped into the template frame:
  - at 300 DPI for text, date, checkbox and radio fields;
  - for photos and signatures, at the scan's own resolution when that is higher.
- **Pixels:** operator crops come from the original page pixels, colour kept. The recognizer gets the
  normalized grey page and the blank template at the same geometry.
- **Local refinement**, at most **±0.4 mm**:
  - It lays the scan's dark pixels over the template's printed lines, only in a band from 1 mm inside
    to 1.5 mm outside the field's border. Handwriting inside the field never steers it (ADR 0018).
  - A shift is applied only if it darkens those lines by at least 2% more than no shift, so flat or
    empty bands leave the crop where registration put it.
- **`FieldLocation`:** the crop's four corners in page pixels, clockwise from the top-left, plus the
  shift applied. A field whose region falls partly outside the scanned page is flagged
  `outside_scan` (the case ADR 0024 hands to cropping). It is still cropped, with white fill, for
  the operator.
- **Storage:**
  - Crops are encrypted objects (`documents/<id>/fields/<name>.png`, ADR 0021).
  - Table `pipeline_field_crops` (migration 0009) has one row per field with key, resolution,
    margin, quad, shift, `outside_scan` and the recognizer's output. It has forced row-level
    security and is write-once: `SELECT, INSERT` only.
  - The candidates are sealed with `ValueCipher`. Only the recognizer's name, version, whether it is
    calibrated and the top confidence are plain, for routing queries.
- **Stage:** the crop and the state change are idempotent.
  - The stage crops only fields not cropped yet.
  - Inserts ignore rows that already exist.
  - Objects already stored are kept: crops are deterministic.
  - In one transaction it then records a `StageRun` and moves the document `classified → extracted`.
  - A dead letter moves the document to `failed` with the job's reason. Review tasks
    (`review.open`) follow in step 13.

### The `Recognizer` interface (`ocricr.recognition`)

- **Input:** a `FieldImage`, which carries the field's definition (type, charset and script are the
  hints), the grey crop, the template at the same geometry, the resolution and the margin. It has
  no document IDs, no other fields, nothing outside the crop.
- **Output:** a `Recognition`:
  - 1–5 candidates, highest confidence first;
  - the component (name and exact version, recorded with the result);
  - whether confidences are **calibrated** (routing trusts only calibrated ones);
  - small numeric `signals` for diagnostics, never values.
- **Plugin rules:**
  - `supports(field)` says which fields it reads, and `recognize` refuses any other with
    `UnsupportedFieldError`;
  - recognizers are deterministic, never modify their input and never log;
  - `Recognizers` picks the first installed recognizer that supports a field;
  - `default_recognizers()` is the set shipped in a release.
- **Contract tests:** every shipped recognizer passes `test_recognizer_contract.py`, which covers
  well-formed results, determinism, untouched input, refusal of unsupported fields, and blank
  versus written answers. The suite fails if a recognizer ships without being listed.
- **First plugin, presence (`presence.ink_ratio` 1.0.0):**
  - ink is where the scan is more than 60 grey levels darker than the template, whose lines are
    thickened by one pixel;
  - the region is inset by 1.5 mm, and the field is `present` above 1% ink;
  - the confidence is the distance from the threshold mapped to 0.5–0.99 and is **not calibrated**,
    so an operator confirms every photo and signature field with one key (plan §5.7).

## Evidence

`scripts/spikes/field_crops.py 40 {typical,harsh}`: 40 filled synthetic documents per profile,
using synthgen's default edge cases (stamps over fields, writing outside boxes, scribbles). Half
the photos and signatures were left out. Errors are the largest distance of a field region's
corners from synthgen's ground truth. Run in a cloud session.

| Field type | Crops per profile | After registration (median / max) | After refinement | Registration 0.36 mm off → refined (max) |
|---|---|---|---|---|
| char boxes | 320 | 0.01 / 0.03 mm | 0.01 / 0.03 mm | 0.07 mm |
| text line | 400 | 0.01 / 0.03 mm | 0.01 / 0.03 mm | 0.08 mm |
| date | 160 | 0.01 / 0.03 mm | 0.01 / 0.03 mm | 0.07 mm |
| checkbox | 200 | 0.01 / 0.02 mm | 0.01 / 0.07 mm | 0.08 mm |
| radio group | 80 | 0.01 / 0.03 mm | 0.09 / 0.11 mm | 0.13 mm |
| photo | 80 | 0.01 / 0.04 mm | 0.01 / 0.04 mm | 0.08 mm |
| signature | 120 | 0.01 / 0.03 mm | 0.01 / 0.03 mm | 0.08 mm |

- **Refinement:**
  - it brings a deliberate 0.36 mm misregistration back to at most 0.13 mm for every field type in
    both profiles;
  - it doesn't move well-registered crops by more than 0.11 mm. Radio groups move most, because the
    band holds several small tick boxes.
- **Presence:**
  - 199 of 200 fields were read correctly in each profile;
  - on clean fields, the lowest present ink ratio was 0.0137 and the highest absent one 0.0008;
  - the one error is a stamp pressed over an empty signature box (0.071), which reads as present.

## Consequences

- No new dependency: NumPy and Pillow, as in ADR 0024.
- Operators get pre-generated crops that are ready before they are asked for. Each crop costs one
  encrypted object: the demo AOF has 34 fields, about 1.9 MB of colour PNGs per document.
- **Known limits, all handled by people:**
  - A stamp over an empty photo or signature box reads as present. The operator confirms every
    presence field.
  - The 0.01 threshold has less room on the side of faint signatures (0.0137) than on the side of
    empty boxes (0.0008). Recalibrating it on real scans in 1b may lower it. Threshold changes need
    human approval.
  - `outside_scan` fields are flagged but not routed yet. Review (step 13) shows the flag with the
    crop.
- Phase 2's text and checkbox models plug in by implementing `Recognizer` and passing the contract
  suite. Until then text, date, checkbox and radio fields have crops but no candidates, which
  routes them all to people.
- Documents stop at `extracted` until review tasks exist (step 13).

## Addendum (2026-12-29): the operator's picture shows corrections above the box

People correct a value by crossing out a character and writing the right one above the box, over the
printed label. The 2 mm margin cut that off, so an operator could confirm a wrong value without any
sign that a correction existed. On the demo form, 300 simulated corrections reached 5.2 to 6.1 mm above
the box.

- **Headroom:** for text line, character box and date fields, the operator's picture reaches up to **8 mm**
  above the region instead of 2 mm. Photo, signature, checkbox and radio fields are unchanged.
- **It stops at the next field up**, so the picture never includes more of another field's region than the
  2 mm margin already did (threat T24). The height comes from the Form Definition's regions, so no form
  is special.
- **The recognizer's input is unchanged**, pixel for pixel, and so are its readings and the thresholds. A
  model therefore doesn't see corrections above the box; the person confirming the value does.
- **`FieldLocation`, margin and shift** still describe the region plus 2 mm. The component version
  `pipeline.cropping` 1.1.0 marks documents cropped with headroom. Crops are write-once, so documents
  cropped earlier keep their old pictures.
- **Not covered:** corrections below or beside the box, or above the next field up. The operator can
  report a wrong crop (`Alt+W`) when a value is crossed out and no correction is visible.

## Addendum (2026-12-29): space on every side, and in the labeling tool

This replaces the headroom rule above. For text line, character box and date fields, the operator's
picture reaches up to **8 mm** on every side (`cropping.picture_reach`), never less than the 2 mm margin:

- **Above:** up to the next field up, as before.
- **Below:** up to where the next field's own picture starts. The space between two rows belongs to the
  lower field, because people write corrections over its label. More of it in the upper field's picture
  would suggest that a correction there is theirs. (The 2 mm margin can still show the top of one.)
- **Beside:** up to half way to the next field, so that a correction there isn't offered to two people.

No picture enters another field's region more than the 2 mm margin already did (threat T24). The
recognizer's input, `FieldLocation`, margin and shift stay as they were. The component version is
`pipeline.cropping` 1.2.0.

**Labeling tool** (ADR 0007): `labeling export` uses the same rule, with its own 3 mm as the least margin.
It cut off the same corrections, so the golden set would have recorded wrong values as the truth.
Its pictures aren't straightened, so on a tilted scan whatever lies outside the rule's area is left white.

**Not covered:** a correction below a box when another written field follows closely, as in most rows of
the demo form. It appears in the lower field's picture instead. Telling whose it is needs the whole page, so the
operator would have to see more than the field they key. That is a change to T24 and needs human approval.
