"""Field crops in the template frame and the ±0.4 mm local refinement (ADRs 0018, 0036)."""

from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest
from PIL import Image

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import FieldDef
from ocricr.pipeline.cropping import (
    CROP_DPI,
    HEADROOM_MM,
    MARGIN_MM,
    crop_field,
    headroom_mm,
)
from ocricr.pipeline.quality import normalize
from ocricr.pipeline.registration import apply
from synthgen.config import load_config
from synthgen.fill import Pen
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_item
from synthgen.scan import PROFILES, scan
from synthgen.template import FormBundle, load_bundle
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"


@cache
def bundle() -> FormBundle:
    return load_bundle(DEMO)


@cache
def template(page: int) -> np.ndarray:
    return normalize(
        np.asarray(Image.open(DEMO / "template" / f"page-{page}.png").convert("L")), 300
    )


@cache
def scanned(page_no: int) -> tuple[Image.Image, np.ndarray, np.ndarray]:
    """A filled page scanned at 200 DPI: (RGB original, normalized grey, true mm -> px)."""
    item = generate_item(bundle(), load_config(DEMO / "synth.yaml"), 3, 5, make_writer(1, 5))
    page = next(p for p in item.pages if p.form_page == page_no)
    damage = replace(PROFILES["typical"], rotation_sd_deg=3.0)
    result = scan(page.image, page.dpi, damage, np.random.default_rng(9), dpi=200)
    truth = result.matrix @ np.asarray(page.homography)
    gray = np.asarray(result.image.convert("L"))
    return result.image.convert("RGB"), normalize(gray, 200), truth


def shifted(h: np.ndarray, dx_mm: float, dy_mm: float) -> np.ndarray:
    moved: np.ndarray = h @ np.array([[1, 0, dx_mm], [0, 1, dy_mm], [0, 0, 1.0]])
    return moved


def field(name: str) -> FieldDef:
    return next(f for f in bundle().form.fields if f.name == name)


def corners(rect: Rect, margin: float) -> np.ndarray:
    x0, y0, x1, y1 = rect.x - margin, rect.y - margin, rect.right + margin, rect.bottom + margin
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])


def test_a_crop_is_the_region_plus_margin_at_300_dpi_and_keeps_colour() -> None:
    original, gray, truth = scanned(1)
    f = field("father_name")
    crop = crop_field(original, gray, template(1), 300.0, truth, f.region)
    px = CROP_DPI / 25.4
    expected = (
        round((f.region.width + 2 * MARGIN_MM) * px),
        round((f.region.height + 2 * MARGIN_MM) * px),
    )
    assert crop.image.size == expected
    assert crop.image.mode == "RGB"
    assert crop.gray.shape == crop.template.shape == (expected[1], expected[0])
    assert not crop.outside_scan


def test_the_quad_is_where_the_field_is_on_the_page() -> None:
    original, gray, truth = scanned(1)
    for f in bundle().form.fields:
        if f.page != 1:
            continue
        crop = crop_field(original, gray, template(1), 300.0, truth, f.region)
        expected = apply(truth, corners(f.region, MARGIN_MM))
        error_px = np.hypot(*(np.asarray(crop.quad) - expected).T).max()
        assert error_px * 25.4 / 200 < 0.15, f.name


@pytest.mark.parametrize(("dx", "dy"), [(0.3, 0.0), (0.0, -0.3), (-0.25, 0.25)])
def test_refinement_takes_back_a_small_misregistration(dx: float, dy: float) -> None:
    original, gray, truth = scanned(1)
    for name in ("father_name", "nid_number", "applicant_signature"):
        f = field(name)
        crop = crop_field(original, gray, template(1), 300.0, shifted(truth, dx, dy), f.region)
        assert crop.shift_mm == pytest.approx((-dx, -dy), abs=0.12), name


def test_refinement_leaves_a_well_registered_crop_alone() -> None:
    original, gray, truth = scanned(2)
    for f in bundle().form.fields:
        if f.page != 2:
            continue
        crop = crop_field(original, gray, template(2), 300.0, truth, f.region)
        assert max(abs(v) for v in crop.shift_mm) <= 0.1, f.name


def test_a_field_beyond_the_scan_is_flagged() -> None:
    original, gray, truth = scanned(1)
    f = field("father_name")
    away = shifted(truth, -f.region.x - 5.0, 0.0)  # the page moved 5 mm past its left edge
    crop = crop_field(original, gray, template(1), 300.0, away, f.region)
    assert crop.outside_scan
    assert crop.shift_mm == (0.0, 0.0)  # nothing to align with


def test_presence_fields_can_keep_a_higher_scan_resolution() -> None:
    original, gray, truth = scanned(1)
    f = field("applicant_photo")
    crop = crop_field(original, gray, template(1), 300.0, truth, f.region, dpi=400.0)
    assert crop.dpi == 400.0
    assert crop.image.size[0] == round((f.region.width + 2 * MARGIN_MM) * 400 / 25.4)


def test_the_picture_reaches_up_to_the_next_field_but_not_into_it() -> None:
    fields = bundle().form.fields
    assert headroom_mm(field("monthly_income"), fields) == pytest.approx(6.0)
    assert headroom_mm(field("branch_name"), fields) == HEADROOM_MM  # nothing above it
    for name in ("applicant_photo", "applicant_signature", "gender", "kyc_verified"):
        assert headroom_mm(field(name), fields) == MARGIN_MM  # no written value to correct
    for f in fields:
        seen = Rect(
            x=f.region.x,
            y=f.region.y - headroom_mm(f, fields),
            width=f.region.width,
            height=f.region.height,
        )
        for other in fields:
            if other.page != f.page or other.region.y >= f.region.y:
                continue
            beside = other.region.x >= seen.right or other.region.right <= seen.x
            assert beside or other.region.bottom <= seen.y + 1e-6, (f.name, other.name)


def test_a_field_touching_the_one_above_keeps_the_usual_margin() -> None:
    f = field("monthly_income")
    tight = f.region.model_copy(update={"y": f.region.y - f.region.height - 0.5})
    above = f.model_copy(update={"name": "above", "region": tight})
    assert headroom_mm(f, [f, above]) == MARGIN_MM


@pytest.mark.parametrize("seed", range(5))
def test_a_correction_written_above_the_box_is_in_the_operators_picture(seed: int) -> None:
    f = field("monthly_income")
    blank = Image.open(DEMO / "template" / "page-1.png").convert("L")
    corrected = blank.copy()
    first = Rect(x=f.region.x, y=f.region.y, width=8.0, height=f.region.height)
    pen = Pen(corrected, 300, make_writer(1, seed), np.random.default_rng(seed))
    pen.boxes("1", [first], fix=(0, "7", "strike"))
    truth = np.diag([300 / 25.4, 300 / 25.4, 1.0])
    pages = [(page, normalize(np.asarray(page), 300)) for page in (blank, corrected)]

    def ink(above_mm: float | None) -> int:
        before, after = (
            np.asarray(
                crop_field(
                    page, gray, template(1), 300.0, truth, f.region, above_mm=above_mm
                ).image,
                np.int16,
            )
            for page, gray in pages
        )
        return int((before - after > 60).sum())

    drawn = np.asarray(blank, np.int16) - np.asarray(corrected, np.int16) > 60
    assert ink(headroom_mm(f, bundle().form.fields)) >= 0.99 * drawn.sum()
    assert ink(None) < 0.9 * drawn.sum()  # the margin alone cuts it off


def test_the_recognizer_reads_the_same_pixels_with_or_without_headroom() -> None:
    original, gray, truth = scanned(1)
    for f in bundle().form.fields:
        if f.page != 1:
            continue
        plain = crop_field(original, gray, template(1), 300.0, truth, f.region)
        above = headroom_mm(f, bundle().form.fields)
        crop = crop_field(original, gray, template(1), 300.0, truth, f.region, above_mm=above)
        assert np.array_equal(crop.gray, plain.gray)
        assert np.array_equal(crop.template, plain.template)
        assert (crop.quad, crop.shift_mm, crop.margin_mm) == (
            plain.quad,
            plain.shift_mm,
            plain.margin_mm,
        )
        # The operator's picture is the usual crop with the strip on top.
        height = plain.image.height
        shown = np.asarray(crop.image, np.int16)[-height:]
        assert np.abs(shown - np.asarray(plain.image, np.int16)).max() <= 1, f.name
