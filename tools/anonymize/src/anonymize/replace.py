"""Synthetic replacement: real form and scan, synthetic handwriting.

For each matched page and each field: align locally, erase the ink (replace it with what the blank
form looks like at that spot, at the scan's paper brightness), then write a synthetic value with a
synthetic writer. A residual-ink check looks at a band around every field for writing that wasn't
erased (writing outside boxes, notes). Flagged pages must be fixed or dropped by the custodian.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

import numpy as np
from PIL import Image

from evalharness.imaging import INK_DELTA, PageView, field_crop, match_pages, page_view
from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    FieldDef,
    FormDefinition,
    RadioGroupSpec,
)
from synthgen.config import SynthConfig
from synthgen.edgecases import FieldPlan
from synthgen.fill import Pen, write_field
from synthgen.generate import generate_values
from synthgen.values import Value
from synthgen.writers import WriterStyle

RESIDUAL_BAND_MM = 4.0
RESIDUAL_LIMIT = 0.01
"""Share of ink pixels allowed in the band around a field before the page is flagged."""


@dataclass(slots=True)
class PageReport:
    form_page: int | None
    residual: dict[str, float] = field(default_factory=dict)
    """Field name → ink share in the band around it, after erasing."""

    @property
    def flagged(self) -> list[str]:
        return sorted(n for n, r in self.residual.items() if r > RESIDUAL_LIMIT)


@dataclass(slots=True)
class Replacement:
    pages: list[Image.Image]
    values: dict[str, Value]
    reports: list[PageReport]
    unmatched_pages: int

    @property
    def needs_review(self) -> bool:
        return self.unmatched_pages > 0 or any(r.flagged for r in self.reports)


def _shift(rect: Rect, dx: float, dy: float) -> Rect:
    return Rect(
        x=max(0.0, rect.x + dx), y=max(0.0, rect.y + dy), width=rect.width, height=rect.height
    )


def shifted_field(f: FieldDef, dx_mm: float, dy_mm: float) -> FieldDef:
    """The field moved by a local alignment offset (region, explicit boxes, radio options)."""
    spec = f.spec
    if isinstance(spec, CharBoxesSpec) and spec.boxes:
        spec = spec.model_copy(update={"boxes": tuple(_shift(b, dx_mm, dy_mm) for b in spec.boxes)})
    if isinstance(spec, RadioGroupSpec):
        spec = spec.model_copy(
            update={
                "options": tuple(
                    o.model_copy(update={"region": _shift(o.region, dx_mm, dy_mm)})
                    for o in spec.options
                )
            }
        )
    return f.model_copy(update={"region": _shift(f.region, dx_mm, dy_mm), "spec": spec})


PAPER_GROW_PX = 5
"""Distance kept from any ink when sampling the local paper tone."""
PRINTED = 200
"""Template pixels darker than this are printed form and are never erased."""


def _grow(mask: np.ndarray, steps: int) -> np.ndarray:
    out = mask.copy()
    for _ in range(steps):
        padded = np.pad(out, 1)
        out = (
            padded[1:-1, 1:-1]
            | padded[:-2, 1:-1]
            | padded[2:, 1:-1]
            | padded[1:-1, :-2]
            | padded[1:-1, 2:]
        )
    return out


def _erase(
    pixels: np.ndarray, view: PageView, f: FieldDef, rng: np.random.Generator
) -> tuple[float, float]:
    """Replace ink inside the field (+1 mm) with the blank form, never touching printed pixels.

    Returns where the field's top-left corner actually is in the scan, in pixels."""
    crop = field_crop(view, f.region, margin_mm=1.0)
    x, y = crop.origin
    h, w = crop.ink.shape
    tx, ty = x - crop.shift[0], y - crop.shift[1]
    template = view.template[ty : ty + h, tx : tx + w]
    blank = template >= PRINTED
    # Replace every non-printed pixel of the field area, not only detected ink: faint stroke
    # edges below any ink threshold would otherwise trace the letters under contrast stretching.
    # Near printed lines, also replace pixels clearly darker than the template predicts (strokes
    # touching or crossing a line); they get the template's value, so the line itself stays.
    erase = blank | (crop.ink > INK_DELTA / 3)
    target = pixels[y : y + h, x : x + w]
    # Fill with the paper as it looks right here (tone and grain), so no light "ghost" remains.
    clean_paper = target[(template >= 250) & ~_grow(crop.ink > 2, PAPER_GROW_PX)]
    if clean_paper.size > 50:
        tone = float(np.median(clean_paper))
        grain = 1.4826 * float(np.median(np.abs(clean_paper - tone)))  # robust std (MAD)
    else:
        tone, grain = view.paper, 1.5
    background = template / 255.0 * tone + rng.normal(0, max(grain, 0.5), size=template.shape)
    target[erase] = background[erase]
    left, top = view.to_px(f.region.x, f.region.y)
    return left + crop.shift[0], top + crop.shift[1]


def _residual(pixels: np.ndarray, page: PageView, f: FieldDef) -> float:
    """Ink share in a band around the field (field itself excluded), after erasing."""
    after = PageView(
        np.clip(pixels * (255.0 / max(page.paper, 1.0)), 0, 255),
        page.template,
        page.scale,
        page.paper,
        page.affine,
        page.marks_found,
    )
    band = field_crop(after, f.region, margin_mm=RESIDUAL_BAND_MM)
    x, y = band.origin
    h, w = band.ink.shape
    # Printed text and lines in the band: allow 2 px of resampling difference around them.
    tx, ty = x - band.shift[0], y - band.shift[1]
    printed = _grow(page.template[ty : ty + h, tx : tx + w] < PRINTED, 2)
    inner = round((RESIDUAL_BAND_MM - 0.5) * page.scale)
    ring_mask = np.ones_like(band.ink, dtype=bool)
    ring_mask[inner : h - inner, inner : w - inner] = False
    ring = band.ink[ring_mask & ~printed]
    return float((ring > INK_DELTA).mean()) if ring.size else 0.0


def replace_document(
    pages: Sequence[Image.Image],
    form: FormDefinition,
    templates: Mapping[int, Image.Image],
    config: SynthConfig,
    writer: WriterStyle,
    rng: np.random.Generator,
    *,
    write: bool = True,
) -> Replacement:
    """Erase every field and (unless ``write`` is False) write synthetic values in place."""
    values = generate_values(form.fields, config, rng)
    matched = match_pages(pages, templates)
    out_pages, reports = [], []
    for page, number in zip(pages, matched, strict=True):
        if number is None:
            out_pages.append(page.copy())
            reports.append(PageReport(None))
            continue
        view = page_view(page, templates[number], form.page(number))
        pixels = np.asarray(page.convert("L"), dtype=np.float32).copy()
        positions = {}
        fields = [f for f in form.fields if f.page == number]
        for f in fields:
            positions[f.name] = _erase(pixels, view, f, rng)
        report = PageReport(number, {f.name: _residual(pixels, view, f) for f in fields})
        image = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), mode="L")
        if write:
            pen = Pen(image, round(view.scale * 25.4), writer, rng)
            for f in fields:
                # Move the field so Pen's simple mm-to-pixel scaling lands on the registered spot.
                px, py = positions[f.name]
                dx = px / pen.px(1.0) - f.region.x
                dy = py / pen.px(1.0) - f.region.y
                write_field(pen, shifted_field(f, dx, dy), FieldPlan(values[f.name]))
        out_pages.append(image)
        reports.append(report)
    return Replacement(out_pages, values, reports, sum(n is None for n in matched))


def default_config() -> SynthConfig:
    """Generic generators by field type, for forms without a synth.yaml."""
    return SynthConfig(reference_date=date.today())  # noqa: DTZ011 - a calendar date is intended
