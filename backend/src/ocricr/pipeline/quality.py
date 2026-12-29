"""Image quality checks and preprocessing of decoded pages (Phase 1 plan §5.5; ADR 0035).

Pure functions on 8-bit grayscale arrays, so they are easy to test and benchmark.

**QA** rejects a page only for capture-standard violations (BUILD_PLAN §2.4): below 200 DPI, or a
1-bit bitonal scan unless the installation accepts those (``accept_bitonal``). A blank page (duplex
back) is kept but not processed. Everything else (low resolution, unknown resolution, skew, blur,
content at the edge) is a warning, because a person can still read such a page.

**Preprocessing** produces the page that identification and registration work on: background
flattened (uneven lighting, paper tone) and contrast stretched. There is no binarization. Operators'
crops always come from the original pixels, so preprocessing can never hide ink.

Thresholds start from synthetic scans (``synthgen``) and are recalibrated on real scans in 1b.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

WORK_DPI: Final = 100.0
"""Resolution for skew, ink and edge measurements: plenty for page-level structure, and fast."""
BLUR_DPI: Final = 150.0
"""Blur is measured at a fixed resolution so scores compare across scan resolutions."""
ASSUMED_DPI: Final = 300.0

BITONAL: Final = "bitonal_scan"

type Gray = NDArray[np.uint8]


class QaOutcome(StrEnum):
    CHECKED = "checked"
    REJECTED = "rejected"
    BLANK = "blank"


@dataclass(frozen=True, slots=True)
class QaThresholds:
    reject_below_dpi: float = 200.0
    warn_below_dpi: float = 300.0
    accept_bitonal: bool = False
    """Let 1-bit scans through with the warning ``bitonal_scan`` instead of refusing them."""
    blank_ink_ratio: float = 0.0015
    """Share of ink pixels below which a page counts as blank."""
    skew_warn_degrees: float = 5.0
    blur_warn_score: float = 0.2
    """Edge sharpness below which a page is flagged as blurred (see ``blur_score``): a Gaussian
    blur of about 1.3 px at 300 DPI on synthetic scans."""
    edge_ink_share: float = 0.3
    """Share of an edge's length covered by ink above which content may be cut off."""


DEFAULT_THRESHOLDS: Final = QaThresholds()


@dataclass(frozen=True, slots=True)
class QaResult:
    outcome: QaOutcome
    reason: str | None
    warnings: tuple[str, ...]
    dpi: float | None
    skew_degrees: float
    blur_score: float
    ink_ratio: float
    extra: dict[str, float] = field(default_factory=dict)


def resample(gray: Gray, dpi: float, target: float) -> Gray:
    scale = target / dpi
    if abs(scale - 1.0) < 0.01:
        return gray
    height, width = gray.shape
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    resized = Image.fromarray(gray, "L").resize(size, Image.Resampling.BOX)
    return np.asarray(resized, dtype=np.uint8)


def _ink_mask(work: Gray) -> tuple[NDArray[np.bool_], float]:
    """Ink: clearly darker than the paper. Returns the mask and the paper level."""
    paper = float(np.percentile(work, 95))
    return work < paper - max(40.0, paper * 0.25), paper


def _border(mask: NDArray[np.bool_], width: int) -> NDArray[np.bool_]:
    inner = mask.copy()
    inner[:width, :] = False
    inner[-width:, :] = False
    inner[:, :width] = False
    inner[:, -width:] = False
    return inner


def estimate_skew(ink: NDArray[np.bool_], *, limit: float = 15.0) -> float:
    """Page rotation in degrees, positive = clockwise on screen (projection profiles).

    The rotation that makes text lines and box rules horizontal gives the most peaked
    row-projection of the ink. Coarse search over ±``limit`` degrees, then a fine one.
    """
    ys, xs = np.nonzero(ink)
    if len(ys) < 50:
        return 0.0
    if len(ys) > 40_000:
        pick = np.random.default_rng(0).choice(len(ys), 40_000, replace=False)
        ys, xs = ys[pick], xs[pick]
    y = ys.astype(np.float64)
    x = xs.astype(np.float64) - xs.mean()

    def sharpness(degrees: float) -> float:
        a = np.deg2rad(degrees)
        rows = np.round(y * np.cos(a) - x * np.sin(a)).astype(np.int64)
        counts = np.bincount(rows - rows.min())
        return float(np.dot(counts, counts))

    coarse = np.arange(-limit, limit + 1e-9, 0.5)
    best = float(coarse[np.argmax([sharpness(a) for a in coarse])])
    fine = np.arange(best - 0.5, best + 0.5 + 1e-9, 0.05)
    return round(float(fine[np.argmax([sharpness(a) for a in fine])]), 2)


def blur_score(gray: Gray, dpi: float) -> float:
    """Edge sharpness at 150 DPI: strongest Laplacian responses relative to the ink contrast.

    About 0.35-0.4 for a sharp synthetic scan at 200-400 DPI, 0.17 at a 1.5 px Gaussian blur;
    whitespace does not dilute it, because only the strongest edges count.
    """
    work = resample(gray, dpi, BLUR_DPI).astype(np.float64)
    if work.shape[0] < 3 or work.shape[1] < 3:
        return 0.0
    lap = np.abs(
        4 * work[1:-1, 1:-1] - work[:-2, 1:-1] - work[2:, 1:-1] - work[1:-1, :-2] - work[1:-1, 2:]
    )
    contrast = float(np.percentile(work, 95) - np.percentile(work, 1))
    if contrast < 20:
        return 0.0
    return round(float(np.percentile(lap, 99.7)) / (4 * contrast), 3)


def _edge_coverage(ink: NDArray[np.bool_], band: int) -> float:
    """Largest share of an edge's length with ink within ``band`` pixels of that edge."""
    sides = [
        ink[:band, :].any(axis=0),
        ink[-band:, :].any(axis=0),
        ink[:, :band].any(axis=1),
        ink[:, -band:].any(axis=1),
    ]
    return max(float(s.mean()) for s in sides)


def assess(
    gray: Gray, dpi: float | None, source_bits: int, thresholds: QaThresholds = DEFAULT_THRESHOLDS
) -> QaResult:
    warnings: list[str] = []
    effective = dpi if dpi is not None else ASSUMED_DPI
    if dpi is None:
        warnings.append("resolution_unknown")
    work = resample(gray, effective, WORK_DPI)
    ink, _paper = _ink_mask(work)
    margin = max(1, round(3 * WORK_DPI / 25.4))  # ignore 3 mm of scanner edge shadow
    inner_ink = _border(ink, margin)
    ink_ratio = round(float(inner_ink.mean()), 5)
    skew = estimate_skew(inner_ink)
    blur = blur_score(gray, effective)
    edge = _edge_coverage(ink, max(1, round(1 * WORK_DPI / 25.4)))

    reason: str | None = None
    if source_bits == 1 and not thresholds.accept_bitonal:
        reason = BITONAL
    elif dpi is not None and dpi < thresholds.reject_below_dpi:
        reason = "resolution_too_low"
    if reason is not None:
        outcome = QaOutcome.REJECTED
    elif ink_ratio < thresholds.blank_ink_ratio:
        outcome = QaOutcome.BLANK
    else:
        outcome = QaOutcome.CHECKED
        if source_bits == 1:
            warnings.append(BITONAL)
        if dpi is not None and dpi < thresholds.warn_below_dpi:
            warnings.append("resolution_low")
        if abs(skew) > thresholds.skew_warn_degrees:
            warnings.append("skewed")
        if blur < thresholds.blur_warn_score:
            warnings.append("blurred")
        if edge > thresholds.edge_ink_share:
            warnings.append("content_at_edge")
    return QaResult(outcome, reason, tuple(warnings), dpi, skew, blur, ink_ratio, {"edge": edge})


def normalize(gray: Gray, dpi: float | None) -> Gray:
    """Flatten the background (paper tone, uneven light) and stretch contrast. No binarization.

    The paper level is the 95th percentile of each ~8 mm block, then the brightest of each block's
    3x3 neighbourhood (so a block full of ink takes its neighbours' paper), smoothed and divided
    out.
    """
    effective = dpi if dpi is not None else ASSUMED_DPI
    block = max(8, round(8 * effective / 25.4))
    height, width = gray.shape
    rows, cols = -(-height // block), -(-width // block)
    padded = np.pad(gray, ((0, rows * block - height), (0, cols * block - width)), mode="edge")
    tiles = padded.reshape(rows, block, cols, block).transpose(0, 2, 1, 3).reshape(rows, cols, -1)
    paper = np.percentile(tiles, 95, axis=2)
    grown = np.pad(paper, 1, mode="edge")
    neighbourhood = np.max(
        [grown[dy : dy + rows, dx : dx + cols] for dy in range(3) for dx in range(3)], axis=0
    )
    background_small = Image.fromarray(np.clip(neighbourhood, 1, 255).astype(np.uint8), "L")
    background = np.asarray(
        background_small.resize((width, height), Image.Resampling.BILINEAR), dtype=np.float32
    )
    flat: NDArray[np.float32] = np.clip(
        gray.astype(np.float32) / np.maximum(background, 1.0) * 255.0, 0, 255
    )
    low, high = np.percentile(flat, (0.5, 99.5))
    if high - low < 10:
        return flat.astype(np.uint8)
    stretched: NDArray[np.float32] = (flat - low) * (255.0 / (high - low))
    result: Gray = np.clip(stretched, 0, 255).astype(np.uint8)
    return result
