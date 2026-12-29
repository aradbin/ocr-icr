# Labeling guide

| | |
|---|---|
| **Version** | 1.1.0 (every label records the guide version it followed) |
| **Applies to** | Transcribing field crops with `labeling serve` (ADR 0007) |
| **Read first** | [Data-handling procedure](../security/data-handling.md) |

## 1. What you are doing

You see **one field at a time**: a crop of the scanned form around one field, its printed label, and
its type. Record **what is written**, exactly as written, so the system can be measured against it.
You never see the whole form. That's deliberate: it protects the people whose forms these are.

**Transcribe what is there, not what should be there.** If a date is impossible, a mobile number has
10 digits, or a name is misspelled, type it as written. Don't correct, complete, or look anything up.

## 2. Keys

| Key | Action |
|---|---|
| Type, then **Enter** | Save the text and go to the next field |
| **Enter** in an empty box | The field is blank (nothing written) |
| **1** / **0** | Checkbox ticked / not ticked; photo or signature present / absent |
| **1–9** / **0** | Radio choice number / none ticked |
| **Alt+I, X, O, B, C, U** | Toggle a marker (section 4) before saving |
| **Alt+S** | Only when a sheet value is shown: the field is written exactly like it (section 5) |
| **Alt+K** | Only when a sheet value is shown: the same text, written in CAPITALS |

## 3. How to transcribe

**Text and boxed characters**
- Type the characters in order, left to right. For boxed fields, one character per box; leave out
  empty boxes, and use a single space where the writer clearly left a box empty between words.
- Keep the writer's **letter case** (`Rahim`, `RAHIM`). The system normalizes case later.
- Keep punctuation as written (`House 12, Road 5`). Use single spaces between words.
- Digits are digits: don't type `O` for zero or `l` for one in number fields.

**Dates:** type only the digits written, in the boxes' order, for example `15031990` for
15/03/1990. If the writer added slashes in a text field, type them as written.

**Checkboxes and radio groups**
- **Ticked** means any deliberate mark: tick, cross, filled box, or a circle around the box.
- A mark that has been **scribbled out** counts as not ticked; add the *struck through* marker.
- For radio groups, if two options are ticked and one is clearly cancelled, choose the remaining one.
  If two are ticked and neither is cancelled, choose none and add *uncertain*.

**Photos and signatures:** present (1) if there is a photo or any signature, absent (0) if the box is
empty. Don't judge whether a signature is genuine.

## 4. Markers

Add markers with the keys above. Several can apply to one field.

| Marker | Use when | What to type |
|---|---|---|
| **illegible** | You cannot read it with reasonable confidence | Your best guess, or nothing. The field is left out of scoring |
| **struck through** | Something is crossed out or overwritten | The **corrected** value the writer intended |
| **outside box** | Writing goes outside the field's box or lines | The value as usual |
| **wrong script** | Bangla (or another script) written in an English field | The text in that script, as written (Bangla keyboard) |
| **bad crop** | The crop doesn't show the field, or cuts it off | Nothing. The field is left out of scoring and the crop is checked |
| **uncertain** | You read it, but are not sure | Your best reading |

## 5. Checking against the instruction sheet

Forms from our own collection were copied from an instruction sheet. For some fields you see what the
sheet **asked for**. People make mistakes when they copy, so:

- **Read the handwriting first**, character by character, then compare. Long numbers need the most care.
- If it is written exactly like the sheet, press **Alt+S**. If the only difference is that the writer used
  capitals throughout, press **Alt+K**.
- If anything differs, even one letter, digit or comma, **type what is written**. The paper is right, not
  the sheet.
- Set markers first; they are saved with Alt+S and Alt+K too.
- If nearly every field of a form differs, the form may have been paired with the wrong sheet. Tell the
  data custodian.

If no sheet value is shown, key the field as usual.

## 6. Double annotation and adjudication

Some fields are given to two annotators who work independently (all fields of the test set,
about 10% of the others). Don't discuss fields with each other. Where the two answers differ, a senior
verifier sees both answers and the crop, and records the final value (`labeling serve --adjudicate`).
Differences in spacing and the *uncertain* or *outside box* notes don't count as disagreements;
different values, *illegible* and *bad crop* do. If two annotators agree on something other than the
instruction sheet's value, the senior verifier checks that too.

## 7. Privacy rules (summary of the data-handling procedure)

- Work only on the controlled-environment machines. No photos, screenshots, copies or notes of what
  you see.
- Your annotator ID (e.g. `a03`) is not your name. Don't type names or other personal data
  anywhere except into the field you're transcribing.
- Report anything that looks wrong (a whole page in a crop, a crop you shouldn't see) to the data
  custodian at once.

## Changes

| Version | Date | Change |
|---|---|---|
| 1.0.0 | 2026-11-24 | First version |
| 1.1.0 | 2026-12-29 | Checking against the instruction sheet (section 5), for our own collected forms |
