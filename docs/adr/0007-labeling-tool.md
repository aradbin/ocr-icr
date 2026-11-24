# 0007. Labeling tool: a small offline crop-transcription tool of our own

- **Status:** Accepted
- **Date:** 2026-11-24
- **Deciders:** human (Phase 0 plan approval, §4.7); agent
- **Related:** Phase 0 plan §4.7, §4.9; data-handling procedure §6; threat model T80–T82;
  `docs/data/labeling-guide.md`

## Context

The golden set needs field-level transcriptions of real forms, done inside the controlled environment.
The requirements:
- annotators see **field crops only**
- **per-user audited access**
- **double annotation with adjudication**
- **fully offline**
- the labeling-guide markers (illegible, struck through …)

The task is typing text and ticking boxes, not drawing shapes.

## Options and evidence (checked 2026-11-24)

| Option | Licence | Fit |
|---|---|---|
| **Label Studio Community** | Apache-2.0 | HumanSignal's comparison puts role-based access and audit logs in the paid Enterprise edition ([comparison](https://docs.humansignal.com/guide/label_studio_compare)). Without them we can't meet "per-user audited access". Django stack; would need custom templates and a crop pre-processing step anyway. |
| **CVAT Community** | MIT core | Self-hosted, built for drawing boxes and polygons ([docs](https://docs.cvat.ai/docs/products/community/)); several services. Its docs don't clearly confirm activity logs in Community. Transcription is possible through attributes but clumsy, and whole images are shown unless crops are prepared separately. |
| **Own tool** | ours | About 600 lines: crop export with local alignment, a keyboard-first localhost page, append-only label and view logs, agreement, adjudication, and truth building into our schemas. The Phase 1 verification UI does the same job, so the effort carries over. |

## Decision

Build our own (`tools/labeling`):

- **Export:** one crop per field (template position, aligned locally ±2 mm, 3 mm context margin),
  opaque task IDs, assignment to annotators by opaque ID (names are rejected). Every test-split task
  and about 10% of the others are double-annotated.
- **Serve:** standard-library HTTP server bound to **127.0.0.1**. It rejects non-localhost Host headers
  (DNS rebinding) and POSTs without a custom header (cross-site requests). It serves only the
  annotator's assigned crops and loads no external resources. Labels and crop views go to append-only
  per-annotator JSONL files.
- **Agreement:** exact agreement per field type with exact intervals, and character disagreement rate.
  Spacing and note-type markers don't count as disagreements.
- **Adjudication:** a senior verifier sees both answers and records the final value.
- **Build:** ground truth (`DocumentResult`) per item, markers as edge-case tags in `meta.json`
  (illegible and bad crops are excluded from scoring by the harness), and a `DatasetManifest` with
  the labeling-guide version.

## Consequences

- Authentication is the controlled environment's job (named OS accounts, one session per annotator,
  localhost only). The tool records who did what but doesn't log people in. If annotators ever share a
  machine or a server, add authentication first.
- No pre-annotation by models, so labels are not biased toward a model's reading.
- Crop alignment is the Phase 0 local alignment (ADR 0017); on badly skewed scans annotators flag
  *bad crop*. Phase 1 registration will improve crops.
