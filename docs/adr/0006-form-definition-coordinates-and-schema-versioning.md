# 0006. Form Definition coordinates, schema design and versioning

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, which proposed millimetre coordinates); agent
- **Related:** BUILD_PLAN §2.5, §2.7, §3, §4.2, §4.3; Phase 0 plan §4.3; ADR 0012

## Context

Phase 0 needs draft versions of the three data contracts the rest of the platform is built on: the
Form Definition, the canonical document result and the dataset manifest. The synthetic generator and
evaluation harness (next steps) read and write them. The open design point in the plan was the
coordinate system for field regions.

## Options: coordinates

1. **Pixels of the reference template image** at a fixed DPI. Simple, but ties every Form Definition
   to one rendering; re-rendering the template at another DPI or replacing the scan of a blank form
   silently invalidates all regions.
2. **Normalized fractions (0–1) of page width and height.** DPI-independent, but not meaningful to a
   person measuring a printed form, and aspect-ratio errors are easy to miss.
3. **Millimetres on the physical page**, origin at the top-left of the template page, y down.
   DPI-independent, matches how forms are designed and printed (A4 is 210×297 mm), and a person can
   check a region with a ruler. Conversion is one multiplication (`px = mm × dpi / 25.4`).

## Decision: coordinates

Option 3. All regions (fields, char boxes, radio option boxes, anchors) are axis-aligned rectangles in
millimetres in the template page frame. Registration (Phase 1) estimates a homography from template
millimetres to scan pixels for each page and records it in the result (`Alignment.homography`). Field
locations in results are stored as quadrilaterals in page-image pixels, so every value stays
traceable to an exact image region (BUILD_PLAN §4.1).

## Decision: schema design

- **Pydantic v2 models are the source of truth**; JSON Schemas are generated into `docs/schemas/`
  and CI fails if they are stale.
- **Closed and immutable:** unknown keys are errors (a typo never silently disables a rule) and
  models are frozen.
- **Validation inside the model**, so invalid Form Definitions can't be published: unique field
  names, regions inside their page, char boxes and radio boxes inside their field, script and charset
  consistent with field type, signatures and photos classified as biometric, cross-field rules
  pointing at real fields, at least one identification hint.
- **Field types (v0.1):** `char_boxes`, `text_line`, `checkbox`, `radio_group`, `date`, `signature`,
  `photo`. Tables are not in v0.1; they will be added as a new variant (an additive, minor change).
- **Configuration over code:** accuracy targets per criticality and the QA sampling rate live in the
  Form Definition, with optional per-field overrides. The values in examples are BUILD_PLAN §2.6's
  provisional targets, still to be confirmed with the pilot bank.
- **PII classification per field** (`none`, `personal`, `contact`, `government_id`, `financial`,
  `biometric`) drives masking, retention and export rules later.
- **Lifecycles as data:** allowed document and field state transitions are tables in
  `lifecycle.py`; results are rejected if their history breaks them. Additions to BUILD_PLAN §2.5:
  `preprocessed → in_review` (unknown form type goes to human classification) and
  `in_review → classified` (after a human classifies it); fields may start in `needs_review`
  (Phase 1 has no recognition); `auto_accepted → needs_review` (QA sample or cross-field failure);
  `reviewed → needs_review` (double-verification disagreement).
- **Results carry values (PII):** they are data, stored encrypted and audited, never logged.
  Validation errors from Pydantic include input values, so they must never be logged or returned to
  API clients verbatim; the logger already drops exception messages (ADR 0012), and the Phase 1 API
  must strip input values from validation errors.
- **Unicode:** all text values and labels are NFC-normalized on input (BUILD_PLAN §4.3).
- **YAML** is parsed with the safe loader only, with a 1 MB size limit.
- **Dataset manifests** reject a writer/branch group that appears in two splits, require a generator
  description for synthetic sets and a labeling-guide version for real ones, and hold only opaque IDs.

## Decision: versioning

- Every document declares `schema_version` (semver). This build reads `0.1.x`; anything else is
  rejected with a clear error.
- 0.x is a draft line and may change incompatibly until Phase 1 freezes it as 1.0.0. From 1.0.0,
  changes within a major version are backward compatible (BUILD_PLAN §2.7), and old documents are
  read by migrating them in code, never by editing stored data.
- Compatibility fixtures in `backend/tests/fixtures/schemas/v0.1/` must keep parsing; changes that
  break them need a new schema version.
- Form Definitions have their own content version (`version`, semver) separate from the schema version.

## Consequences

- The no-code designer (Phase 5) works naturally in millimetres over a rendered template.
- Every consumer must convert millimetres to pixels through the page's DPI or homography; helper
  functions come with the first consumer (synthetic generator).
- Rectangles only: skewed or curved field areas on the template itself are not expressible in v0.1;
  none are expected on fixed bank forms.
