"""Field crop and presence evaluation for ADR 0036, on filled synthetic forms (synthgen defaults,
edge cases included: stamps over fields, scribbles, writing outside boxes).

For every field: the largest error of its region's corners (mm, against synthgen's ground truth)
after registration, and after the local refinement. Then the same with the registration
deliberately 0.3 mm off, which the refinement should take back. For photo and signature fields:
presence accuracy and the ink ratios of present and absent fields.

    uv run python scripts/spikes/field_crops.py [documents] [typical|harsh]
"""

from __future__ import annotations

import sys
from collections import defaultdict
from dataclasses import replace

import numpy as np
from PIL import Image

from ocricr.core.schemas.formdef import FieldDef
from ocricr.pipeline.cropping import crop_field
from ocricr.pipeline.quality import assess, normalize
from ocricr.pipeline.registration import apply, register
from ocricr.recognition.api import FieldImage, PresenceRecognizer
from synthgen.config import load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_item
from synthgen.scan import PROFILES, scan
from synthgen.template import load_bundle
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
OFFSET_MM = (0.3, -0.2)


def region_error_mm(h: np.ndarray, truth: np.ndarray, field: FieldDef, dpi: int) -> float:
    r = field.region
    corners = np.array([[r.x, r.y], [r.right, r.y], [r.right, r.bottom], [r.x, r.bottom]])
    error = apply(h, corners) - apply(truth, corners)
    return float(np.hypot(error[:, 0], error[:, 1]).max()) * 25.4 / dpi


def refined_h(h: np.ndarray, shift_mm: tuple[float, float]) -> np.ndarray:
    return h @ np.array([[1, 0, shift_mm[0]], [0, 1, shift_mm[1]], [0, 0, 1.0]])


def main(documents: int, profile: str) -> None:
    bundle = load_bundle(DEMO)
    # Half the photos and signatures missing, so absent fields are tested as much as present ones.
    config = load_config(DEMO / "synth.yaml").model_copy(update={"presence_rate": 0.5})
    template = {
        n: normalize(np.asarray(Image.open(DEMO / f"template/page-{n}.png").convert("L")), 300)
        for n in (1, 2)
    }
    presence = PresenceRecognizer()
    errors: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
    ratios: dict[bool, list[tuple[float, bool]]] = {True: [], False: []}
    wrong = 0
    for i in range(documents):
        item = generate_item(bundle, config, i, 21, make_writer(i % 3, 21))
        rng = np.random.default_rng(500 + i)
        for page in item.pages:
            if page.role != "form_page" or page.form_page is None:
                continue
            dpi = 300
            damage = replace(PROFILES[profile], rotation_sd_deg=3.0)
            result = scan(page.image, page.dpi, damage, rng, dpi=dpi)
            truth = result.matrix @ np.asarray(page.homography)
            original = result.image.convert("RGB")
            gray = np.asarray(result.image.convert("L"))
            norm = normalize(gray, dpi)
            page_def = bundle.form.pages[page.form_page - 1]
            reg = register(
                norm,
                dpi,
                assess(gray, dpi, 8).skew_degrees,
                template[page.form_page],
                300.0,
                page_def,
            )
            off = refined_h(reg.homography, OFFSET_MM)
            for field in bundle.form.fields:
                if field.page != page.form_page:
                    continue
                kind = field.type.value
                crop = crop_field(
                    original, norm, template[page.form_page], 300.0, reg.homography, field.region
                )
                bad = crop_field(original, norm, template[page.form_page], 300.0, off, field.region)
                errors[kind].append(
                    (
                        region_error_mm(reg.homography, truth, field, dpi),
                        region_error_mm(
                            refined_h(reg.homography, crop.shift_mm), truth, field, dpi
                        ),
                        region_error_mm(off, truth, field, dpi),
                        region_error_mm(refined_h(off, bad.shift_mm), truth, field, dpi),
                    )
                )
                if presence.supports(field):
                    read = presence.recognize(
                        FieldImage(field, crop.gray, crop.template, crop.dpi, crop.margin_mm)
                    )
                    actual = bool(item.values[field.name].normalized)
                    stamped = any(
                        field.name in stamp["over_fields"] for stamp in item.meta.get("stamps", ())
                    )
                    ratios[actual].append((read.signals["ink_ratio"], stamped))
                    wrong += read.best.value != actual
    for kind, rows in sorted(errors.items()):
        a = np.asarray(rows)
        print(  # noqa: T201 - command-line report
            f"{kind:12} n={len(rows):4} registered median/max {np.median(a[:, 0]):.2f}/"
            f"{a[:, 0].max():.2f} mm -> refined {np.median(a[:, 1]):.2f}/{a[:, 1].max():.2f} | "
            f"0.36 mm off -> refined {np.median(a[:, 3]):.2f}/{a[:, 3].max():.2f} mm"
            f" (under 0.15 mm: {(a[:, 3] < 0.15).mean():.0%})"
        )
    total = len(ratios[True]) + len(ratios[False])
    present = sorted(ratios[True])
    absent = sorted(ratios[False], reverse=True)
    print(  # noqa: T201 - command-line report
        f"presence: {total - wrong}/{total} correct | present n={len(present)}, lowest ink ratios"
        f" {[round(r, 4) for r, _ in present[:3]]} | absent n={len(absent)}, highest"
        f" {[(round(r, 4), 'stamped' if s else 'clean') for r, s in absent[:3]]}"
    )


if __name__ == "__main__":
    main(
        int(sys.argv[1]) if len(sys.argv) > 1 else 20,
        sys.argv[2] if len(sys.argv) > 2 else "typical",
    )
