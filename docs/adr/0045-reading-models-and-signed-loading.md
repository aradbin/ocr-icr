# 0045. Read text with PP-OCRv6 small, from signed files, on ONNX Runtime 1.28

- **Status:** Accepted. Approved by the human on 2026-12-29: the loader (a security control), PP-OCRv6
  small, and MPL-2.0 (Eigen, unmodified) in shipped code.
- **Date:** 2026-12-29
- **Deciders:** human approver; agent
- **Related:** BUILD_PLAN §1 rules 2 and 4, §2.2, §5.3; `docs/plans/demo.md` items 1 to 3; ADRs 0010, 0017,
  0036, 0043; threat T10

## Context

The demo needs fields pre-filled by machine, with a person confirming every value. That takes a way to load
models safely, a runtime, a model that reads English on a server without a GPU, and recognizers behind the
interface of ADR 0036.

## Options

**Model:** PP-OCRv6 small (21 MB) and medium (77 MB), both Apache-2.0 and published as ONNX, against the
Tesseract 5.3.4 baseline (ADR 0017).

**Runtime:** ONNX Runtime is fixed by BUILD_PLAN §2.2; the version is not.

| Version | Telemetry on Linux | Notes |
|---|---|---|
| 1.32.0 (latest) | Microsoft's client is in the library and **on by default** (`Privacy.md` in the package) | Can be switched off with an environment variable |
| 1.29.0 | Same | |
| **1.28.0** | None found: no endpoint, switch or HTTP client in its libraries | No entry in OSV on 2026-12-29 |
| Own build with `--no_telemetry` | None | A C++ build to maintain |

## Evidence

60 synthetic forms (seed 44), each in three scan qualities: 6,120 fields. The three sets hold the same
values, so they are not independent. Share of fields read exactly right, after normalization:

| Field type (fields per set) | Set | Tesseract | **small** | medium |
|---|---|---|---|---|
| Text lines (600) | clean | 33.7% | 70.5% | **76.0%** |
| | typical | 27.3% | 70.8% | **75.7%** |
| | harsh | 12.3% | 67.8% | **70.5%** |
| Character boxes (480) | clean | 17.9% | **92.9%** | 89.2% |
| | typical | 16.0% | **92.5%** | 90.0% |
| | harsh | 10.2% | **86.0%** | 82.5% |
| Dates (240) | clean | 7.5% | **94.2%** | 87.5% |
| | typical | 7.1% | **94.2%** | 89.2% |
| | harsh | 5.4% | **94.6%** | 88.8% |
| **All critical fields** (660) | clean | 26.4% | **92.9%** | 88.6% |
| | typical | 24.1% | **92.9%** | 89.5% |
| | harsh | 11.5% | **89.5%** | 85.5% |

Checkboxes (300) read right in 97.0% and radio groups (120) in 98.3% of cases in every set; the model plays no
part in them. The 95% intervals are in the harness reports; for small on typical critical fields it is 90.6% to
94.7%.

Critical fields, all three sets together (180 each):

| Field | small | medium | | Field | small | medium |
|---|---|---|---|---|---|---|
| nid_number | 161 | 148 | | nominee_name | 149 | 142 |
| nominee_nid_number | 156 | 138 | | nominee_relationship | 163 | 166 |
| date_of_birth | 173 | 167 | | nominee_share_percent | 174 | 171 |
| nominee_date_of_birth | 159 | 146 | | initial_deposit | 164 | 160 |
| mobile_number | 172 | 161 | | account_number | 169 | 164 |
| account_type | 177 | 177 | | | | |

Time to read one form (34 fields), median of 10 typical forms in a cloud session, indicative only:

| CPU threads | small | medium |
|---|---|---|
| 1 | 0.67 s | 2.37 s |
| 2 | 0.40 s | 1.63 s |
| 4 | 0.28 s | 0.94 s |

What the numbers do not show:

- **They are not handwriting accuracy.** The writing is drawn with handwriting fonts.
- **The reading rules were chosen on the first 20 to 30 of these forms,** so the figures lean optimistic.
- **The makers' own English handwriting test favours medium:** 67.8% against 61.1%
  ([model card](https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec_onnx), accessed 2026-12-29).
- **Tesseract ran with its own page alignment** (ADR 0017), which fails on harsh scans; part of its gap there is
  alignment, not reading.
- **Addresses read poorly** with both: 53 of 360 right with small and 127 of 360 with medium.
- **Neither model knows Bangla.** Their character lists have no Bengali letters.

## Decision

1. **Model: PP-OCRv6 small.** It is better on critical fields, 3.5 times faster and a quarter of the size. The
   model is a setting, so medium can replace it without new code. The comparison is repeated on collected forms.
2. **Runtime: ONNX Runtime 1.28.0, held below 1.29.** A test fails if the installed library contains the
   telemetry client, and Dependabot ignores later versions. Its binary contains Eigen (MPL-2.0), unmodified.
3. **Loading (`ocricr.ml`).** A model is a directory `<model id>/<version>/` with a manifest, its Ed25519
   signature, the ONNX file and its character list.
   - The signature is checked over the raw manifest before anything is parsed. It covers a fixed prefix, so a
     signature made for another purpose does not count.
   - Each file is read once, its size and SHA-256 are checked, and the model runs from those bytes.
   - The manifest must name the configured model and version, so an older signed model can't be put in its place.
   - Only ONNX is accepted, never pickle. Weights stored in other files and symbolic links are refused.
   - Trusted public keys may not lie inside the models directory.
   - If any check fails, the worker does not start. Without model settings, people key all text as before.
4. **Recognizers.**
   - `TextRecognizer` reads text lines, character boxes and dates. It removes the printed form first and lets
     only characters through that the field accepts. Boxes are read as one row, then matched to their boxes.
   - `MarkRecognizer` reads checkboxes and radio groups from ink, with the thresholds of ADR 0017.
   - Empty fields give no value. Fields that may hold Bangla are not read.
   - Confidences are not calibrated. Nothing is auto-accepted.
5. **`tools/modelkit`** downloads a model at a pinned revision and hash, packages it and signs it. It is never
   shipped.

## Consequences

- Security fixes in ONNX Runtime 1.29 and later do not reach us. Known ones concern hostile models, and we run
  only signed ones. If a fix matters, we build ONNX Runtime ourselves without telemetry.
- The release signing key and who holds it follow ADR 0010 and are still to be set up. Demos use a key made with
  `modelkit keygen`.
- Revisit the model when collected handwriting exists, and for long lines such as addresses.
