# Demo release: one-page plan

| | |
|---|---|
| **Status** | Direction approved by the human on 2026-12-29 (ADR 0043). This plan is approved when its pull request is merged. |
| **Goal** | A buyer sees a filled form go in, the fields arrive pre-filled, a person check them, and the result come out, on one server without internet. |
| **Data** | Synthetic only in the repository and cloud sessions. Collected forms (waves 0 and 1) only in the controlled environment. |

## Work

**A. Automatic reading (first part of Phase 2)**

1. Model loader: ONNX files opened only after the signed manifest and SHA-256 are verified (ADR 0010);
   a tampered model is refused by a test. ONNX Runtime added, licence recorded.
2. Benchmark on synthetic forms: PP-OCRv6 small and medium against the Tesseract baseline (ADR 0017), per
   field type, with time per form on CPU. ADR with the choice. Repeated on collected forms when wave 1
   exists; synthetic results are never quoted as handwriting accuracy.
3. Recognizers behind the existing interface (ADR 0036): text lines, character boxes, dates, checkboxes and
   radio groups. Empty and Bangla fields are left blank for a person.
4. Proposals pre-filled in the verification screen and marked as machine-read. **A person confirms every
   value: nothing is auto-accepted.** For double-keyed fields the second person still types blind, without
   seeing the proposal or the first value. (Changed for the demo kit by ADR 0050: one account, one check, unless
   it is set to two people.)
5. Reports: how often the proposal was right, per field type and critical field, and handling time with and
   without proposals.

**B. Demo kit (moved forward from Phase 3a)**

6. One-server install from an offline bundle, with a start, reset and wipe command and synthetic sample data.
7. Bangla screens: `bn.json` beside `en.json`, a language switch and an OFL Bangla font. A Bangla speaker
   checks the wording.
8. New form setup: a guide and tool improvements that take a blank form to a published Form Definition; the
   time is measured on each new form.
9. Demo script, including what we may and may not claim (`docs/demo-script.md`).

A and B can run in parallel. Item 4 needs 1 and 3.

## Done when

- The whole flow runs from the offline bundle on a clean machine with no network, in the end-to-end test.
- Every proposal is confirmed or corrected by a person, and the audit log shows both.
- Proposal accuracy is reported per field type and per critical field, naming the data it was measured on.
- A form not seen before is set up, with the time recorded.
- Model signing and PII-free logging tests pass (Phase 2 security gate, BUILD_PLAN §5.3).

## Risks

- **Handwriting is read poorly.** The makers report 67.8% for PP-OCRv6 medium on their own English handwriting
  test. Character boxes and constrained fields should do better; that is unmeasured. If proposals don't save
  time on wave 1, we decide on training and more collection then.
- **Anchoring:** people may accept a wrong proposal. Blind second keying of critical fields stays.
- **The demo is mistaken for the finished product.** No bank uses it for real work before the list in ADR 0043.
- **Real forms at a demo:** a customer's filled forms are handled only on their premises, under
  `docs/security/data-handling.md`. Demos elsewhere use synthetic or blank forms.
