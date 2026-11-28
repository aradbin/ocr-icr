# 0030. Review workflow: policy and keying validation

- **Status:** Accepted (policy and validation, step 15a-1; the task workflow follows in 15a-2 as an
  addendum)
- **Date:** 2026-11-28
- **Deciders:** human (Phase 1 plan §2 item 5, blind double keying, 2026-11-24; the four review rules
  below, 2026-11-28); agent
- **Related:** BUILD_PLAN §2.5 (field states), §3; Phase 1 plan §5.11, §5.14, step 15; threat model
  T15, T24, T26; ADRs 0006, 0027, 0029, 0036

## Context

Phase 1 has no recognition: every field is keyed by a person, from its crop (ADR 0036). The plan sets
the shape of the workflow:

- **field mode** for operators;
- **document mode** for senior verifiers and supervisors;
- **keying policy per field** from the Form Definition's `verification` mode:
  - `auto` and `always_review`: one operator;
  - `double_review`: blind double keying, approved 2026-11-24;
- **QA sampling:** `qa_sample_rate` of single-keyed fields gets a blind second key;
- **adjudication** of mismatches by a senior verifier;
- **values constrained by the Form Definition** (charset, length, char-box count, `dd/mm/yyyy` dates,
  radio options) and NFC-normalized.

It left open how the "illegible" and "empty" shortcuts resolve, what the validators named in a Form
Definition do while there are no bank rules yet, what a QA mismatch leads to, and who may
adjudicate. These are business rules (CLAUDE.md), so the human decided them.

## Decisions (human, 2026-11-28)

1. **Illegible and empty are marks.** In double keying they are compared like values.
   - An agreed mark becomes the field's final value (no text, with the mark).
   - If the field is `required`, the document goes to the supervisor exception queue
     (`required_field_illegible` or `required_field_empty`) instead of becoming `verified`.
2. **Named validators warn.**
   - They run while keying. A failure shows a warning, and the operator confirms the value as
     written on the form (the paper itself may be wrong).
   - The confirmation is recorded with the action.
   - Hard rules from the bank come in Phase 2.
3. **A QA-sample mismatch goes to adjudication,** like a double-keying mismatch. Either way the
   disagreement counts in the operator-accuracy reports.
4. **The adjudicator is a senior verifier who keyed neither value:** `task.adjudicate`, and four
   eyes on every disputed value.

## Keying validation (`ocricr.validation`)

### Constraints (`keying.prepare`, hard)

Every submitted value is checked on the server. The same rules (`keying_rules`) go to the UI, which
constrains input as the operator types. Each value is NFC-composed, and control characters and
bidirectional overrides are refused.

| Field | Accepted | Written / normalization base |
|---|---|---|
| Char boxes, text line | the field's charset; at most the box count or `max_length`; upper-case charsets are upper-cased; surrounding spaces trimmed | the text |
| Date | `dd/mm/yyyy` (separators optional), a real Gregorian date, year ≥ 1900 | `ddmmyyyy` / ISO `yyyy-mm-dd` |
| Radio group | one of the option values | the value |
| Checkbox, signature, photo | true or false (ticked; present) | the flag |

- **Charsets:**
  - `digits`: ASCII digits, plus Bengali digits on Bengali or mixed-script fields;
  - `latin_upper`: A–Z, space, `.` `'` `-` (names such as `MD. RAHIM`);
  - `latin_upper_digits`: the same with digits and `/`;
  - `latin_text`: letters, digits and common punctuation;
  - `any`: any printable text.
- **Refusal codes:** `charset`, `too_long`, `date_format`, `date_invalid`, `option_unknown`,
  `invalid_character`, `value_type`, `value_missing`. An empty value is a mark, not a value.

### Plugins (`plugins`)

- **Normalizers** (no parameters), applied in the Form Definition's order after NFC:
  - `collapse_whitespace`, `uppercase`, `lowercase`, `strip_spaces`;
  - `digits_only`, which maps every Unicode decimal digit, Bengali included, to ASCII. A NID keyed
    in Bengali digits then matches one keyed in ASCII.
  - Double keys agree when their normalized values are equal.
- **Validators**, which only warn (decision 2), each with a parameter model:
  - `valid_date`, `not_in_future`;
  - `nid_format(lengths)`;
  - `bd_mobile_format`: `01[3-9]` plus 8 digits, optionally with `880`;
  - `email_format`, `positive_amount`, `integer_range(min, max)`.
  - Absent values are not validated.
- **Cross-field validators** check final values per document, also as warnings:
  - `min_age(years)` on (date of birth, reference date);
  - `values_differ` (e.g. applicant and nominee NID).
- **Publishing:** `check_plugins` refuses a Form Definition that names an unknown plugin, gives bad
  parameters, or gives a cross-field rule the wrong number of fields.
  - It runs in `check_bundle`, so both `ocricr-admin formdef validate` and the upload route refuse
    such a form, before it can be published (`plugins_invalid`).
  - The command line also prints which plugin is wrong.

## Evidence

- `backend/tests/validation/test_keying.py`:
  - prepared values per field type (names upper-cased and trimmed, three date spellings, flags,
    radio options, NFC composition of Bengali);
  - 15 refused inputs with their codes (too long, charset, a letter O in a NID, a bidi override, a
    NUL, 31 February, a two-digit year, an ISO date typed instead of `dd/mm/yyyy`, an unknown option,
    wrong types);
  - the rules sent to the UI;
  - Bengali digits only on Bengali-script fields;
  - property tests: accepted text never holds control or bidi characters and never exceeds its
    limit, and every real date round-trips with every separator.
- `backend/tests/validation/test_plugins.py`:
  - each normalizer on the demo form; Bengali digits to ASCII;
  - eleven validator cases, passing and warning;
  - cross-field rules: a birthday one day short of 18, an equal NID, missing values;
  - the demo form names only known plugins; unknown plugins, bad parameters and wrong arity are
    reported;
  - a property test that normalizing is idempotent.
- `backend/tests/admin/test_bundles.py`: a bundle naming an unknown validator is refused with
  `plugins_invalid` and the detail.

## Consequences

- **Single source of rules:** the UI and the server apply the same constraints. A value the server
  refuses is a bug in the UI, not a surprise for the operator.
- **Warnings don't block:** wrong data on the paper is captured as written, with a recorded
  confirmation. Phase 2 can turn chosen validators into hard rules, with the bank's approval,
  without changing the interface.
- **Marks on required fields block** a document from export until a supervisor deals with it, which
  costs supervisor time where forms are often incomplete. It can be revisited per bank.
- **New normalizers and validators** are code changes, reviewed and released. A Form Definition can
  only use what the release ships.
