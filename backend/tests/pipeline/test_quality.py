"""Page QA and preprocessing against synthetic scans with known damage (ADR 0035)."""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter

from ocricr.pipeline.quality import (
    DEFAULT_THRESHOLDS,
    QaOutcome,
    QaThresholds,
    assess,
    blur_score,
    normalize,
)
from synthgen.scan import PROFILES, scan

TEMPLATE = Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "template" / "page-1.png"
CLEAN = replace(PROFILES["none"], name="test")


@cache
def template() -> Image.Image:
    return Image.open(TEMPLATE).convert("L")


def scanned(
    seed: int = 1, dpi: int = 300, rotation_sd_deg: float = 0.0
) -> tuple[np.ndarray, float, float]:
    """(gray page, true skew, dpi) of the demo template scanned with a random rotation."""
    profile = replace(CLEAN, rotation_sd_deg=rotation_sd_deg)
    result = scan(template(), 300, profile, np.random.default_rng(seed), dpi=dpi)
    return np.asarray(result.image.convert("L")), result.skew_degrees, result.dpi


@pytest.mark.parametrize("seed", range(8))
def test_skew_matches_the_applied_rotation(seed: int) -> None:
    gray, truth, dpi = scanned(seed, rotation_sd_deg=4.0)
    assert assess(gray, dpi, 8).skew_degrees == pytest.approx(truth, abs=0.15)


def test_large_skew_is_a_warning_not_a_rejection() -> None:
    gray, truth, dpi = scanned(3, rotation_sd_deg=4.0)  # seed 3 rotates by about 8 degrees
    assert abs(truth) > DEFAULT_THRESHOLDS.skew_warn_degrees
    result = assess(gray, dpi, 8)
    assert (result.outcome, result.warnings) == (QaOutcome.CHECKED, ("skewed",))


def test_blur_score_falls_with_blur_and_flags_real_blur() -> None:
    gray, _, dpi = scanned()
    scores = []
    for sigma in (0.0, 0.5, 1.0, 2.0, 3.0):
        image = Image.fromarray(gray)
        if sigma:
            image = image.filter(ImageFilter.GaussianBlur(sigma))
        scores.append(blur_score(np.asarray(image), dpi))
    assert scores == sorted(scores, reverse=True)
    assert scores[1] > DEFAULT_THRESHOLDS.blur_warn_score  # slight softness is fine
    assert scores[3] < DEFAULT_THRESHOLDS.blur_warn_score
    blurred = np.asarray(Image.fromarray(gray).filter(ImageFilter.GaussianBlur(2.0)))
    assert "blurred" in assess(blurred, dpi, 8).warnings


def test_blur_score_does_not_depend_much_on_scan_resolution() -> None:
    scores = [blur_score(*scanned(dpi=dpi)[::2]) for dpi in (200, 300, 400)]
    assert max(scores) - min(scores) < 0.08


@pytest.mark.parametrize("profile", ["clean", "typical", "harsh"])
def test_blank_backs_are_recognized_in_any_scan_quality(profile: str) -> None:
    blank = Image.new("L", template().size, 255)
    result = scan(blank, 300, PROFILES[profile], np.random.default_rng(7), dpi=300)
    qa = assess(np.asarray(result.image.convert("L")), 300, 8)
    assert qa.outcome is QaOutcome.BLANK


def test_an_empty_printed_form_is_not_blank() -> None:
    gray, _, dpi = scanned()
    result = assess(gray, dpi, 8)
    assert result.outcome is QaOutcome.CHECKED
    assert result.ink_ratio > 10 * DEFAULT_THRESHOLDS.blank_ink_ratio


@pytest.mark.parametrize(
    ("dpi", "bits", "outcome", "reason", "warnings"),
    [
        (300.0, 1, QaOutcome.REJECTED, "bitonal_scan", ()),
        (150.0, 8, QaOutcome.REJECTED, "resolution_too_low", ()),
        (250.0, 8, QaOutcome.CHECKED, None, ("resolution_low",)),
        (None, 8, QaOutcome.CHECKED, None, ("resolution_unknown",)),
        (300.0, 8, QaOutcome.CHECKED, None, ()),
    ],
)
def test_capture_standard(
    dpi: float | None,
    bits: int,
    outcome: QaOutcome,
    reason: str | None,
    warnings: tuple[str, ...],
) -> None:
    gray, _, _ = scanned()
    result = assess(gray, dpi, bits)
    assert (result.outcome, result.reason, result.warnings) == (outcome, reason, warnings)


def test_content_running_off_the_edge_is_flagged() -> None:
    gray, _, dpi = scanned()
    cut = gray.copy()
    cut[:, :12] = 30  # a dark band along the left edge: the page was not fully scanned
    assert "content_at_edge" in assess(cut, dpi, 8).warnings


def test_normalize_flattens_lighting_and_keeps_ink() -> None:
    gray, _, dpi = scanned()
    _, width = gray.shape
    shade = np.linspace(1.0, 0.55, width, dtype=np.float32)[None, :]  # strong uneven light
    uneven = (gray.astype(np.float32) * shade).astype(np.uint8)
    flat = normalize(uneven, dpi)
    paper_before = [np.percentile(uneven[:, c : c + 200], 90) for c in (0, width - 200)]
    paper_after = [np.percentile(flat[:, c : c + 200], 90) for c in (0, width - 200)]
    assert abs(paper_before[0] - paper_before[1]) > 80
    assert abs(paper_after[0] - paper_after[1]) < 10
    ink = gray < 100
    assert np.median(flat[ink]) < 100  # dark strokes stay dark
    assert len(np.unique(flat)) > 32  # greyscale, not binarized


def test_normalize_survives_a_page_that_is_mostly_ink() -> None:
    dark = np.full((600, 400), 20, dtype=np.uint8)
    dark[:50, :] = 240
    assert normalize(dark, 300).shape == dark.shape


@pytest.mark.parametrize(
    ("dpi", "outcome", "reason", "warnings"),
    [
        (300.0, QaOutcome.CHECKED, None, ("bitonal_scan",)),
        (150.0, QaOutcome.REJECTED, "resolution_too_low", ()),  # the other rules still hold
    ],
)
def test_bitonal_scans_are_accepted_with_a_warning_where_configured(
    dpi: float, outcome: QaOutcome, reason: str | None, warnings: tuple[str, ...]
) -> None:
    gray, _, _ = scanned()
    result = assess(gray, dpi, 1, QaThresholds(accept_bitonal=True))
    assert (result.outcome, result.reason) == (outcome, reason)
    assert result.warnings == warnings
