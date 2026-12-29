"""Registration of a form page to its template (Phase 1 plan §5.7; ADR 0024).

Result: a homography from template millimetres to scan pixels (ADR 0006), and a quality score.

0. Position is judged on **lines and text** only (``fine_print``): shaded areas say little about it,
   and vanish in many black and white scans.
1. **Start.** Rotate by the QA skew, scale by the resolution, then search size, rotation and shift
   around that. Corner marks (ADR 0018 method), when at least two are found nearby and fit the
   print at least as well, replace it.
2. **Refine** by Gauss-Newton, coarse to fine: a similarity, then an affine, then a projective
   transform. Residuals are damped, so handwriting (present on the scan, absent from the template)
   barely pulls the fit. A fit no sheet of paper could have is dropped (``plausible``).
3. **Quality:** the share of the template's printed-line pixels that land on dark scan pixels
   within 0.5 mm, and that no region would fit clearly better elsewhere (``displacement``).
   Corner-mark residuals add a check when three or more marks were found.

NumPy and Pillow only. On synthetic scans this beat feature matching with OpenCV or scikit-image
by a wide margin (ADR 0024).
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum, StrEnum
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
SHIFT_SEARCH_MM: Final = 3.0
MAX_DISPLACEMENT_GAIN: Final = 1.08
"""Largest ``displacement`` accepted. Synthetic: 1.00 to 1.01 for correct fits, 1.17 or more for
pages 1 mm out of place, greyscale or black and white (ADR 0024 addendum)."""
GREY_INK: Final = 170
BLACK_AND_WHITE_INK: Final = 230
"""A pixel darker than this holds ink, at the finest working resolution."""
SOLID_MM: Final = 2.0
"""Dark areas wider than this both ways are shading, not lines or text."""
SIZE_RANGE: Final = (0.8, 1.2)
"""Smallest and largest plausible size of the print, against the size the file's DPI implies."""
MAX_DISTORTION: Final = 1.2
"""Largest plausible ratio between the print's sizes in different corners and directions. The
strongest synthetic keystone reaches 1.12."""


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


def fine_print(gray: Gray, dpi: float) -> Gray:
    """The page's lines and text at ``LEVELS[-1]`` DPI, without its solid areas: shaded bars,
    coloured strips, the scanner's dark margin. (A closing minus the page, on white.)

    Solid areas say little about position, yet outweigh the lines: a strip printed to the edge of
    the template ends early on a page printed smaller, and vanishes in many black and white
    scans."""
    small = Image.fromarray(gray, "L").resize(
        (
            max(1, round(gray.shape[1] * LEVELS[-1] / dpi)),
            max(1, round(gray.shape[0] * LEVELS[-1] / dpi)),
        ),
        Image.Resampling.BOX,
    )
    page = np.asarray(small)
    reach = round(SOLID_MM * LEVELS[-1] / 25.4 / 2)
    paper = _spread(_spread(page, reach, np.maximum), reach, np.minimum)
    result: Gray = 255 - (paper - page)
    return result


def _spread(image: Gray, reach: int, extreme: np.ufunc) -> Gray:
    """Largest or smallest value within ``reach`` pixels, in a square around each pixel."""
    size = 2 * reach + 1
    out = np.pad(image, reach, mode="edge")
    for _ in range(2):  # rows, then (transposed) columns
        width = 1
        while width < size:  # windows double until they are wide enough
            step = min(width, size - width)
            out = extreme(out[step:], out[:-step])
            width += step
        out = out.T
    return out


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


def _spectrum(a: Floats) -> NDArray[np.complex64]:
    result: NDArray[np.complex64] = np.fft.rfft2(a - a.mean())
    return result


def _phase_shift(a: Floats, b_spectrum: NDArray[np.complex64]) -> tuple[float, float]:
    """(dx, dy) with a(x) ≈ b(x - d), by phase correlation, given ``b``'s ``_spectrum``."""
    cross = _spectrum(a) * np.conj(b_spectrum)
    cross /= np.abs(cross) + 1e-9
    corr = np.fft.irfft2(cross, a.shape)
    dy, dx = (int(v) for v in np.unravel_index(int(np.argmax(corr)), corr.shape))
    h, w = a.shape
    return float(dx - w if dx > w // 2 else dx), float(dy - h if dy > h // 2 else dy)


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
COARSE_SCALES: Final = (0.9, 0.925, 0.95, 0.975, 1.0, 1.025, 1.05)
"""Scale search around the file's resolution before marks are looked for (ADR 0024). Printing
"to fit" shrinks a form to about 94%."""
COARSE_STEPS: Final = ((0.0125, 0.4), (0.00625, 0.2))
"""Then steps in scale and rotation (degrees) around the best: half a percent off is already
0.7 mm at the page's edge, near the reach of the fine fit on dense text."""


def _match(reference: Floats, scan: Floats, h: Matrix) -> float:
    """Correlation of the warped scan with ``reference`` (blurred and standardized)."""
    warped = _standardize(_blur(warp_to_template(scan, h, reference.shape), 1.0))
    return float((warped * reference).mean())


def coarse(scan: Gray, dpi: float, template: Gray, template_dpi: float, guess: Matrix) -> Matrix:
    """Improve the predicted transform: for each scale the best shift (phase correlation), then
    the candidate whose warped scan correlates best with the template."""
    t_small = _resize(template, COARSE_DPI / template_dpi)
    s_small = _resize(scan, COARSE_DPI / dpi)
    centre = np.array([t_small.shape[1] / 2, t_small.shape[0] / 2])
    base = _scale(COARSE_DPI / dpi) @ guess @ _scale(25.4 / COARSE_DPI)
    reference = _standardize(_blur(t_small, 1.0))
    t_spectrum = _spectrum(t_small)

    def score(h: Matrix) -> float:
        return _match(reference, s_small, h)

    def candidate(size: float, turn: float) -> tuple[float, Matrix]:
        """Scaled and turned about the template's centre, at the best shift."""
        c, s = size * np.cos(np.deg2rad(turn)), size * np.sin(np.deg2rad(turn))
        linear = np.array([[c, -s], [s, c]])
        about = np.vstack([np.hstack([linear, (centre - linear @ centre)[:, None]]), [0, 0, 1]])
        h = base @ about
        dx, dy = _phase_shift(warp_to_template(s_small, h, t_small.shape), t_spectrum)
        h = h @ np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]])
        return score(h), h

    best: tuple[float, Matrix] = (score(base), base)
    size, turn = 1.0, 0.0
    trials = [(s, 0.0) for s in COARSE_SCALES]
    for step_size, step_turn in (*COARSE_STEPS, (0.0, 0.0)):
        for trial in trials:
            found = candidate(*trial)
            if found[0] > best[0]:
                best, (size, turn) = found, trial
        trials = [
            (size + i * step_size, turn + j * step_turn)
            for i in (-1, 0, 1)
            for j in (-1, 0, 1)
            if i or j
        ]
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


class _Model(Enum):
    """What the fit may change, as directions in the first 8 entries of the homography."""

    SIMILARITY = ((1, 0, 0, 0, 1), (0, -1, 0, 1, 0), (0, 0, 1), (0, 0, 0, 0, 0, 1))
    AFFINE = tuple((0,) * i + (1,) for i in range(6))
    PROJECTIVE = tuple((0,) * i + (1,) for i in range(8))

    @property
    def basis(self) -> Matrix:
        return np.array([(*row, *(0,) * (8 - len(row))) for row in self.value], dtype=np.float64).T


def plausible(mm_to_px: Matrix, page: PageDef, dpi: float) -> bool:
    """Whether the fit could be this page on paper: near its printed size at every page corner.

    A page with little print (a back cover) leaves the projective fit free to shrink or fold the
    blank part, and its few lines can then all land on something dark."""
    width, height = page.size_mm.width, page.size_mm.height
    found: list[float] = []
    for x, y in ((0.0, 0.0), (width, 0.0), (0.0, height), (width, height)):
        w = float(mm_to_px[2] @ (x, y, 1.0))
        if w <= 0:
            return False
        u, v = (mm_to_px[:2] @ (x, y, 1.0)) / w
        local = (mm_to_px[:2, :2] - np.outer((u, v), mm_to_px[2, :2])) / w
        if np.linalg.det(local) <= 0:
            return False
        found += [float(v) * 25.4 / dpi for v in np.linalg.svd(local, compute_uv=False)]
    return (
        min(found) >= SIZE_RANGE[0]
        and max(found) <= SIZE_RANGE[1]
        and max(found) <= MAX_DISTORTION * min(found)
    )


SETTLED_PX: Final = 0.03
"""The fit has settled when a step moves no page corner by more than this (working pixels)."""


def _refine(
    template: Floats, scan: Floats, h: Matrix, iterations: int, model: _Model = _Model.PROJECTIVE
) -> Matrix:
    """Gauss-Newton on the model's parameters, judged on and near the template's print. Damped
    residuals ignore handwriting."""
    basis = model.basis.astype(np.float32)
    soft = _blur(template, 1.0)
    reference = _standardize(soft)
    source = _blur(scan, 1.0)
    height, width = template.shape
    rows, cols = np.nonzero(_spread((soft < 250).astype(np.uint8), 3, np.maximum))
    ys, xs = rows.astype(np.float32), cols.astype(np.float32)
    corners = np.array([[0, 0], [width, 0], [0, height], [width, height]], dtype=np.float64)
    placed = apply(h, corners)
    for _ in range(iterations):
        warped = _standardize(warp_to_template(source, h, template.shape))
        error = (warped - reference)[rows, cols]
        slope_y, slope_x = np.gradient(warped)
        gy, gx = np.asarray(slope_y)[rows, cols], np.asarray(slope_x)[rows, cols]
        den = (h[2, 0] * xs + h[2, 1] * ys + h[2, 2]).astype(np.float32)
        u = (h[0, 0] * xs + h[0, 1] * ys + h[0, 2]) / den
        v = (h[1, 0] * xs + h[1, 1] * ys + h[1, 2]) / den
        gxd, gyd = gx / den, gy / den
        proj = gxd * u + gyd * v
        jac = (
            np.stack([gxd * xs, gxd * ys, gxd, gyd * xs, gyd * ys, gyd, -proj * xs, -proj * ys], -1)
            @ basis
        ).astype(np.float64)
        weighted = jac * np.minimum(1.0, 1.0 / (np.abs(error) + 1e-6))[:, None]
        step = basis @ np.linalg.solve(
            weighted.T @ jac + 1e-6 * np.eye(basis.shape[1]), -(weighted.T @ error)
        )
        h = h + np.append(step, 0.0).reshape(3, 3)
        before, placed = placed, apply(h, corners)
        if np.abs(placed - before).max() < SETTLED_PX:
            break
    return h


def agreement(
    template: Gray,
    scan: Gray,
    h_tpl_px_to_scan_px: Matrix,
    dpi: float,
    ignore_mm: Sequence[Rect] = (),
    ink: int = GREY_INK,
) -> float:
    """Share of the template's printed-line pixels that fall on dark scan pixels (0.5 mm slack),
    in the worst region of the page: every field must be aligned, not the page on average.

    Not judged: ``ignore_mm`` regions (corner marks, which have their own residual check), and
    lines that fall outside the scanned area (a field there is a cropping problem, not an
    alignment one). Scan pixels darker than ``ink`` count as dark."""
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
    dark = warped < ink
    reach = max(1, round(LINE_TOLERANCE_MM * dpi / 25.4))
    grown = dark.copy()
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            grown |= np.roll(np.roll(dark, dy, axis=0), dx, axis=1)
    scores = [float(grown[lines].mean())]
    scores += [float(grown[cell][lines[cell]].mean()) for cell in _judged_cells(lines)]
    return round(min(scores), 4)


def _judged_cells(lines: NDArray[np.bool_]) -> list[tuple[slice, slice]]:
    """The cells of the page's 3x3 grid that hold enough printed lines to be judged alone."""
    rows, cols = (np.linspace(0, n, AGREEMENT_GRID + 1).astype(int) for n in lines.shape)
    cells = [
        (slice(r0, r1), slice(c0, c1))
        for r0, r1 in itertools.pairwise(rows)
        for c0, c1 in itertools.pairwise(cols)
    ]
    least = MIN_CELL_LINES * int(lines.sum())
    return [cell for cell in cells if lines[cell].sum() >= max(1, least)]


def displacement(template_lines: Gray, scan_lines: Gray, h_tpl_px_to_scan_px: Matrix) -> float:
    """How much better some region's print would fit if it were moved, as a ratio: 1.0 when every
    region already fits best where it is (within ``LINE_TOLERANCE_MM``).

    Both images are ``fine_print``. Agreement alone cannot tell on densely printed forms, where a
    page 1 mm out of place still lands most of its lines on some other ink."""
    dpi, shape = LEVELS[-1], template_lines.shape
    near, far = round(LINE_TOLERANCE_MM * dpi / 25.4), round(SHIFT_SEARCH_MM * dpi / 25.4)
    source = scan_lines.astype(np.float32)
    covered = warp_to_template(np.ones_like(source), h_tpl_px_to_scan_px, shape, fill=0.0) > 0.99
    printed = np.where(covered, 255.0 - template_lines, 0.0)
    ink = np.pad(255.0 - _blur(warp_to_template(source, h_tpl_px_to_scan_px, shape), 1.0), far)
    shifts = np.arange(-far, far + 1)
    close = shifts[:, None] ** 2 + shifts[None, :] ** 2 <= near**2 + 1
    worst = 1.0
    for rows, cols in _judged_cells((template_lines < 128) & covered):
        cell = printed[rows, cols]
        around = ink[rows.start : rows.stop + 2 * far, cols.start : cols.stop + 2 * far]
        spectrum = np.conj(np.fft.rfft2(cell, around.shape)) * np.fft.rfft2(around)
        overlap = np.fft.irfft2(spectrum, around.shape)[: 2 * far + 1, : 2 * far + 1]
        worst = max(worst, float(overlap.max() / max(float(overlap[close].max()), 1e-6)))
    return round(worst, 4)


def alignment_score(
    scan: Gray,
    dpi: float,
    template: Gray,
    template_dpi: float,
    page: PageDef,
    mm_to_px: Matrix,
    *,
    black_and_white: bool = False,
) -> float:
    """``agreement`` of a template-mm → scan-px transform, at the finest working resolution.

    ``black_and_white``: the page was scanned with 1 bit per pixel (its decoded image may still
    hold greys, from resampling). Such a scan has no shading to find, only the edges of it, so there
    the lines and text alone are judged; and its thinnest lines are one pixel wide, which is pale
    once the page is scaled down, so paler pixels count as ink."""
    check_dpi = LEVELS[-1]
    return agreement(
        fine_print(template, template_dpi)
        if black_and_white
        else _resize(template, check_dpi / template_dpi).astype(np.uint8),
        _resize(scan, check_dpi / dpi).astype(np.uint8),
        _scale(check_dpi / dpi) @ mm_to_px @ _scale(25.4 / check_dpi),
        check_dpi,
        [a.region for a in page.anchors if a.kind == "corner_mark"],
        BLACK_AND_WHITE_INK if black_and_white else GREY_INK,
    )


STEPS: Final = (
    (LEVELS[0], _Model.SIMILARITY),
    (LEVELS[0], _Model.AFFINE),
    (LEVELS[1], _Model.PROJECTIVE),
    (LEVELS[2], _Model.PROJECTIVE),
)
"""Each step may change more than the one before, so a start a few millimetres off cannot bend the
page to make up for its shift."""


def register(
    scan: Gray,
    dpi: float,
    skew: float,
    template: Gray,
    template_dpi: float,
    page: PageDef,
    *,
    black_and_white: bool = False,
) -> Registration:
    """Register a normalized scan page to its normalized template page. ``black_and_white``: see
    ``alignment_score``."""
    finest = LEVELS[-1]
    t_lines, s_lines = fine_print(template, template_dpi), fine_print(scan, dpi)
    # mm → scan px, and the same page at the working resolution
    down, up = _scale(finest / dpi), _scale(dpi / finest)
    first = down @ predicted(page, scan.shape, dpi, skew)
    guess = up @ coarse(s_lines, finest, t_lines, finest, first)
    src, dst = locate_marks(scan, page, guess, dpi)
    start, method = guess, AlignMethod.DIRECT
    if len(src) >= 2:
        # Other solid ink can pass for a mark: marks must fit the print at least as well.
        marked = fit_transform(src, dst)
        reference = _standardize(_blur(_resize(t_lines, COARSE_DPI / finest), 1.0))
        small = _resize(s_lines, COARSE_DPI / finest)
        to_small, to_mm = _scale(COARSE_DPI / dpi), _scale(25.4 / COARSE_DPI)
        fits = [_match(reference, small, to_small @ h @ to_mm) for h in (marked, guess)]
        if fits[0] >= fits[1]:
            start, method = marked, AlignMethod.CORNER_MARKS
    bent = True
    for level, model in STEPS:
        t_small = _resize(t_lines, level / finest)
        s_small = _resize(s_lines, level / finest)
        # template level px → mm → scan px → scan level px
        h = _scale(level / dpi) @ start @ _scale(25.4 / level)
        h = h / h[2, 2]
        for attempt in (model, _Model.AFFINE):
            if attempt is _Model.PROJECTIVE and not bent:
                continue
            fitted = _refine(t_small, s_small, h, 30, attempt)
            fitted = _scale(dpi / level) @ fitted @ _scale(level / 25.4)
            if plausible(fitted, page, dpi):
                start = fitted
                break
            bent = False  # too little print to tell keystone from noise: keep the page flat
    mm_to_px = start / start[2, 2]
    score = alignment_score(
        scan, dpi, template, template_dpi, page, mm_to_px, black_and_white=black_and_white
    )
    moved = displacement(t_lines, s_lines, down @ mm_to_px @ _scale(25.4 / finest))
    residual = None
    if len(src) >= 3:
        errors = apply(mm_to_px, np.asarray(src)) - np.asarray(dst)
        residual = round(float(np.hypot(errors[:, 0], errors[:, 1]).max()) * 25.4 / dpi, 3)
    linear = mm_to_px[:2, :2]
    measured_dpi = round(float(np.sqrt(abs(np.linalg.det(linear)))) * 25.4, 1)
    accepted = (
        score >= MIN_AGREEMENT
        and (residual is None or residual <= MAX_MARK_RESIDUAL_MM)
        and moved <= MAX_DISPLACEMENT_GAIN
        and plausible(mm_to_px, page, dpi)
    )
    return Registration(mm_to_px, method, len(src), score, residual, measured_dpi, accepted)
