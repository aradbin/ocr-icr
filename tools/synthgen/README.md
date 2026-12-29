# synthgen: synthetic form generator

Development and evaluation tool (never shipped). It renders fictional forms and fills them with
synthetic handwriting, producing page images plus ground truth in the canonical result schema
(`ocricr.core.schemas`). **No accuracy claim is ever based on synthetic data** (Phase 0 plan §4.5).

```bash
uv run synthgen template --form forms/demo-aof          # re-render blank templates
uv run synthgen generate --form forms/demo-aof --count 100 --seed 42 --writers 20 --out out/synth
# options: --profile none|clean|typical|harsh (scanner simulation, default typical)
#          --no-edge-cases (turn off injected form problems)
```

Output of `generate` (keep it outside git; `out/` is ignored):

```
out/synth/
  manifest.json            DatasetManifest: items, splits by writer, file hashes
  items/s000000/
    page-1.jpg, page-2.jpg scanned pages in scan order (PNG when the profile does not compress);
                           may include blank backs and attachments
    truth.json             DocumentResult: every field final, value as written + normalized,
                           field location quads in page pixels, template-to-page homography
    meta.json              writer style, injected edge cases per field and document, stamps,
                           scanner parameters per page (for error analysis)
```

How it works:

- **Values** come from generic generators (`values.py`). Each form's `synth.yaml` says which
  generator fills which field. Names are random combinations of common name parts, e-mail addresses
  use reserved example domains, and numbers are random digits, so nothing belongs to a real person.
- **Writers** (`writers.py`): each synthetic writer has one consistent style: font, size, slant,
  jitter, ink, pen width, tick style, letter case. Splits are by writer, never random.
- **Rendering** (`fill.py`): one glyph per box for boxed fields, a drifting baseline for text lines,
  ticks or crosses for checkboxes, random curves for signatures, and an abstract placeholder for
  photos (never a real face).
- **Edge cases** (`edgecases.py`, `pages.py`, BUILD_PLAN §4.4): strike-throughs, overwritten
  characters, writing outside boxes, scribbled-out ticks, Bangla in English fields, missing required
  fields, stamps over fields, blank duplex backs, attachment pages, swapped or missing pages. Rates
  are set in `synth.yaml` under `edge_cases`.
- **Scanner simulation** (`scan.py`): skew, shift, scale, keystone, resolution, paper tone, uneven
  light, blur, noise, JPEG, ADF streaks and specks. The ground-truth homography includes every
  geometric change, so field locations stay exact.
- Ground-truth conventions (what counts as the right answer for each edge case): ADR 0015.
- Same seed, same output, byte for byte.

## Identity cards (`docs/plans/nid-cards.md`)

```bash
uv run synthgen cards --card cards/nid-smart --count 20 --seed 1 --out out/cards   # or cards/nid-laminated
# options: --copy scan|photocopy (default scan), --profile as above, --shift 2 (move the print by up to 2 mm)
```

Each page shows the front and back of one invented card, turned, shifted and, for photocopies, enlarged. The
output has the same layout as `generate`. In `truth.json` the two sides are two form pages with one image.

- **The cards must never pass for real ones.** The heading, the SPECIMEN marks and the empty photo box are in
  the code and can't be switched off. There is no emblem or face, and labels that name the state are refused.
- `form.yaml` holds the fields, `synth.yaml` the values, `card.yaml` the printed labels and the barcode.
- **Positions and barcode contents are not from an official specification,** and the laminated card's are our own
  estimate. They get checked on real cards in the controlled environment.

## Handwriting collection (ADR 0044)

Tools for `docs/data/handwriting-collection.md`. Collected forms never enter cloud sessions; the commands
below are safe to rehearse anywhere, because `simulate` stands in for writers and scanner.

```bash
# 1. Print run: 10 writers with 5 forms each. Use a new --batch for every run.
uv run synthgen sheets --form forms/demo-aof --batch w0a --writers 10 --per-writer 5 --out out/sheets
uv run synthgen specimens --out out/specimens     # photo placeholders and an attachment page
# 2. Rehearsal only: simulated filled and scanned forms (real sessions: write batch.json by hand)
uv run synthgen simulate --form forms/demo-aof --sheets out/sheets/sheets.json --out out/scans
# 3. Pair scans with sheets; look at pairing.json for what needs a supervisor
uv run anonymize pair --sheets out/sheets/sheets.json --batch out/scans/batch.json \
    --forms forms --out out/paired
# 4. Pseudonymize, export crops, check them against the sheets
uv run anonymize pseudonymize --intake out/paired/intake.json --forms forms \
    --out out/pseudo --mapping-out out/secure/mapping.json
uv run labeling export --dataset out/pseudo/scans.json --forms forms --annotators a01,a02 --out out/bundle
uv run labeling serve --bundle out/bundle --annotator a01
```

- `out/sheets/` holds `print/<writer>.pdf` (one pack per writer), `handout.csv` (who gets which sheets) and
  `sheets.json` (the expected values; keep it in the controlled environment).
- **Later sessions of the same writer:** keep the writer number with `--first-writer`, change `--batch`.
- **A form without a Form Definition:** `--fields list.yaml` instead of `--form`. See `FieldList` in
  `sheets.py` for the format. Such a form is paired by its number of pages.
- **Bangla fields** use the `bangla` generator: `{field: applicant_name}` for the same person as another
  field, or `{generator: address}`.
- **`batch.json`** lists the scanner settings and the files in scan order; `ScanBatch` in
  `tools/anonymize/src/anonymize/pair.py` defines it. To settle a queued page without rescanning, add for
  example `"corrections": [{"file": "a.tif", "page": 5, "action": "sheet", "sheet_id": "sh-..."}]`. Other
  actions: `form_page` (with `form_page`), `attachment`, `skip`. Then pair again into a new directory.
