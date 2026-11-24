# Demo Bank account opening form (fictional)

A synthetic test bed for Phase 0 and 1 (`docs/plans/phase-0.md` §4.4). **Demo Bank Limited does not
exist**, and the layout copies no real bank's form. It covers every field type in the Form
Definition schema and the critical fields from BUILD_PLAN §2.6.

| File | What it is |
|---|---|
| `form.yaml` | Form Definition (schema 0.1): 2 A4 pages, 34 fields, millimetre coordinates |
| `layout.yaml` | Printed decorations (titles, sections, declaration) used only to render the template |
| `template/page-*.png` | Blank template pages at 300 DPI, 8-bit grey |
| `printable.pdf` | The same pages as a 1-bit PDF, for printing and hand-filling tests |
| `PROVENANCE.toml` | Synthetic-origin record and hashes (CI media gate, ADR 0011) |

Regenerate after changing `form.yaml` or `layout.yaml`:

```bash
uv run synthgen template --form forms/demo-aof
```

This rewrites the template hashes in `form.yaml` and `PROVENANCE.toml`. The test suite fails if the
committed images no longer match what the renderer produces.
