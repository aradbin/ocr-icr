# 0017. Performance regression check and the Phase 0 OCR baseline

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.6, §4.10); agent
- **Related:** BUILD_PLAN §1 rule 2, §6; ADRs 0011, 0016

## Context

BUILD_PLAN §6.2 asks for a performance suite that runs in CI and fails on a regression of more than
10%. Shared CI runners vary by much more than 10% between machines, so comparing against a stored
baseline would be flaky. The Phase 0 plan also asks for a first off-the-shelf OCR baseline on
synthetic data, to exercise the whole evaluation path. It is not the Phase 2 model choice.

## Decision: performance check

- `tools/perfbench`: a registry of benchmarks (setup, untimed; run, timed with warm-up and repeats)
  producing `perf.json` (median, p95 and min per benchmark, peak RSS).
- **Same machine, alternating:** on every pull request CI checks out the base branch in a separate
  worktree and runs the suite on base, change, base, change. For each side it takes the
  **lowest median** over the two runs, because interference only ever makes runs slower.
- **Regression:** more than 10% slower **and** more than 2 ms slower. The absolute floor stops tiny
  benchmarks from failing on noise. The job fails on a regression, and the table goes to the job
  summary.
- If the base branch has no suite yet, the job records the change's numbers and passes.
- Phase 0 benchmarks cover the code that exists: result parsing, Form Definition loading, PII-safe
  logging, template rendering, synthetic generation, and report building. Phase 1 adds one benchmark per
  pipeline stage. Absolute budgets (BUILD_PLAN §6.1) are measured on the reference hardware, not in CI.

**First finding:** building a report for 200 documents took 10.5 s, almost all of it in grapheme
segmentation (pure Python), repeated for every breakdown. An ASCII fast path, property-tested to
equal full segmentation, plus caching brought it to 1.4 s.

## Decision: OCR baseline

**Tesseract 5.3.4** (Apache-2.0), run as a local subprocess with no network access, inside
`evalharness system --name tesseract`:

1. Page matching by thumbnail correlation (handles blank backs and swapped pages).
2. Per-field local alignment within ±2 mm of the template position, followed by **form drop-out**:
   the dilated blank template is subtracted, so box lines don't reach the recognizer or the tick
   detector.
3. Tesseract in single-line mode, with a character whitelist per charset, for text, boxed and date
   fields. Ink ratio decides checkboxes, radio groups, signatures and photos.
4. Baseline-only normalizers named in the Form Definition (uppercase, digits only, dates to ISO).
5. Auto-accept at Tesseract confidence ≥ 0.95. That confidence is uncalibrated, which the report
   shows.

Without local alignment, box-line residue made 6–11% of empty checkboxes look ticked (62%
checkbox accuracy); with it, checkboxes, radio groups, signatures and photos read at 100% on clean
synthetic scans. Handwritten text stays poor (about 20–30% field accuracy), which is the expected
result for a printed-text engine and the problem Phase 2 has to solve.

## Consequences

- CI gains a performance job of a few minutes per pull request.
- The Tesseract path needs `tesseract-ocr` installed (CI installs it with apt; its tests are skipped
  where it is missing).
- Local alignment and drop-out in this baseline are prototypes for Phase 1 registration and
  preprocessing. They don't handle large skew; that is Phase 1's job.
