# synthgen: synthetic form generator

Development and evaluation tool (never shipped). It renders fictional forms and fills them with
synthetic handwriting, producing page images plus ground truth in the canonical result schema
(`ocricr.core.schemas`). **No accuracy claim is ever based on synthetic data** (Phase 0 plan §4.5).

```bash
uv run synthgen template --form forms/demo-aof          # re-render blank templates
uv run synthgen generate --form forms/demo-aof --count 100 --seed 42 --writers 20 --out out/synth
```

Output of `generate` (keep it outside git; `out/` is ignored):

```
out/synth/
  manifest.json            DatasetManifest: items, splits by writer, file hashes
  items/s000000/
    page-1.png, page-2.png 300 DPI grey pages
    truth.json             DocumentResult: every field final, value as written + normalized,
                           field location quads in page pixels, template-to-page homography
    meta.json              writer style and generation details (for error analysis)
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
- Same seed, same output, byte for byte.
