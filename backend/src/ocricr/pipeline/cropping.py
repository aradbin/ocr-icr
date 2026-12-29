"""Field crops in the template frame (Phase 1 plan §5.7; ADRs 0018, 0024, 0036).

Each field's region plus a 2 mm margin is warped from the registered page into the template's
frame, so operators see straight crops of the same size for every document. Before that, a
**local refinement** of up to ±0.4 mm lays the scan's printed lines over the template's, using
only a band around the field's border: handwriting inside the field never steers it (ADR 0018).

Crops for operators come from the original page pixels (colour kept); the recognizer gets the
normalized grey page and the template at the same resolution. The operator's picture also shows the
strip above a written field, where people put corrections (``headroom_mm``). The recognizer doesn't
get that strip: it reads the same pixels with or without it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import FieldDef, FieldType
from ocricr.pipeline.quality import Gray

type Matrix = NDArray[np.float64]

MARGIN_MM: Final = 2.0
"""Context around each field in its crop."""
HEADROOM_MM: Final = 8.0
"""How far above a written field the operator's picture reaches at most: a row of writing over the
printed label (ADR 0036 addendum)."""
_WRITTEN: Final = frozenset({FieldType.TEXT_LINE, FieldType.CHAR_BOXES, FieldType.DATE})
CROP_DPI: Final = 300.0
"""Resolution of text-field crops. Photo and signature crops keep a higher scan resolution."""
REFINE_MM: Final = 0.4
"""Largest local correction after registration (print and scan distortion)."""
BAND_OUTSIDE_MM: Final = 1.5
BAND_INSIDE_MM: Final = 1.0
"""The refinement looks at printed lines from 1 mm inside to 1.5 mm outside the field's border."""
MIN_GAIN: Final = 0.02
"""A shift must darken the band's lines by this share more than no shift, or none is applied:
flat or empty bands don't move the crop."""


@dataclass(frozen=True, slots=True)
class FieldCrop:
    image: Image.Image
    """Original pixels in the template frame (mode L or RGB): what the operator sees. Its bottom
    rows are the geometry below; any headroom comes on top of them."""
    gray: Gray
    """The normalized grey page at the same geometry: what the recognizer reads."""
    template: Gray
    """The blank template at the same geometry."""
    dpi: float
    margin_mm: float
    quad: tuple[tuple[float, float], ...]
    """Corners of the region plus margin (without headroom) in page pixels, clockwise from
    top-left (``FieldLocation``)."""
    shift_mm: tuple[float, float]
    """Local refinement applied, in template millimetres."""
    outside_scan: bool
    """Part of the field's region lies outside the scanned page."""


def headroom_mm(field: FieldDef, fields: Iterable[FieldDef]) -> float:
    """How far above ``field`` the operator's picture reaches. It stops at the next field up, so
    that nobody is shown a value they aren't keying, but never shrinks the usual margin."""
    if field.type not in _WRITTEN:
        return MARGIN_MM
    region = field.region
    left, right = region.x - MARGIN_MM, region.right + MARGIN_MM
    gaps = [
        region.y - other.region.bottom
        for other in fields
        if other.page == field.page
        and other.name != field.name
        and other.region.x < right
        and other.region.right > left
        and other.region.y < region.y
    ]
    return max(MARGIN_MM, min([HEADROOM_MM, *gaps]))


def _translate(dx: float, dy: float) -> Matrix:
    return np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]])


def _apply(h: Matrix, points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    pts = np.hstack([np.asarray(points, dtype=np.float64), np.ones((len(points), 1))]) @ h.T
    return [(float(x / w), float(y / w)) for x, y, w in pts]


def warp(image: Image.Image, h_out_to_in: Matrix, size: tuple[int, int]) -> Image.Image:
    """Output of ``size`` (width, height): pixel (x, y) reads ``image`` at H·(x, y); white fill."""
    h = h_out_to_in / h_out_to_in[2, 2]
    fill: float | tuple[int, int, int] = 255 if image.mode == "L" else (255, 255, 255)
    return image.transform(
        size,
        Image.Transform.PERSPECTIVE,
        tuple(float(v) for v in h.ravel()[:8]),
        resample=Image.Resampling.BILINEAR,
        fillcolor=fill,
    )


def _band(shape: tuple[int, int], px: float, margin_mm: float) -> NDArray[np.bool_]:
    """Ring from ``BAND_INSIDE_MM`` inside to ``BAND_OUTSIDE_MM`` outside the field's border."""
    height, width = shape
    band = np.zeros(shape, dtype=bool)
    outer = round((margin_mm - BAND_OUTSIDE_MM) * px)
    band[max(0, outer) : height - max(0, outer), max(0, outer) : width - max(0, outer)] = True
    inner = round((margin_mm + BAND_INSIDE_MM) * px)
    if 2 * inner < min(height, width):
        band[inner : height - inner, inner : width - inner] = False
    return band


def refine_shift(
    gray: Gray, template: Gray, px: float, margin_mm: float, reach: int
) -> tuple[int, int]:
    """Pixel offset (dx, dy), within ``reach``, that best lays the scan's dark pixels over the
    template's printed lines in the border band. ``gray`` is ``reach`` pixels larger on each side
    than ``template``."""
    lines = (template < 128) & _band(template.shape, px, margin_mm)
    if not lines.any() or reach == 0:
        return 0, 0
    height, width = template.shape
    darkness = 255.0 - gray.astype(np.float64)

    def score(dx: int, dy: int) -> float:
        window = darkness[reach + dy : reach + dy + height, reach + dx : reach + dx + width]
        return float(window[lines].mean())

    base = score(0, 0)
    best, best_score = (0, 0), base
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            value = score(dx, dy)
            if value > best_score:
                best, best_score = (dx, dy), value
    if best_score < base * (1 + MIN_GAIN):
        return 0, 0
    return best


def crop_field(
    original: Image.Image,
    normalized: Gray,
    template: Gray,
    template_dpi: float,
    mm_to_px: Matrix,
    region: Rect,
    dpi: float = CROP_DPI,
    margin_mm: float = MARGIN_MM,
    above_mm: float | None = None,
) -> FieldCrop:
    """Crop ``region`` (template mm) from a registered page. ``mm_to_px`` maps template
    millimetres to page pixels; ``original`` and ``normalized`` share the page's geometry.
    ``above_mm`` replaces the margin above the region in the operator's picture only."""
    px = dpi / 25.4
    width = max(1, round((region.width + 2 * margin_mm) * px))
    height = max(1, round((region.height + 2 * margin_mm) * px))
    # crop px -> template mm -> page px
    crop_to_mm = np.array(
        [[1 / px, 0.0, region.x - margin_mm], [0.0, 1 / px, region.y - margin_mm], [0, 0, 1.0]]
    )
    crop_to_page = mm_to_px @ crop_to_mm
    tpx = template_dpi / 25.4
    crop_to_template = np.diag([tpx, tpx, 1.0]) @ crop_to_mm
    blank = np.asarray(
        warp(Image.fromarray(template, "L"), crop_to_template, (width, height)), dtype=np.uint8
    )

    reach = round(REFINE_MM * px)
    wide = np.asarray(
        warp(
            Image.fromarray(normalized, "L"),
            crop_to_page @ _translate(-reach, -reach),
            (width + 2 * reach, height + 2 * reach),
        ),
        dtype=np.uint8,
    )
    dx, dy = refine_shift(wide, blank, px, margin_mm, reach)
    refined = crop_to_page @ _translate(dx, dy)

    headroom = 0 if above_mm is None else max(0, round((above_mm - margin_mm) * px))
    image = warp(original, refined @ _translate(0, -headroom), (width, height + headroom))
    gray = np.ascontiguousarray(
        wide[reach + dy : reach + dy + height, reach + dx : reach + dx + width]
    )
    quad = tuple(_apply(refined, [(0, 0), (width, 0), (width, height), (0, height)]))
    inner = round(margin_mm * px)
    region_corners = _apply(
        refined,
        [
            (inner, inner),
            (width - inner, inner),
            (width - inner, height - inner),
            (inner, height - inner),
        ],
    )
    page_w, page_h = original.size
    outside = any(not (0 <= x <= page_w and 0 <= y <= page_h) for x, y in region_corners)
    return FieldCrop(
        image=image,
        gray=gray,
        template=blank,
        dpi=dpi,
        margin_mm=margin_mm,
        quad=quad,
        shift_mm=(round(dx / px, 3), round(dy / px, 3)),
        outside_scan=outside,
    )
