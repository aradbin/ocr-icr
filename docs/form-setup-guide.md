# Setting up a new form

From a customer's blank form to a published Form Definition (`docs/plans/demo.md`, item 8). For an engineer
with this repository. `formsetup` is our own tool and is never shipped.

**Use blank forms only.** A filled form is real customer data and is handled only in the controlled environment
(`docs/security/data-handling.md`). Don't commit a customer's or bank's form to this repository, not even blank;
keep its directory outside the checkout.

## Before you start

- Ask for the form as the **original PDF**, not a photo or a photocopy. A scan works too: 300 DPI, flat.
- Install Tesseract so that labels are read for you: `sudo apt-get install tesseract-ocr`. Without it the boxes are
  still found, and you type the names.
- Ask which pages customers fill in. Leave out covers and terms with nothing to write.

Write down the time when you start; the last step records it.

## Steps

**1. Draft.** The tool finds the boxes, reads the printed labels and proposes a name, type and rules for each.

```bash
uv run formsetup draft blank.pdf --pages 2-7 --out ~/forms/abc-aof --form-id abc_bank.aof --title "Account opening form"
```

**2. Look at the picture.** Open `preview.html` in the new directory. Every box found is drawn on the page with its
field name.

**3. Correct `fields.csv`** in a spreadsheet, next to the picture. One row is one box.

| To do this | Change this |
|---|---|
| Drop something that isn't a field | `keep` = `no` |
| Bring back a box the tool doubted | `keep` = `yes`; these rows are in the file already, with the reason in `note` |
| Rename a field | `name`: small letters, digits and `_`, each name once |
| Make tick boxes one question ("tick one") | give the rows the same `name`, `kind` = `radio`, the same `preset`; `label` is each option |
| Keep tick boxes separate ("tick all that apply") | leave them as `checkbox` |
| Turn a box into a signature, photo or date | `kind`, and a `preset` for that kind |
| Mark a field people fill in Bangla | `preset` = `bangla_text`; a person types it, automatic reading skips it |
| Change the rules of a field | `preset`, a name from `tools/formsetup/src/formsetup/presets.yaml` |
| Mark a field that must be filled | `required` = `yes` |
| Review fields together | the same `group`, e.g. `nominee` |
| Move or add a box | `x`, `y`, `width`, `height` in millimetres from the page's top-left corner; add a row for a new one |
| Correct the number of character boxes | `boxes` |

Check these every time, because a mistake is not visible in the picture:

- **Critical fields.** NID, account type, mobile, date of birth, nominee details and amounts are keyed by two people
  (BUILD_PLAN §2.6). The preset decides it, so a wrong preset removes the second check.
- **Nominee and guardian fields.** Their labels often say only "Name" or "Date of birth".
- **Bangla fields.** Labels in Bangla are not read, and Bangla handwriting is typed by a person. Name the field
  yourself.

**4. Build**, and repeat steps 2 to 4 until the picture is right. Mistakes are named with their line in the file.

```bash
uv run formsetup build ~/forms/abc-aof
```

Rules between fields (such as "the applicant is an adult") are added under `cross_field_rules` in `setup.yaml`,
written as in `forms/demo-aof/form.yaml`.

**5. Try it.** Simulated scans of every page, filled in with made-up writing, go through the real identification
and alignment. Add the customer's
other forms with `--with`, so that look-alikes are noticed.

```bash
uv run formsetup try ~/forms/abc-aof --with ~/forms/abc-loan
```

A page that is not identified or aligned would stop at a supervisor in the demo. Pages with little printing are the
usual cause. Then print the form, scan it, and look at the result:

```bash
uv run ocricr-admin formdef preview ~/forms/abc-aof --out check.html --scan 1=scan.png
```

**6. Publish.** Bundle the form, upload it with `POST /api/v1/forms`, and have a second person approve the
`form_publish` change (ADR 0029).

```bash
uv run ocricr-admin formdef bundle ~/forms/abc-aof --out abc-aof.json
```

On a demo server, `sudo ./demo.sh add-form abc-aof.json` does both (`deploy/demo/README.md`).

**7. Record the time** in the table below.

## What the tool does not find

- Boxes marked only by short ticks on a baseline, and tick boxes filled with solid grey.
- Boxes with rounded corners: the end boxes are missed or the row falls apart. Correct `x`, `width` and `boxes`.
- Tick boxes smaller than about 2.5 mm. They are listed with `keep` = `no`.
- Fields inside a box that also holds its label. They are listed with `keep` = `no`; switch them on and shrink the
  region to the empty part.
- Tables of handwriting without lines, and places with no printed box or line at all.
- PDF pages whose only picture is a small logo are drawn at a low resolution. The tool says so; if boxes are
  missing, export that page as a 300-DPI PNG.

## Time per form

"Tool" is the time `draft` ran on a cloud machine. "Person" is steps 2 to 5 by an engineer. It has **not been
measured yet**: the first engineer to set up a form fills it in.

| Date | Form | Pages | Fillable places found | Wrongly proposed | Rows corrected | Tool | Person |
|---|---|---|---|---|---|---|---|
| 2026-12-29 | Mutual Trust Bank term deposit form (public blank), not used while building the tool | 4 | 90 of 90 | 3 | 31 | 18 s | not measured |
| 2026-12-29 | Prime Bank Hasanah personal account opening form (blank from the project owner), not used while building the tool, but the bank's savings form was | 8 | 186 of 201; 11 more were listed but switched off | 13 | 191, of which 74 only the name or label | 21 s | not measured: corrected by Claude, not an engineer |

The same bank's individual account form (6 pages, 22 s) and a Prime Bank savings form (2 pages, 11 s) were used to
build the tool, so they say nothing about how well it does on a new form. On its first run on the Prime Bank form the
tool missed the dotted lines and most signature lines; it was then improved. Expect a bank with a different style to
need more corrections than the row above.
