"""Registration evaluation for ADR 0024: the product ``register()`` on filled synthetic forms.

Damage profiles (synthgen): typical, harsh, and a stress profile with rotation up to about ±10°,
±5% scale and stronger keystone. Corner marks: all four, two covered by stamps, or all erased.
Ground truth: synthgen's applied transform. Prints, per cell: pages under 0.5 mm corner error,
median and max error, the lowest agreement among good registrations, the highest among bad ones,
and the median time per page.

    uv run python scripts/spikes/registration_direct.py [items-per-cell]
"""

from __future__ import annotations

import sys
import time
from dataclasses import replace

import numpy as np
from PIL import Image

from ocricr.pipeline.quality import assess, normalize
from ocricr.pipeline.registration import alignment_score, apply, fit_transform, register
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_item
from synthgen.pages import stamp
from synthgen.scan import PROFILES, scan
from synthgen.template import load_bundle
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
MARKS = ((6, 6), (198, 6), (6, 285), (198, 285))
CORNERS = np.array([[0, 0], [210, 0], [0, 297], [210, 297]], dtype=np.float64)
DAMAGE = {
    "typical": replace(PROFILES["typical"], rotation_sd_deg=4.0),
    "harsh": replace(PROFILES["harsh"], rotation_sd_deg=4.0),
    "stress": replace(PROFILES["harsh"], rotation_sd_deg=5.0, scale_sd=0.025, perspective=0.01),
}


def px(mm: float) -> int:
    return round(mm * 300 / 25.4)


def prepare(image: Image.Image, marks: str, rng: np.random.Generator) -> Image.Image:
    out = image.convert("L")
    if marks == "erased":
        a = np.asarray(out).copy()
        for x, y in MARKS:
            a[px(y) - 2 : px(y + 6) + 2, px(x) - 2 : px(x + 6) + 2] = 255
        out = Image.fromarray(a)
    elif marks == "stamped":  # stamps pressed over the top-right and bottom-left marks
        for x, y in (MARKS[1], MARKS[2]):
            stamp(out, 300, (x + 3, y + 3), ("BRANCH", "RECEIVED", "2026"), rng)
    return out


def misaligned(truth: np.ndarray) -> list[np.ndarray]:
    """Wrong transforms near the truth: whole-page shifts of 1 and 2 mm, and the top of the page
    displaced by 2 mm while the bottom stays right (what a bad 2-mark start can converge to)."""
    shifts = [(1.0, 0.0), (0.0, 1.0), (0.7, 0.7), (2.0, 0.0), (0.0, 2.0)]
    wrong = [truth @ np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1.0]]) for dx, dy in shifts]
    for dx, dy in ((2.0, 0.0), (0.0, 2.0)):
        moved = CORNERS.copy()
        moved[:2] += (dx, dy)
        wrong.append(truth @ fit_transform([tuple(p) for p in CORNERS], [tuple(p) for p in moved]))
    return wrong


def main(items: int) -> None:
    bundle = load_bundle(DEMO)
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    template = {
        n: normalize(np.asarray(Image.open(DEMO / f"template/page-{n}.png").convert("L")), 300)
        for n in (1, 2)
    }
    generated = [generate_item(bundle, config, i, 11, make_writer(i % 3, 11)) for i in range(items)]
    for profile, damage in DAMAGE.items():
        for marks in ("all", "stamped", "erased"):
            rows = []
            for i, item in enumerate(generated):
                rng = np.random.default_rng(300 + i)
                dpi = (300, 200, 300)[i % 3]
                for page in item.pages:
                    if page.role != "form_page" or page.form_page is None:
                        continue
                    result = scan(prepare(page.image, marks, rng), page.dpi, damage, rng, dpi=dpi)
                    truth = result.matrix @ np.asarray(page.homography)
                    gray = np.asarray(result.image.convert("L"))
                    skew = assess(gray, dpi, 8).skew_degrees
                    page_def = bundle.form.pages[page.form_page - 1]
                    start = time.perf_counter()
                    reg = register(
                        normalize(gray, dpi), dpi, skew, template[page.form_page], 300.0, page_def
                    )
                    seconds = time.perf_counter() - start
                    error = apply(reg.homography, CORNERS) - apply(truth, CORNERS)
                    mm = float(np.hypot(error[:, 0], error[:, 1]).max()) * 25.4 / dpi
                    norm = normalize(gray, dpi)
                    wrong = max(
                        alignment_score(norm, dpi, template[page.form_page], 300.0, page_def, h)
                        for h in misaligned(truth)
                    )
                    rows.append(
                        (mm, reg.agreement, reg.accepted, abs(result.skew_degrees), seconds, wrong)
                    )
            errors = [r[0] for r in rows]
            good = [r[1] for r in rows if r[0] < 0.5]
            bad = [r[1] for r in rows if r[0] >= 1.0]
            loose = sum(1 for r in rows if r[2] and r[0] >= 0.5)
            wrongly_accepted = sum(1 for r in rows if r[2] and r[0] >= 1.0)
            rejected_good = sum(1 for r in rows if not r[2] and r[0] < 0.5)
            print(  # noqa: T201 - command-line report
                f"{profile:8} marks={marks:8} n={len(rows)} <0.5mm={sum(e < 0.5 for e in errors)}"
                f" median={np.median(errors):.2f} max={max(errors):.2f}"
                f" | agreement good>={min(good, default=float('nan')):.3f}"
                f" bad<={max(bad, default=float('nan')):.3f}"
                f" accepted>=0.5mm={loose} accepted>=1mm={wrongly_accepted}"
                f" rejected<0.5mm={rejected_good}"
                f" | misaligned 1-2 mm agreement<={max(r[5] for r in rows):.3f}"
                f" | max |rotation|={max(r[3] for r in rows):.1f}°"
                f" | {np.median([r[4] for r in rows]):.2f} s/page",
                flush=True,
            )


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 6)
