"""Page matching, registration and form drop-out for template-based forms.

Shared by the OCR baseline, the labeling crop exporter and the anonymization tools. Registration
uses the Form Definition's corner-mark anchors: each mark is located in the scan and an affine
transform from template millimetres to scan pixels is fitted. Without at least two marks it falls
back to scaling. Phase 1's registration stage will replace this prototype.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
from PIL import Image

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import PageDef

INK_DELTA = 60
"""Grey-level drop (vs the template) that counts as ink."""
MATCH_MIN, MATCH_MARGIN = 0.25, 0.08
"""Thumbnail correlation needed to accept a page match, and its lead over the next template."""
SEARCH_MM = 2.0
"""Local search radius around each field when the page could not be registered."""
REFINE_MM = 0.4
"""Local refinement radius after registration (absorbs print and scan distortion)."""
MARK_SEARCH_MM = 10.0
"""How far from its template position a corner mark is searched for."""


@dataclass(frozen=True, slots=True)
class PageView:
    """A scanned page and its template, both as grey arrays in scan pixel space."""

    scan: np.ndarray
    """Scan, paper brightness normalized to 255."""
    template: np.ndarray
    """The template warped into the scan's geometry."""
    scale: float
    """Pixels per millimetre."""
    paper: float = 255.0
    """Paper brightness of the original scan (scan = normalized * paper / 255)."""
    affine: npt.NDArray[np.float64] | None = None
    """2x3 matrix mapping template millimetres to scan pixels; None if not registered."""
    marks_found: int = 0

    def to_px(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        if self.affine is None:
            return x_mm * self.scale, y_mm * self.scale
        px = self.affine @ np.array([x_mm, y_mm, 1.0])
        return float(px[0]), float(px[1])


@dataclass(frozen=True, slots=True)
class FieldCrop:
    """One field's region after local alignment and form drop-out."""

    ink: np.ndarray
    """Grey-level drop vs the aligned template (0 = no ink)."""
    clean: Image.Image
    """The crop with the printed form removed (white background, dark ink)."""
    scan: Image.Image
    """The aligned crop as scanned (what a human labeler sees)."""
    inset_px: float
    """Pixels per millimetre, for insetting into the crop."""
    origin: tuple[int, int] = (0, 0)
    """Top-left pixel of the crop in the scan, after local alignment."""
    shift: tuple[int, int] = (0, 0)
    """Local alignment offset (dx, dy) in pixels from the template position."""


def _thumb(image: Image.Image) -> np.ndarray:
    small = np.asarray(image.convert("L").resize((62, 88), Image.Resampling.BILINEAR), np.float64)
    return (small - small.mean()) / (small.std() + 1e-9)


def match_pages(
    scans: Sequence[Image.Image], templates: Mapping[int, Image.Image]
) -> list[int | None]:
    """Template page number per scan, or None for blank pages and unknown pages."""
    thumbs = {n: _thumb(t) for n, t in templates.items()}
    result: list[int | None] = []
    for scan in scans:
        grey = np.asarray(scan.convert("L"), dtype=np.float64)
        if grey.std() < 6:
            result.append(None)  # blank
            continue
        t = _thumb(scan)
        scores = sorted(((float((t * th).mean()), n) for n, th in thumbs.items()), reverse=True)
        best_score, best = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else 0.0
        clear = best_score >= MATCH_MIN and best_score - runner_up >= MATCH_MARGIN
        result.append(best if clear else None)
    return result


def _box_sum(mask: np.ndarray, size: int) -> np.ndarray:
    """Sum of ``mask`` over every size x size window (top-left anchored), via an integral image."""
    integral = np.pad(mask.astype(np.int32).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    return (
        integral[size:, size:]
        - integral[:-size, size:]
        - integral[size:, :-size]
        + integral[:-size, :-size]
    )


def find_mark(
    scan: np.ndarray, centre_px: tuple[float, float], size_px: int, search_px: int
) -> tuple[float, float] | None:
    """Centre of a solid dark square of ``size_px`` near ``centre_px``, or None."""
    h, w = scan.shape
    cx, cy = centre_px
    x0, y0 = max(0, int(cx - search_px)), max(0, int(cy - search_px))
    x1, y1 = min(w, int(cx + search_px)), min(h, int(cy + search_px))
    if x1 - x0 <= size_px or y1 - y0 <= size_px:
        return None
    dark = scan[y0:y1, x0:x1] < 110
    sums = _box_sum(dark, size_px)
    row, col = (int(v) for v in np.unravel_index(int(np.argmax(sums)), sums.shape))
    if sums[row, col] < 0.85 * size_px * size_px:
        return None  # nothing solid enough: mark missing, cut off or covered
    # Several windows fit inside the mark; take the centroid of the dark blob around the best one.
    pad = size_px // 2
    by0, bx0 = max(0, row - pad), max(0, col - pad)
    blob = dark[by0 : row + size_px + pad, bx0 : col + size_px + pad]
    ys, xs = np.nonzero(blob)
    return x0 + bx0 + float(xs.mean()), y0 + by0 + float(ys.mean())


def fit_affine(
    src: Sequence[tuple[float, float]], dst: Sequence[tuple[float, float]]
) -> npt.NDArray[np.float64]:
    """Least-squares affine (3+ points) or similarity (2 points) from ``src`` to ``dst``."""
    s, d = np.asarray(src, dtype=np.float64), np.asarray(dst, dtype=np.float64)
    if len(s) >= 3:
        a = np.hstack([s, np.ones((len(s), 1))])
        solution, *_ = np.linalg.lstsq(a, d, rcond=None)
        return solution.T
    # similarity: [a -b tx; b a ty]
    rows, rhs = [], []
    for (x, y), (u, v) in zip(s, d, strict=True):
        rows += [[x, -y, 1, 0], [y, x, 0, 1]]
        rhs += [u, v]
    a_, b_, tx, ty = np.linalg.lstsq(np.asarray(rows), np.asarray(rhs), rcond=None)[0]
    return np.array([[a_, -b_, tx], [b_, a_, ty]])


def page_view(scan: Image.Image, template: Image.Image, page: PageDef | float) -> PageView:
    """Register ``scan`` to the template page (corner marks if the page defines them)."""
    grey = scan.convert("L")
    s = np.asarray(grey, dtype=np.float32)
    # Normalize paper brightness so the drop-out compares like with like.
    paper = float(np.percentile(s, 90))
    s = np.clip(s * (255.0 / max(paper, 1.0)), 0, 255)
    width_mm = page if isinstance(page, float | int) else page.size_mm.width
    scale = grey.width / width_mm
    affine = None
    found = 0
    if not isinstance(page, float | int):
        src, dst = [], []
        for anchor in page.anchors:
            if anchor.kind != "corner_mark":
                continue
            r = anchor.region
            centre = ((r.x + r.width / 2) * scale, (r.y + r.height / 2) * scale)
            hit = find_mark(
                s,
                centre,
                round(min(r.width, r.height) * scale * 0.8),
                round(MARK_SEARCH_MM * scale),
            )
            if hit is not None:
                src.append((r.x + r.width / 2, r.y + r.height / 2))
                dst.append(hit)
        found = len(src)
        if found >= 2:
            affine = fit_affine(src, dst)
            scale = float(np.sqrt(abs(np.linalg.det(affine[:, :2]))))
    t_scale = template.width / width_mm
    if affine is None:
        warped = template.convert("L").resize(grey.size, Image.Resampling.BILINEAR)
    else:
        full = np.vstack([affine, [0.0, 0.0, 1.0]])
        inverse = np.linalg.inv(full)[:2] * t_scale  # scan px -> template px
        warped = template.convert("L").transform(
            grey.size,
            Image.Transform.AFFINE,
            tuple(float(v) for v in inverse.ravel()),
            resample=Image.Resampling.BILINEAR,
            fillcolor=255,
        )
    return PageView(s, np.asarray(warped, dtype=np.float32), scale, paper, affine, found)


def _box(view: PageView, rect: Rect, margin_mm: float = 0.0) -> tuple[int, int, int, int]:
    """Pixel bounding box of ``rect`` (plus margin) in the scan."""
    corners = [
        view.to_px(x, y)
        for x in (rect.x - margin_mm, rect.right + margin_mm)
        for y in (rect.y - margin_mm, rect.bottom + margin_mm)
    ]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))


def _refine(view: PageView, rect: Rect) -> tuple[int, int]:
    """Small offset that best lays the scan's printed lines over the template's, using only a band
    around the field's border: handwriting inside the field must not pull the alignment."""
    h, w = view.scan.shape
    left, top, right, bottom = _box(view, rect, 1.5)
    left, top, right, bottom = max(0, left), max(0, top), min(w, right), min(h, bottom)
    tmpl = view.template[top:bottom, left:right]
    lines = tmpl < 128
    il, it, ir, ib = _box(view, rect, -1.0)
    lines[max(0, it - top) : max(0, ib - top), max(0, il - left) : max(0, ir - left)] = False
    radius = round((SEARCH_MM if view.affine is None else REFINE_MM) * view.scale)
    best, best_score = (0, 0), -1.0
    if not lines.any() or radius == 0:
        return best
    coarse = 3 if radius > 6 else 1
    candidates = [
        (dx, dy)
        for dx in range(-radius, radius + 1, coarse)
        for dy in range(-radius, radius + 1, coarse)
    ]
    for stage in (candidates, None):
        offsets = (
            stage
            if stage is not None
            else [
                (best[0] + dx, best[1] + dy) for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)
            ]
        )
        for dx, dy in offsets:
            y0, x0 = top + dy, left + dx
            if y0 < 0 or x0 < 0 or y0 + tmpl.shape[0] > h or x0 + tmpl.shape[1] > w:
                continue
            patch = view.scan[y0 : y0 + tmpl.shape[0], x0 : x0 + tmpl.shape[1]]
            score = float((255 - patch[lines]).mean())  # dark where the template is dark
            if score > best_score:
                best, best_score = (dx, dy), score
    return best


def field_crop(
    view: PageView, rect: Rect, margin_mm: float = 1.0, refine_on: Rect | None = None
) -> FieldCrop:
    """Crop ``rect`` (plus margin) from the scan, refined to where the printed lines around the
    field actually are, and subtract the template. A ``rect`` wider than the field needs the
    field's own region in ``refine_on``: its border is what aligns the crop."""
    h, w = view.scan.shape
    dx, dy = _refine(view, refine_on or rect)
    left, top, right, bottom = _box(view, rect, margin_mm)
    # Both the crop and its shifted counterpart in the scan stay on the page.
    left, top = max(0, left, -dx), max(0, top, -dy)
    right, bottom = min(w, right, w - dx), min(h, bottom, h - dy)
    tmpl = view.template[top:bottom, left:right]
    patch = view.scan[top + dy : top + dy + tmpl.shape[0], left + dx : left + dx + tmpl.shape[1]]
    # Dilate the template's lines a little so slight blur and residual skew don't leave edges.
    padded = np.pad(tmpl, 1, mode="edge")
    dilated = np.minimum.reduce(
        [
            padded[1 + a : padded.shape[0] - 1 + a, 1 + b : padded.shape[1] - 1 + b]
            for a in (-1, 0, 1)
            for b in (-1, 0, 1)
        ]
    )
    ink = np.clip(dilated - patch, 0, 255).astype(np.uint8)
    scan_crop = Image.fromarray(np.clip(patch, 0, 255).astype(np.uint8), mode="L")
    return FieldCrop(
        ink,
        Image.fromarray(255 - ink, mode="L"),
        scan_crop,
        view.scale,
        origin=(left + dx, top + dy),
        shift=(dx, dy),
    )


def ink_ratio(view: PageView, rect: Rect, inset_mm: float = 0.6) -> float:
    crop = field_crop(view, rect, margin_mm=0.0)
    k = round(inset_mm * crop.inset_px)
    region = crop.ink[k : crop.ink.shape[0] - k, k : crop.ink.shape[1] - k] if k > 0 else crop.ink
    return float((region > INK_DELTA).mean()) if region.size else 0.0
