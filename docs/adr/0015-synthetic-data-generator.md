# 0015. Synthetic data generator: design and ground-truth conventions

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.5); agent
- **Related:** BUILD_PLAN §4.4, §8, §10; Phase 0 plan §4.4–4.5; ADRs 0006, 0014

## Context

Phase 0 needs synthetic filled forms with exact ground truth to build and test the pipeline and the
evaluation harness before real forms are available, and to stress-test the edge cases of
BUILD_PLAN §4.4. Synthetic results are never used for accuracy claims.

## Options considered

1. **Augraphy** (MIT) for document degradation. Rich effects, but it pulls in OpenCV (not yet
   reviewed, see ADR 0014), numba and scikit-learn, and its geometric effects don't report the
   transform applied, so ground-truth locations would be lost.
2. **Own generator on Pillow and NumPy.** Fewer effects, but every geometric change is a known 3×3
   matrix, so ground truth stays exact.
3. **Learned handwriting synthesis** (diffusion/GAN models). More realistic handwriting, but needs model
   and license research and a GPU. Can be added later as another renderer behind the same interface.

## Decision

Option 2 now; option 3 stays open.

**Pipeline per item:** values from generic generators (configured per form in `synth.yaml`) → a
synthetic writer's style → edge cases → rendering on the template → scanner simulation → files,
ground truth (`DocumentResult`), `meta.json`, and a `DatasetManifest` entry.

**Ground-truth conventions** (the evaluation harness relies on these):

| Situation | Truth value |
|---|---|
| Field as written | `value` = what is on paper (e.g. `Mirpur`, `17122025`); `normalized` = canonical export value (`MIRPUR`, `2025-12-17`) |
| Character overwritten, or crossed out with the correction written above | the corrected value |
| Wrong word crossed out on a text line | the value without the crossed-out word |
| Tick scribbled out | checkbox `false`; for a radio group, the option still properly ticked |
| Unticked checkbox | `false` (never empty) |
| Bangla written in an English field | the Bangla text (NFC); Phase 2 must route it to a human |
| Optional field left blank, or required field missing | `null` |
| Field on a missing page | `null`, with no location |
| Writing outside the box, stamp over the field | unchanged value; listed in `meta.json` |

**Pages:** form pages have `role: form_page`, a `form_page` number and the true homography from
template millimetres to scan pixels. Blank duplex backs (`role: blank`, `is_blank: true`) and
attachments (`role: attachment`) have no alignment. `source_index` follows scan order, including
swapped and missing pages.

**Scanner simulation profiles:** `none` (identity, used by pixel-exact tests), `clean`, `typical`
(default), `harsh`.
- **Resolution:** one per document: mostly 300 DPI, some 200 and 400; `harsh` includes 150 to
  exercise rejection below 200.
- **Geometry:** skew, shift, scale, keystone.
- **Image damage:** paper tone, uneven light, blur, noise, ADF streaks and specks.
- **JPEG:** quality varies by profile (`harsh` goes below the capture standard's minimum of 90, to
  exercise image-QA rejection). When a profile compresses, the page file **is** the JPEG a scanner
  would deliver; otherwise it is a PNG.

**Edge cases:** injected at rates in `synth.yaml` (`edge_cases`), defaulting to modest real-world
rates; `--no-edge-cases` turns them off. Every injected case is recorded per field or per document
in `meta.json` for per-edge-case reporting (BUILD_PLAN §8).

**Not yet covered:** mixed form versions in one batch (needs a second version of the demo form),
colour scans, learned handwriting, stapled multi-page attachments.

## Consequences

- Determinism: a seed fully determines the output, byte for byte, so datasets can be regenerated
  instead of stored.
- Cost in this cloud session: about 2 s and 3 MB per two-page item with the `typical` profile.
  Datasets of thousands of items should be generated on a developer machine or in CI artifacts, not
  committed.
- Tests check that truth homographies locate the registration marks within 3 px in damaged scans,
  and that ink appears in exactly the fields the truth marks as filled.
