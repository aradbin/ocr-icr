"""Registration of a form page to its template (Phase 1 plan §5.7; ADR 0024).

Result: a homography from template millimetres to scan pixels (ADR 0006), and a quality score.

1. **Start.** From the form's corner marks when at least two are found near where the scan's
   resolution and QA skew predict them (ADR 0018 method). Otherwise: rotate by the QA skew, scale
   by the resolution, and find the offset by phase correlation.
2. **Refine** against the template's pixels: Gauss-Newton on a projective transform, on blurred,
   normalized images at 50 then 100 DPI. Residuals are damped, so handwriting (present on the scan,
   absent from the template) barely pulls the fit.
3. **Quality:** the share of the template's printed-line pixels that land on dark scan pixels
   within 0.5 mm. Corner-mark residuals add a second check when three or more marks were found.

NumPy and Pillow only. On synthetic scans this beat feature matching with OpenCV or scikit-image
by a wide margin (ADR 0024).
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageFilter

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import PageDef
from ocricr.pipeline.quality import Gray

type Matrix = NDArray[np.float64]
type Floats = NDArray[np.float32]

LEVELS: Final = (25.0, 50.0, 100.0)
"""Working resolutions (DPI) of the coarse-to-fine refinement."""
MARK_SEARCH_MM: Final = 15.0
MARK_FIND_SHARE: Final = 0.8
"""The solid box searched for is this share of the mark's printed size."""
MARK_SIZE_TOLERANCE: Final = 0.2
"""A found mark's measured width and height must be within this share of its printed size."""
LINE_TOLERANCE_MM: Final = 0.5
AGREEMENT_GRID: Final = 3
"""Agreement is judged in each cell of a 3x3 grid over the page; the worst cell counts."""
MIN_CELL_LINES: Final = 0.02
"""Cells holding less than this share of the page's printed lines are not judged on their own."""
MIN_AGREEMENT: Final = 0.92
"""Worst-region template-line agreement needed to accept a registration. Provisional (ADR 0024):
on synthetic scans correct registrations score 0.947 or more, the same pages misaligned by 1-2 mm
0.862 or less. The plan's initial 0.85 accepted such misalignments. Approved 2026-11-26;
calibrated on real scans in 1b."""
MAX_MARK_RESIDUAL_MM: Final = 0.5


class AlignMethod(StrEnum):
    CORNER_MARKS = "corner_marks"
    DIRECT = "direct"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class Registration:
    homography: Matrix
    """Template millimetres → scan pixels (3x3)."""
    method: AlignMethod
    marks_found: int
    agreement: float
    mark_residual_mm: float | None
    measured_dpi: float
    accepted: bool


# ---------------------------------------------------------------- helpers


def _scale(factor: float) -> Matrix:
    return np.diag([factor, factor, 1.0])


def _resize(gray: Gray, factor: float) -> Floats:
    h, w = gray.shape
    size = (max(1, round(w * factor)), max(1, round(h * factor)))
    resized = Image.fromarray(gray, "L").resize(size, Image.Resampling.BOX)
    return np.asarray(resized, dtype=np.float32)


def _blur(image: Floats, sigma: float) -> Floats:
    u8 = np.clip(image, 0, 255).astype(np.uint8)
    blurred = Image.fromarray(u8, "L").filter(ImageFilter.GaussianBlur(sigma))
    return np.asarray(blurred, dtype=np.float32)


def warp_to_template(
    image: Floats, h_tpl_to_img: Matrix, shape: tuple[int, int], fill: float = 255.0
) -> Floats:
    """Resample ``image`` into the template frame: output (x, y) reads ``image`` at H·(x, y)."""
    h = h_tpl_to_img / h_tpl_to_img[2, 2]
    out = Image.fromarray(image.astype(np.float32), "F").transform(
        (shape[1], shape[0]),
        Image.Transform.PERSPECTIVE,
        tuple(float(v) for v in h.ravel()[:8]),
        resample=Image.Resampling.BILINEAR,
        fillcolor=fill,
    )
    return np.asarray(out, dtype=np.float32)


def _standardize(a: Floats) -> Floats:
    result: Floats = (a - a.mean()) / (a.std() + 1e-6)
    return result


def _phase_shift(a: Floats, b: Floats) -> tuple[float, float, float]:
    """(dx, dy, peak) with a(x) ≈ b(x - d), by phase correlation; a higher peak is a better fit."""
    fa, fb = np.fft.fft2(a - a.mean()), np.fft.fft2(b - b.mean())
    cross = fa * np.conj(fb)
    cross /= np.abs(cross) + 1e-9
    corr = np.fft.ifft2(cross).real
    dy, dx = (int(v) for v in np.unravel_index(int(np.argmax(corr)), corr.shape))
    h, w = a.shape
    peak = float(corr[dy, dx])
    return float(dx - w if dx > w // 2 else dx), float(dy - h if dy > h // 2 else dy), peak


def apply(h: Matrix, points: NDArray[np.float64]) -> NDArray[np.float64]:
    pts = np.hstack([points, np.ones((len(points), 1))]) @ h.T
    result: NDArray[np.float64] = pts[:, :2] / pts[:, 2:3]
    return result


# ---------------------------------------------------------------- corner marks


def _box_sum(mask: NDArray[np.bool_], size: int) -> NDArray[np.int64]:
    integral = np.pad(mask.astype(np.int64).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    result: NDArray[np.int64] = (
        integral[size:, size:]
        - integral[:-size, size:]
        - integral[size:, :-size]
        + integral[:-size, :-size]
    )
    return result


def find_mark(
    scan: Gray, centre: tuple[float, float], size_px: int, search_px: int
) -> tuple[float, float] | None:
    """Centre of a solid dark square of about ``size_px`` near ``centre``, or None."""
    height, width = scan.shape
    cx, cy = centre
    x0, y0 = max(0, int(cx - search_px)), max(0, int(cy - search_px))
    x1, y1 = min(width, int(cx + search_px)), min(height, int(cy + search_px))
    if x1 - x0 <= size_px or y1 - y0 <= size_px or size_px < 2:
        return None
    dark = scan[y0:y1, x0:x1] < 110
    sums = _box_sum(dark, size_px)
    row, col = (int(v) for v in np.unravel_index(int(np.argmax(sums)), sums.shape))
    if sums[row, col] < 0.85 * size_px * size_px:
        return None  # nothing solid enough: missing, cut off or covered
    pad = size_px // 2
    by0, bx0 = max(0, row - pad), max(0, col - pad)
    window = dark[by0 : row + size_px + pad, bx0 : col + size_px + pad]
    # Centre from the square's extent in each direction, so strokes beside it (a stamp, a
    # signature) barely move it: they cover far less of a row or column than the square does.
    x_run = _run(window.sum(axis=0), col - bx0 + size_px // 2, size_px)
    y_run = _run(window.sum(axis=1), row - by0 + size_px // 2, size_px)
    expected = size_px / MARK_FIND_SHARE
    for first, last in (x_run, y_run):
        if abs(last - first + 1 - expected) > MARK_SIZE_TOLERANCE * expected:
            return None  # cut off at the scan's edge, or merged with other ink: unreliable
    return x0 + bx0 + (x_run[0] + x_run[1]) / 2, y0 + by0 + (y_run[0] + y_run[1]) / 2


def _run(profile: NDArray[np.int64], inside: int, size_px: int) -> tuple[int, int]:
    """First and last index of the run of entries of at least half the square, around ``inside``."""
    solid = profile >= size_px // 2
    first = last = min(max(inside, 0), len(profile) - 1)
    while first > 0 and solid[first - 1]:
        first -= 1
    while last < len(profile) - 1 and solid[last + 1]:
        last += 1
    return first, last


def fit_transform(src: Sequence[tuple[float, float]], dst: Sequence[tuple[float, float]]) -> Matrix:
    """Homography (4+ points), affine (3) or similarity (2) from ``src`` to ``dst``."""
    s, d = np.asarray(src, dtype=np.float64), np.asarray(dst, dtype=np.float64)
    if len(s) >= 4:
        rows = []
        for (x, y), (u, v) in zip(s, d, strict=True):
            rows.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
            rows.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
        _, _, vt = np.linalg.svd(np.asarray(rows))
        h: Matrix = vt[-1].reshape(3, 3)
        normalized: Matrix = h / h[2, 2]
        return normalized
    if len(s) == 3:
        a = np.hstack([s, np.ones((3, 1))])
        solution = np.linalg.lstsq(a, d, rcond=None)[0].T
        return np.vstack([solution, [0.0, 0.0, 1.0]])
    rows, rhs = [], []
    for (x, y), (u, v) in zip(s, d, strict=True):
        rows += [[x, -y, 1, 0], [y, x, 0, 1]]
        rhs += [u, v]
    a_, b_, tx, ty = np.linalg.lstsq(np.asarray(rows), np.asarray(rhs), rcond=None)[0]
    return np.array([[a_, -b_, tx], [b_, a_, ty], [0.0, 0.0, 1.0]])


def predicted(page: PageDef, scan_shape: tuple[int, int], dpi: float, skew: float) -> Matrix:
    """Template mm → scan px from resolution and skew alone, page centred on the scan."""
    theta = np.deg2rad(skew)
    c, s = np.cos(theta), np.sin(theta)
    px = dpi / 25.4
    linear = np.array([[c, -s], [s, c]]) * px
    page_centre = np.array([page.size_mm.width / 2, page.size_mm.height / 2])
    scan_centre = np.array([scan_shape[1] / 2, scan_shape[0] / 2])
    return np.vstack(
        [np.hstack([linear, (scan_centre - linear @ page_centre)[:, None]]), [0, 0, 1]]
    )


COARSE_DPI: Final = 50.0
COARSE_SCALES: Final = (0.95, 0.975, 1.0, 1.025, 1.05)
"""Scale search around the file's resolution before marks are looked for (ADR 0024)."""


def coarse(scan: Gray, dpi: float, template: Gray, template_dpi: float, guess: Matrix) -> Matrix:
    """Improve the predicted transform: for each scale the best shift (phase correlation), then
    the candidate whose warped scan correlates best with the template."""
    t_small = _resize(template, COARSE_DPI / template_dpi)
    s_small = _resize(scan, COARSE_DPI / dpi)
    centre = np.array([t_small.shape[1] / 2, t_small.shape[0] / 2])
    base = _scale(COARSE_DPI / dpi) @ guess @ _scale(25.4 / COARSE_DPI)
    reference = _standardize(_blur(t_small, 1.0))

    def score(h: Matrix) -> float:
        warped = _standardize(_blur(warp_to_template(s_small, h, t_small.shape), 1.0))
        return float((warped * reference).mean())

    best: tuple[float, Matrix] = (score(base), base)
    for factor in COARSE_SCALES:
        # scale about the template's centre, then the best shift for that scale
        about = np.array(
            [
                [factor, 0, (1 - factor) * centre[0]],
                [0, factor, (1 - factor) * centre[1]],
                [0, 0, 1],
            ]
        )
        h = base @ about
        dx, dy, _ = _phase_shift(warp_to_template(s_small, h, t_small.shape), t_small)
        h = h @ np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]])
        candidate = score(h)
        if candidate > best[0]:
            best = (candidate, h)
    return _scale(dpi / COARSE_DPI) @ best[1] @ _scale(COARSE_DPI / 25.4)


def locate_marks(
    scan: Gray, page: PageDef, guess: Matrix, dpi: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Corner marks found near their predicted positions: (template mm, scan px) pairs."""
    src, dst = [], []
    px = dpi / 25.4
    for anchor in page.anchors:
        if anchor.kind != "corner_mark":
            continue
        r = anchor.region
        centre_mm = (r.x + r.width / 2, r.y + r.height / 2)
        ((cx, cy),) = apply(guess, np.array([centre_mm]))
        hit = find_mark(
            scan,
            (cx, cy),
            round(min(r.width, r.height) * px * MARK_FIND_SHARE),
            round(MARK_SEARCH_MM * px),
        )
        if hit is not None:
            src.append(centre_mm)
            dst.append(hit)
    return src, dst


# ---------------------------------------------------------------- refinement


def _refine(template: Floats, scan: Floats, h: Matrix, iterations: int) -> Matrix:
    """Gauss-Newton on 8 projective parameters; damped residuals ignore handwriting."""
    reference = _standardize(_blur(template, 1.0))
    source = _blur(scan, 1.0)
    height, width = template.shape
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    for _ in range(iterations):
        warped = _standardize(warp_to_template(source, h, template.shape))
        error = warped - reference
        gy, gx = np.gradient(warped)
        den = h[2, 0] * xs + h[2, 1] * ys + h[2, 2]
        u = (h[0, 0] * xs + h[0, 1] * ys + h[0, 2]) / den
        v = (h[1, 0] * xs + h[1, 1] * ys + h[1, 2]) / den
        gxd, gyd = gx / den, gy / den
        proj = gxd * u + gyd * v
        jac = np.stack(
            [gxd * xs, gxd * ys, gxd, gyd * xs, gyd * ys, gyd, -proj * xs, -proj * ys], -1
        ).reshape(-1, 8)
        weights = np.minimum(1.0, 1.0 / (np.abs(error) + 1e-6)).reshape(-1)
        weighted = jac * weights[:, None]
        step = np.linalg.solve(
            weighted.T @ jac + 1e-6 * np.eye(8), -(weighted.T @ error.reshape(-1))
        )
        h = h + np.append(step, 0.0).reshape(3, 3)
        if max(abs(step[2]), abs(step[5])) < 0.01:
            break
    return h


def agreement(
    template: Gray,
    scan: Gray,
    h_tpl_px_to_scan_px: Matrix,
    dpi: float,
    ignore_mm: Sequence[Rect] = (),
) -> float:
    """Share of the template's printed-line pixels that fall on dark scan pixels (0.5 mm slack),
    in the worst region of the page: every field must be aligned, not the page on average.

    Not judged: ``ignore_mm`` regions (corner marks, which have their own residual check), and
    lines that fall outside the scanned area (a field there is a cropping problem, not an
    alignment one)."""
    lines = template < 128
    px = dpi / 25.4
    for region in ignore_mm:
        x0, y0 = max(0, round((region.x - 1) * px)), max(0, round((region.y - 1) * px))
        x1, y1 = (
            round((region.x + region.width + 1) * px),
            round((region.y + region.height + 1) * px),
        )
        lines[y0:y1, x0:x1] = False
    covered = np.ones(scan.shape, dtype=np.float32)
    lines &= warp_to_template(covered, h_tpl_px_to_scan_px, template.shape, fill=0.0) > 0.99
    total = int(lines.sum())
    if total == 0:
        return 0.0
    warped = warp_to_template(scan.astype(np.float32), h_tpl_px_to_scan_px, template.shape)
    dark = warped < 170
    reach = max(1, round(LINE_TOLERANCE_MM * dpi / 25.4))
    grown = dark.copy()
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            grown |= np.roll(np.roll(dark, dy, axis=0), dx, axis=1)
    height, width = lines.shape
    rows = np.linspace(0, height, AGREEMENT_GRID + 1).astype(int)
    cols = np.linspace(0, width, AGREEMENT_GRID + 1).astype(int)
    scores = [float(grown[lines].mean())]
    for r0, r1 in itertools.pairwise(rows):
        for c0, c1 in itertools.pairwise(cols):
            cell = lines[r0:r1, c0:c1]
            if cell.sum() >= MIN_CELL_LINES * total:
                scores.append(float(grown[r0:r1, c0:c1][cell].mean()))
    return round(min(scores), 4)


def alignment_score(
    scan: Gray, dpi: float, template: Gray, template_dpi: float, page: PageDef, mm_to_px: Matrix
) -> float:
    """``agreement`` of a template-mm → scan-px transform, at the finest working resolution."""
    check_dpi = LEVELS[-1]
    return agreement(
        _resize(template, check_dpi / template_dpi).astype(np.uint8),
        _resize(scan, check_dpi / dpi).astype(np.uint8),
        _scale(check_dpi / dpi) @ mm_to_px @ _scale(25.4 / check_dpi),
        check_dpi,
        [a.region for a in page.anchors if a.kind == "corner_mark"],
    )


def register(
    scan: Gray, dpi: float, skew: float, template: Gray, template_dpi: float, page: PageDef
) -> Registration:
    """Register a normalized scan page to its normalized template page."""
    guess = coarse(scan, dpi, template, template_dpi, predicted(page, scan.shape, dpi, skew))
    src, dst = locate_marks(scan, page, guess, dpi)
    if len(src) >= 2:
        start, method = fit_transform(src, dst), AlignMethod.CORNER_MARKS
    else:
        start, method = guess, AlignMethod.DIRECT
    h: Matrix | None = None
    for level in LEVELS:
        t_small = _resize(template, level / template_dpi)
        s_small = _resize(scan, level / dpi)
        # template level px → mm → scan px → scan level px
        to_level = _scale(level / dpi) @ start @ _scale(25.4 / level)
        if h is None:
            h = _refine(t_small, s_small, to_level, iterations=25)
        else:
            h = _scale(2.0) @ h @ _scale(0.5)
            h = _refine(t_small, s_small, h, iterations=30)
        start = _scale(dpi / level) @ h @ _scale(level / 25.4)
    mm_to_px = start / start[2, 2]
    score = alignment_score(scan, dpi, template, template_dpi, page, mm_to_px)
    residual = None
    if len(src) >= 3:
        errors = apply(mm_to_px, np.asarray(src)) - np.asarray(dst)
        residual = round(float(np.hypot(errors[:, 0], errors[:, 1]).max()) * 25.4 / dpi, 3)
    linear = mm_to_px[:2, :2]
    measured_dpi = round(float(np.sqrt(abs(np.linalg.det(linear)))) * 25.4, 1)
    accepted = score >= MIN_AGREEMENT and (residual is None or residual <= MAX_MARK_RESIDUAL_MM)
    return Registration(mm_to_px, method, len(src), score, residual, measured_dpi, accepted)
