# evalharness: evaluation harness

Development tool (never shipped) that scores a system's predictions against ground truth with the
metrics of BUILD_PLAN §8. Definitions and rules: ADR 0016.

```bash
# predictions of a reference system (oracle | null | noisy)
uv run evalharness baseline --kind noisy --dataset out/synth/manifest.json --out out/preds-noisy
# evaluate any system's predictions (<item_id>.json in the canonical result schema)
uv run evalharness run --dataset out/synth/manifest.json --predictions out/preds-noisy \
    --forms forms --out out/report-noisy [--split test] [--system NAME] [--no-timestamp]
```

Output: `report.json` (machine-readable) and `summary.md` (also printed). Every rate has an exact
95% interval; a target is **met** only when the interval's lower bound clears it. Reports contain no
field values.
