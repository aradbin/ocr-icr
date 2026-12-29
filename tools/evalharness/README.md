# evalharness: evaluation harness

Development tool (never shipped) that scores a system's predictions against ground truth with the
metrics of BUILD_PLAN §8. Definitions and rules: ADR 0016.

```bash
# predictions of a reference system (oracle | null | noisy)
uv run evalharness baseline --kind noisy --dataset out/synth/manifest.json --out out/preds-noisy
# off-the-shelf baseline (needs tesseract-ocr; use clean or none scan profiles)
uv run evalharness system --name tesseract --dataset out/synth/manifest.json --forms forms --out out/preds-tess
# evaluate any system's predictions (<item_id>.json in the canonical result schema)
uv run evalharness run --dataset out/synth/manifest.json --predictions out/preds-noisy \
    --forms forms --out out/report-noisy [--split test] [--system NAME] [--no-timestamp]
# compare two runs; exit code 1 if a critical field regressed (promotion gate)
uv run evalharness diff --base out/report-a/report.json --candidate out/report-b/report.json --out out/diff
# how well identity cards are read, with and without the barcode; writes only counts
uv run evalharness cards --dataset out/cards/*/manifest.json --models out/models \
    --text-model ppocr_v6_small_rec@6.0.0 --trusted model.pub --out out/report-cards
# on several processors: add --part 1/4 to 4/4, then add up the parts
uv run evalharness cards --add out/part-*/counts.csv --out out/report-cards
```

Real cards are measured with the same command, only inside the controlled environment and with their
owners' written consent. `counts.csv` and `summary.md` hold counts per dataset, card type, field and
resolution, and never a value or a card's ID: they are what may leave it.

Output of `run`: `report.json` (machine-readable), `summary.md` (also printed) and `report.html`: a
self-contained page with targets, reliability and accuracy-vs-automation charts, breakdowns and
timings. It works offline, in light and dark themes, with no field values. Every rate has an exact
95% interval; a target is **met** only when the interval's lower bound clears it. Reports contain no
field values.
