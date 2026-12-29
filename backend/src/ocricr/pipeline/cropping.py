"""Field crops in the template frame (Phase 1 plan §5.7; ADRs 0018, 0024, 0036).

Each field's region plus a 2 mm margin is warped from the registered page into the template's
frame, so operators see straight crops of the same size for every document. Before that, a
**local refinement** of up to ±0.4 mm lays the scan's printed lines over the template's, using
only a band around the field's border: handwriting inside the field never steers it (ADR 0018).

Crops for operators come from the original page pixels (colour kept); the recognizer gets the
normalized grey page and the template at the same resolution. The operator's picture also shows the
space around a written field, where people put corrections (``picture_reach``). The recognizer
doesn't get that space: it reads the same pixels with or without it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, NamedTuple

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import FieldDef, FieldType
from ocricr.pipeline.quality import Gray

type Matrix = NDArray[np.float64]

MARGIN_MM: Final = 2.0
"""Context around each field in its crop."""
REACH_MM: Final = 8.0
"""How far beyond a written field's region a person's picture reaches at most: a row of writing
over the printed label (ADR 0036 addenda)."""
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
    """Original pixels in the template frame (mode L or RGB): what the operator sees. It
    contains the geometry below, and more around it if a ``Reach`` was given."""
    gray: Gray
    """The normalized grey page at the same geometry: what the recognizer reads."""
    template: Gray
    """The blank template at the same geometry."""
    dpi: float
    margin_mm: float
    quad: tuple[tuple[float, float], ...]
    """Corners of the region plus margin (without any further reach) in page pixels, clockwise from
    top-left (``FieldLocation``)."""
    shift_mm: tuple[float, float]
    """Local refinement applied, in template millimetres."""
    outside_scan: bool
    """Part of the field's region lies outside the scanned page."""


class Reach(NamedTuple):
    """How far a picture reaches beyond its field's region on each side, in template mm."""

    left: float
    above: float
    right: float
    below: float


def _above(field: FieldDef, fields: Sequence[FieldDef], margin_mm: float) -> float:
    if field.type not in _WRITTEN:
        return margin_mm
    region = field.region
    gaps = [
        region.y - o.region.bottom
        for o in fields
        if o.region.y < region.y and _same_column(region, o.region, margin_mm)
    ]
    return max(margin_mm, min([REACH_MM, *gaps]))


def _same_column(a: Rect, b: Rect, margin_mm: float) -> bool:
    return b.x < a.right + margin_mm and b.right > a.x - margin_mm


def picture_reach(
    field: FieldDef, fields: Iterable[FieldDef], margin_mm: float = MARGIN_MM
) -> Reach:
    """How far around ``field`` a person's picture reaches. It never enters another field's region
    any deeper than ``margin_mm`` does, so nobody is shown a value they aren't keying.

    A correction in the space between two fields must not seem to belong to both. Between two
    rows it belongs to the lower field, over whose label people write, so ``below`` stops where
    the next field's own picture starts. Side by side, each field gets half of the space."""
    if field.type not in _WRITTEN:
        return Reach(margin_mm, margin_mm, margin_mm, margin_mm)
    region = field.region
    others = [o for o in fields if o.page == field.page and o.name != field.name]
    above = _above(field, others, margin_mm)
    below = max(
        margin_mm,
        min(
            [
                REACH_MM,
                *(
                    o.region.y
                    - region.bottom
                    - _above(o, [f for f in (field, *others) if f is not o], margin_mm)
                    for o in others
                    if o.region.bottom > region.bottom and _same_column(region, o.region, margin_mm)
                ),
            ]
        ),
    )
    row = [
        o.region
        for o in others
        if o.region.y < region.bottom + below and o.region.bottom > region.y - above
    ]
    left = min([REACH_MM, *((region.x - o.right) / 2 for o in row if o.x < region.x)])
    right = min([REACH_MM, *((o.x - region.right) / 2 for o in row if o.right > region.right)])
    return Reach(max(margin_mm, left), above, max(margin_mm, right), below)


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
    reach: Reach | None = None,
) -> FieldCrop:
    """Crop ``region`` (template mm) from a registered page. ``mm_to_px`` maps template
    millimetres to page pixels; ``original`` and ``normalized`` share the page's geometry.
    ``reach`` widens the operator's picture only; no side gets less than the margin."""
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

    search = round(REFINE_MM * px)
    wide = np.asarray(
        warp(
            Image.fromarray(normalized, "L"),
            crop_to_page @ _translate(-search, -search),
            (width + 2 * search, height + 2 * search),
        ),
        dtype=np.uint8,
    )
    dx, dy = refine_shift(wide, blank, px, margin_mm, search)
    refined = crop_to_page @ _translate(dx, dy)

    left, above, right, below = (
        max(0, round((side - margin_mm) * px)) for side in reach or (margin_mm,) * 4
    )
    image = warp(
        original,
        refined @ _translate(-left, -above),
        (left + width + right, above + height + below),
    )
    gray = np.ascontiguousarray(
        wide[search + dy : search + dy + height, search + dx : search + dx + width]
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
