"""Registration against synthgen's ground-truth transforms on filled forms (ADR 0024)."""

from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest
from PIL import Image

from ocricr.pipeline.quality import assess, normalize
from ocricr.pipeline.registration import (
    MIN_AGREEMENT,
    AlignMethod,
    alignment_score,
    apply,
    find_mark,
    fit_transform,
    register,
)
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import GeneratedPage, generate_item
from synthgen.scan import PROFILES, scan
from synthgen.template import FormBundle, load_bundle
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
CORNERS = np.array([[0, 0], [210, 0], [0, 297], [210, 297]], dtype=np.float64)


@cache
def bundle() -> FormBundle:
    return load_bundle(DEMO)


@cache
def template(page: int) -> np.ndarray:
    return normalize(
        np.asarray(Image.open(DEMO / "template" / f"page-{page}.png").convert("L")), 300
    )


@cache
def filled(index: int) -> tuple[GeneratedPage, ...]:
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    item = generate_item(bundle(), config, index, 11, make_writer(index % 3, 11))
    return tuple(p for p in item.pages if p.role == "form_page")


def erase_marks(image: np.ndarray) -> np.ndarray:
    out = image.copy()
    for x, y in ((6, 6), (198, 6), (6, 285), (198, 285)):
        x0, y0 = round(x * 300 / 25.4) - 2, round(y * 300 / 25.4) - 2
        out[y0 : y0 + 75, x0 : x0 + 75] = 255
    return out


def scanned(
    index: int, page_no: int, *, marks: bool, profile: str, dpi: int
) -> tuple[np.ndarray, float, np.ndarray]:
    page = filled(index)[page_no - 1]
    image = np.asarray(page.image.convert("L"))
    if not marks:
        image = erase_marks(image)
    damage = replace(PROFILES[profile], rotation_sd_deg=4.0)
    result = scan(
        Image.fromarray(image), page.dpi, damage, np.random.default_rng(300 + index), dpi=dpi
    )
    truth = result.matrix @ np.asarray(page.homography)
    gray = np.asarray(result.image.convert("L"))
    return normalize(gray, dpi), assess(gray, dpi, 8).skew_degrees, truth


def corner_error_mm(h: np.ndarray, truth: np.ndarray, dpi: int) -> float:
    error = apply(h, CORNERS) - apply(truth, CORNERS)
    return float(np.hypot(error[:, 0], error[:, 1]).max()) * 25.4 / dpi


CASES = [
    (i, p, prof, 300 if i % 2 == 0 else 200)
    for i, p, prof in [(0, 1, "typical"), (1, 2, "harsh"), (2, 1, "harsh"), (3, 2, "typical")]
]


@pytest.mark.parametrize(("index", "page", "profile", "dpi"), CASES)
@pytest.mark.parametrize("marks", [True, False], ids=["marks", "no-marks"])
def test_filled_pages_register_within_half_a_millimetre(
    index: int, page: int, profile: str, dpi: int, marks: bool
) -> None:
    gray, skew, truth = scanned(index, page, marks=marks, profile=profile, dpi=dpi)
    result = register(gray, dpi, skew, template(page), 300.0, bundle().form.pages[page - 1])
    assert corner_error_mm(result.homography, truth, dpi) < 0.5
    assert result.accepted
    assert result.agreement >= MIN_AGREEMENT
    assert abs(result.measured_dpi - dpi) / dpi < 0.05
    if not marks:
        assert result.method is AlignMethod.DIRECT


def test_the_wrong_template_is_not_accepted() -> None:
    gray, skew, _ = scanned(0, 1, marks=True, profile="typical", dpi=300)
    result = register(gray, 300, skew, template(2), 300.0, bundle().form.pages[1])
    assert not result.accepted
    assert result.agreement < MIN_AGREEMENT


@pytest.mark.parametrize(
    "offset_mm",
    [((1.0, 0.0), (1.0, 0.0)), ((0.0, 1.0), (0.0, 1.0)), ((2.0, 0.0), (0.0, 0.0))],
    ids=["page-1mm-right", "page-1mm-down", "top-2mm-off"],
)
def test_a_misalignment_of_a_millimetre_is_not_accepted(
    offset_mm: tuple[tuple[float, float], tuple[float, float]],
) -> None:
    gray, _, truth = scanned(1, 1, marks=True, profile="harsh", dpi=200)
    page_def = bundle().form.pages[0]
    assert alignment_score(gray, 200, template(1), 300.0, page_def, truth) >= MIN_AGREEMENT
    top, bottom = offset_mm  # displacement of the top and bottom corners, in mm
    moved = CORNERS + np.array([top, top, bottom, bottom])
    wrong = truth @ fit_transform([tuple(p) for p in CORNERS], [tuple(p) for p in moved])
    assert alignment_score(gray, 200, template(1), 300.0, page_def, wrong) < MIN_AGREEMENT


def test_fit_transform_recovers_similarity_affine_and_homography() -> None:
    h = np.array([[11.8, -0.4, 30.0], [0.35, 11.9, 12.0], [1e-5, -2e-5, 1.0]])
    src = [(10.0, 10.0), (200.0, 12.0), (8.0, 290.0), (205.0, 288.0)]
    dst = [tuple(p) for p in apply(h, np.array(src))]
    assert np.allclose(fit_transform(src, dst), h, atol=1e-6)
    affine = h.copy()
    affine[2] = [0, 0, 1]
    dst3 = [tuple(p) for p in apply(affine, np.array(src[:3]))]
    assert np.allclose(fit_transform(src[:3], dst3), affine, atol=1e-6)
    similarity = np.array([[11.8, -0.4, 30.0], [0.4, 11.8, 12.0], [0, 0, 1.0]])
    dst2 = [tuple(p) for p in apply(similarity, np.array(src[:2]))]
    assert np.allclose(fit_transform(src[:2], dst2), similarity, atol=1e-6)


def test_find_mark_ignores_a_covered_or_missing_mark() -> None:
    page = np.full((400, 400), 250, dtype=np.uint8)
    assert find_mark(page, (200, 200), 50, 100) is None
    page[150:210, 170:230] = 0
    found = find_mark(page, (190, 190), 50, 100)
    assert found is not None
    assert found == pytest.approx((199.5, 179.5), abs=1.0)
    page[150:210, 170:230] = 120  # a pale stamp over the mark: not solid enough
    assert find_mark(page, (190, 190), 50, 100) is None
    page[150:210, 170:230] = 250
    page[0:40, 170:230] = 0  # cut off by the scan's edge: too short to trust
    assert find_mark(page, (200, 20), 50, 100) is None


def test_find_mark_is_not_pulled_by_strokes_beside_it() -> None:
    page = np.full((400, 400), 250, dtype=np.uint8)
    page[150:210, 170:230] = 0
    page[120:240, 232:236] = 0  # a stamp stroke just right of the mark
    page[212:215, 140:260] = 0  # and one just below it
    found = find_mark(page, (190, 190), 48, 100)
    assert found is not None
    assert found == pytest.approx((199.5, 179.5), abs=0.6)
