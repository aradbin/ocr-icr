# 0035. Page quality checks and preprocessing

- **Status:** Accepted. Thresholds are provisional until recalibrated on real scans in 1b.
- **Date:** 2026-11-26
- **Deciders:** human (Phase 1 plan approval, §5.5; capture standard in BUILD_PLAN §2.4); agent
- **Related:** BUILD_PLAN §2.4, §4.4, §6.2, §10; ADRs 0022, 0034

## Context

Every decoded page must be measured before identification and registration. Some pages violate the
capture standard and must not be processed. Blank duplex backs must be dropped without being lost.
Every result must be visible to supervisors. Identification and registration also need a cleaned-up
page, but operators must always see the original pixels.

## Options

- **Measurement library.** OpenCV and scikit-image would offer ready-made filters. The plan defers
  that library choice to registration (step 8, ADR 0024), and the PyPI OpenCV wheels carry
  LGPL/FFmpeg. The measurements needed here are simple array arithmetic, so they are written with
  NumPy and Pillow (already approved), at a fixed working resolution for speed.
- **Skew.** Hough lines versus **projection profiles**. The profile method has no dependencies and
  uses the printed rules and text lines of forms directly.
- **Blur.** Variance of the Laplacian over the whole page (diluted by whitespace) versus **the
  strongest Laplacian responses relative to the ink contrast**.
- **Preprocessing.** Global contrast stretch versus **local background flattening**. Global
  stretching can't remove uneven lighting from ADF scanners. Binarization is out: it destroys faint
  handwriting.

## Decision

**QA (`pipeline.qa`)** measures each page and stores the results on the page:
- resolution;
- bit depth;
- ink ratio inside a 3 mm margin, on a 100 DPI working image;
- skew, by projection profile: coarse search over ±15° in 0.5° steps, then 0.05° steps;
- blur score at 150 DPI;
- ink along the edges.

**Outcomes:**
- **Rejected**, with a reason, only for capture-standard violations (BUILD_PLAN §2.4):
  `bitonal_scan` (1-bit scans, including CCITT PDFs) and `resolution_too_low` (below 200 DPI).
- **Blank:** ink ratio below 0.0015. The page is kept, and not processed further.
- **Checked**, possibly with warnings:
  - `resolution_low` (200 to 299 DPI) and `resolution_unknown`;
  - `skewed` (over 5°; registration corrects it anyway);
  - `blurred` (score under 0.2);
  - `content_at_edge` (ink along over 30% of an edge).

  Warnings never stop a page, because a person can still read it.

**Preprocessing (`pipeline.preprocess`)** stores the normalized grayscale page, then queues
`pipeline.identify`. The normalization:
1. Estimates paper brightness per ~8 mm block (95th percentile).
2. Takes the brightest of each block's 3×3 neighbourhood, so a block full of ink borrows its
   neighbours' paper.
3. Divides that out, and stretches between the 0.5 and 99.5 percentiles.

There is no binarization. **Crops for operators always come from the original page**, so
preprocessing can never hide ink.

**Page status:**
- `decoded → checked → preprocessed`, then on to identification;
- or `rejected` or `blank` (properties of the scan);
- or `failed` (dead-lettered, with the job's reason).

The application role may update only the status, measurement and normalized-image columns of a page
(migration 0006).

## Evidence (tests, synthetic scans with known damage from `synthgen`)

- **Skew:** within ±0.15° of the applied rotation over 8 random scans, up to about 8°. Locally the
  largest error was 0.055°.
- **Blur score:**
  - about 0.38 for a sharp scan, then 0.35, 0.26, 0.17, 0.12 and 0.07 for Gaussian blur of 0.5, 1,
    1.5, 2 and 3 px;
  - between 0.37 and 0.41 for a sharp page scanned at 200, 300 or 400 DPI.

  The 0.2 threshold flags blur of about 1.3 px or more.
- **Blank pages:** blank backs are recognized in clean, typical and harsh scan profiles (noise,
  streaks, specks, uneven light). An empty printed form is not blank (ink ratio 0.047).
- **Normalization:** with a 45% lighting drop across the page, the paper difference between the left
  and right edges falls from over 80 grey levels to under 10. Strokes stay dark, and the output keeps
  more than 32 grey levels.
- **End to end:**
  - a duplex TIFF gives one preprocessed page (with an identify job) and one blank back;
  - a CCITT PDF and a 150 DPI scan are rejected with their reasons;
  - a 250 DPI scan passes with a warning;
  - repeated deliveries change nothing;
  - a dead-lettered page ends `failed`.
- **Speed** (cloud container, indicative only): QA about 0.11 s and normalization about 0.21 s per
  A4 page at 300 DPI.

## Consequences

- **"Expected corner marks missing"** (plan §5.5) needs the form's anchors, so it moves to
  registration (step 8). So does the cross-check of metadata DPI against the scale registration
  finds.
- **Recalibration in 1b:** thresholds are constants in `QaThresholds` and are recalibrated on real
  scans in 1b. Threshold changes later go through maker-checker (BUILD_PLAN §5.2).
- **Rejected or blank pages inside a document:** what this means for the document is decided by page
  assembly (step 7). Supervisors see rejected pages with their reasons in the exception queue
  (step 16).

## Addendum: accepting black-and-white scans as a setting (2026-12-29)

**Context:** the project owner's own test form existed only as a 1-bit scan, and banks often scan that way.

**Decision (human, 2026-12-29):** `pipeline.accept_bitonal_scans`, off by default and on in the demo kit. With
it, a 1-bit page passes with the warning `bitonal_scan`; every other rule still holds. Its values are read as usual
and offered in review, and the Upload page says that more of them may be wrong. BUILD_PLAN 2.4 is updated.

**Evidence:** 60 synthetic demo forms (2,040 fields, typical scans, seed 11), read by PP-OCRv6 small in greyscale
and after conversion to 1 bit at three cut-offs. Fields read right:

| Fields | Greyscale | Cut-off 90 | Cut-off 128 | Otsu's cut-off |
|---|---|---|---|---|
| Critical (660) | 88.0% | 77.3% | 66.8% | 58.5% |
| Character boxes (480) | 91.7% | 77.9% | 43.8% | 36.2% |
| Dates (240) | 87.5% | 79.2% | 85.4% | 76.2% |
| Text lines (600) | 66.8% | 62.2% | 62.3% | 58.7% |
| Checkboxes (300) | 97.0% | 96.0% | 96.3% | 88.7% |

The writing is drawn with fonts and the scans are simulated, so these are not accuracy claims. No real 1-bit scan
was measured.

**Consequences:** banks are still asked for greyscale. Before a bank turns the setting on for real work, measure it
on that bank's scans.
