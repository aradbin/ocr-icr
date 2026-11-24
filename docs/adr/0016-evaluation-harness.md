# 0016. Evaluation harness: metric definitions, intervals and privacy

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.6); agent
- **Related:** BUILD_PLAN §2.6, §3, §8; Phase 0 plan §4.6, §11; ADRs 0006, 0015

## Context

Every later decision (model choice, thresholds, go-live, promotion) is judged by the numbers this
harness produces, so its definitions must be exact, reproducible and impossible to read in a way
that flatters the system. It must also never leak document data, because it will run on the real
golden set inside the controlled environment.

## Decisions

**Inputs.** A dataset manifest (ADR 0006) with ground truth per item, a directory of predictions
(`<item_id>.json`, canonical `DocumentResult`), and the Form Definitions. Field types, criticality
and accuracy targets come from the Form Definition, never from the harness.

**The machine's answer for a field** is its `final` value if the system set one, otherwise its top
candidate. Candidates now carry an optional `normalized` value (additive change to result schema
0.1). If it is absent, the raw value is used.

**Metric definitions** (BUILD_PLAN §8):

| Metric | Definition |
|---|---|
| Field accuracy | Normalized machine value == normalized truth value (NFC strings, booleans, or both empty). A field with no prediction counts as wrong. |
| Automation | Share of fields whose routing decision is `auto_accept` |
| Auto-accepted accuracy | Field accuracy restricted to auto-accepted fields |
| STP | Share of documents with every field auto-accepted |
| CER / WER | Levenshtein distance over **grapheme clusters** (Unicode 15.1, `uniseg`) / words, summed over text-like fields (char boxes, text lines, dates), divided by total reference length |

**Every rate has an exact 95% Clopper-Pearson interval.** A target counts as **met only when the
interval's lower bound clears it**, `not_met` when the upper bound is below it, and
`insufficient_evidence` otherwise. This makes the sample size visible: 300 forms with zero errors on a
critical field do not prove 99.5%, about 740 do. Targets are checked per criticality level and per
field.

**Always broken down** by field type, criticality, individual field and edge-case tag (from
synthetic `meta.json`), plus STP per document-level edge case. Never only averages.

**Reference systems** (`oracle`, `null`, `noisy`) have known scores. The `noisy` system is
calibrated by construction, so tests check that the harness reproduces the expected values within
its own intervals.

**Privacy.** `report.json` and `summary.md` contain aggregates, item IDs and field names only. A test
checks that no truth or predicted value appears in a report. Synthetic reports carry a warning that
they are not accuracy claims.

**Reproducibility.** `--no-timestamp` gives byte-identical reports for identical inputs.

## Consequences

- Systems under test must emit canonical `DocumentResult` files. That's the pipeline's own output
  format, so no adapter is needed in production.
- Normalizers are applied by the system, not the harness. Until Phase 2's normalizer plugins exist,
  baselines take normalized values from the ground truth or report raw values.
- Step 10 adds calibration (ECE, reliability, risk-coverage), timings, an HTML report and a diff mode
  on top of the same records.

## Addendum (step 10): calibration, timings, HTML report, diff

- **Calibration:** ECE over 10 equal-width confidence bins (count-weighted |accuracy − mean
  confidence|), with a reliability curve. Computed for all fields and per criticality, over fields
  that have both a prediction and a confidence (the count is reported).
- **Risk-coverage:** accuracy of accepted fields as the confidence threshold falls, plus AURC.
  The **operating point** per criticality is the lowest threshold whose accepted fields meet the
  accuracy target **by the interval's lower bound**. It previews how Phase 2 derives thresholds from
  targets; on synthetic data it is illustrative only.
- **Timings:** from the predictions' `stages` records: p50/p95 per stage and per document, and pages
  per hour for one worker. They count against the budgets only when measured on the reference hardware.
- **HTML report:** one self-contained file with no external resources, so it opens offline in the
  bank. Aggregates only, light and dark themes, a table behind every chart.
- **Diff and regression rule** (for the Phase 4 promotion gate): a **regression** is a drop in
  accuracy or auto-accepted accuracy, for the critical level or a critical field, where the candidate's
  interval lies entirely below the base's. Smaller drops are reported as "lower, not significant".
  `evalharness diff` exits with code 1 on any regression.
