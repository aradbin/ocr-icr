# 0043. Pair collected forms with QR-coded instruction sheets, and queue whatever doesn't add up

- **Status:** Accepted (within the approved plan). The matching threshold is provisional until wave 0.
- **Date:** 2026-12-29
- **Deciders:** human (plan approval 2026-12-29: phase-0 §12 step 14, collection protocol §5, §8); agent
- **Related:** ADRs 0007 (labelling tool, addendum), 0015 (synthetic data), 0022 (decoder), 0025
  (identification), 0042 (own collection); `docs/data/handwriting-collection.md`

## Context

Volunteers copy fictional identities from printed instruction sheets onto blank forms. Each sheet is
scanned in front of its form, so the scan can be paired with what the form should contain. A wrong
pairing would give a form another person's expected values, so mistakes must show up and not be guessed
away. One form (the Phase 3a rehearsal form) must be collected without a Form Definition.

## Options

1. **Sheet as separator page with a QR code** (the approved protocol). Nothing is written on the form
   itself. Fails if a sheet is lost or unreadable, so that has to be detected.
2. **A code or sticker on the form.** Pairs each page by itself, but the forms no longer look like bank
   forms, and every page needs a sticker.
3. **Typing the sheet ID per form.** No code needed, but slow, and a typing error pairs wrongly.

For reading the QR codes: zxing-cpp, already chosen on our data in ADR 0025.

## Decision

**Sheets** (`synthgen sheets`):
- Made from a Form Definition and its `synth.yaml`, or from a plain field list (`--fields`).
- The QR code holds only a fixed prefix and an opaque ID, and is printed twice per page, so one staple or
  streak can't hide it. The ID uses an alphabet without i, l, o and u, so a person can type it.
- The writer ID is set when the sheets are printed (`handout.csv` tells staff who gets which pack) and is
  never on the sheet.
- At most two deliberate problems per sheet, at rates in `synth.yaml` (`sheet_cases`). Optional fields the
  fictional person leaves blank come from the normal value generators and don't count towards the two.
- Photos have no expected value: staff decide which forms get one.
- A run never overwrites an earlier one.

**Pairing** (`anonymize pair`), which feeds `anonymize pseudonymize`:
- Pages go through the product's sandboxed decoder, image checks, QR reading and identification.
- A group (sheet and following pages) is paired only if every required page of the sheet's form is there
  once and no page belongs to another form. Without a Form Definition, the number of pages must match.
- Everything else goes to the supervisor queue in `pairing.json` with a reason. A supervisor rescans, or
  adds `corrections` to the batch file, which stay there as the record.
- A page the product can't identify alone is matched against the form the sheet names, at 0.25 with a lead
  of 0.1 (the product needs 0.4, because it chooses among all forms without a hint).
- Pages rejected by image checks are still paired, with the finding recorded: 10% of batches are off
  standard on purpose.
- Sheet and writer IDs are already opaque, so pseudonymization keeps them. A writer then stays in one
  split over all sessions and runs.

**Second safety net:** the label report lists forms where at least half the filled fields differ from their
sheet. That catches the rare case where lost pages leave a wrong pairing that looks complete.

## Evidence (synthetic scans, cloud session)

- **QR codes:** read on all 48 sheet pages (typical and harsh profiles, 200 and 300 DPI).
- **Template match with the photo and fields filled in:** 48 form pages scored 0.34 or more, with a lead of
  at least 0.15. 24 specimen attachments scored at most 0.06; ADR 0025 measured at most 0.19 for denser
  ones. Hence 0.25 and 0.1.
- **The product's 0.4 is tight for filled pages.** ADR 0025 reports 0.69 or more, but here 4 of the 24
  second pages scored below 0.4, all on harsh scans. In a separate batch a typical scan scored 0.389. In the
  product such a page sends its document to a supervisor as `page_missing`. No data is lost, but it costs
  time. Product thresholds are unchanged here.
- **Mirrored codes:** zxing-cpp read a sheet's code through its blank back, so codes on blank pages are
  ignored.

## Consequences

- The workflow can be rehearsed end to end on synthetic data (`synthgen simulate`).
- Splits are assigned by a hash of the writer ID. Reserving a form for the test split and the 2% cap per
  writer (protocol §9) are not built. They are needed only for the larger collection.
- Recheck both thresholds on wave 0 scans.
