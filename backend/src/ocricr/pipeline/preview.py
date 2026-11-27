"""Form Definition preview for engineers (Phase 1 plan §5.8; ADR 0029 addendum).

One HTML page with every field region, character box, radio option and anchor drawn on each
template page, and on sample scans after registration, so misplaced boxes are seen before a form
is submitted. Runs inside the controlled environment on the bank's blank forms; sample scans are
decoded by the sandboxed decoder before they reach this module.
"""

from __future__ import annotations

import base64
import html
import io
from collections.abc import Sequence
from typing import Final

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import CharBoxesSpec, DateSpec, PageDef, RadioGroupSpec
from ocricr.pipeline.catalog import CatalogForm, TemplatePage
from ocricr.pipeline.cropping import warp
from ocricr.pipeline.quality import Gray, assess, normalize
from ocricr.pipeline.registration import register

SHOWN_DPI: Final = 150.0
FIELD, BOX, OPTION, ANCHOR = (0, 90, 200), (0, 150, 60), (220, 120, 0), (200, 0, 0)


def _rect(
    draw: ImageDraw.ImageDraw, rect: Rect, px: float, color: tuple[int, int, int], width: int
) -> None:
    draw.rectangle(
        (rect.x * px, rect.y * px, rect.right * px, rect.bottom * px), outline=color, width=width
    )


def _boxes(region: Rect, count: int) -> list[Rect]:
    step = region.width / count
    return [
        Rect(x=region.x + i * step, y=region.y, width=step, height=region.height)
        for i in range(count)
    ]


def overlay(image: Image.Image, form: CatalogForm, page: PageDef, dpi: float) -> Image.Image:
    """``image`` (in the template frame at ``dpi``) with the page's layout drawn on it."""
    canvas = image.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    px = dpi / 25.4
    font = ImageFont.load_default(size=round(1.8 * px))  # under 2 mm high, Pillow's own font
    for anchor in page.anchors:
        _rect(draw, anchor.region, px, ANCHOR, 3)
    for field in form.definition.fields:
        if field.page != page.number:
            continue
        spec = field.spec
        _rect(draw, field.region, px, FIELD, 2)
        corner = (field.region.x * px + 3, field.region.y * px + 3)
        draw.rectangle(draw.textbbox(corner, field.name, font=font), fill=(235, 242, 255))
        draw.text(corner, field.name, fill=FIELD, font=font)
        boxes: list[Rect] = []
        if isinstance(spec, CharBoxesSpec):
            boxes = list(spec.boxes) if spec.boxes else _boxes(field.region, spec.count)
        elif isinstance(spec, DateSpec) and spec.box_count:
            boxes = _boxes(field.region, spec.box_count)
        for box in boxes:
            _rect(draw, box, px, BOX, 1)
        if isinstance(spec, RadioGroupSpec):
            for option in spec.options:
                _rect(draw, option.region, px, OPTION, 2)
    return canvas


def _shown(image: Image.Image, dpi: float) -> str:
    factor = SHOWN_DPI / dpi
    small = image.resize((round(image.width * factor), round(image.height * factor)))
    out = io.BytesIO()
    small.save(out, format="PNG", optimize=True)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _template(form: CatalogForm, number: int) -> TemplatePage:
    return next(p for p in form.pages if p.page == number)


def render_preview(form: CatalogForm, scans: Sequence[tuple[int, Gray, float]] = ()) -> str:
    """HTML for ``form``; ``scans`` are (page number, grey scan, its DPI) of sample pages."""
    definition = form.definition
    sections = []
    for page in definition.pages:
        if page.template is None:
            continue
        template = _template(form, page.number)
        drawn = overlay(Image.fromarray(template.image, "L"), form, page, template.dpi)
        sections.append((f"Page {page.number}: template", drawn, template.dpi))
    for number, gray, dpi in scans:
        scanned = next((p for p in definition.pages if p.number == number), None)
        if scanned is None or scanned.template is None:
            continue
        page = scanned
        template = _template(form, number)
        skew = assess(gray, dpi, 8).skew_degrees
        flat = normalize(gray, dpi)
        result = register(flat, dpi, skew, template.image, template.dpi, page)
        size = (template.image.shape[1], template.image.shape[0])
        scale = np.diag([25.4 / template.dpi, 25.4 / template.dpi, 1.0])
        aligned = warp(Image.fromarray(flat, "L"), result.homography @ scale, size)
        drawn = overlay(aligned, form, page, template.dpi)
        verdict = "accepted" if result.accepted else "NOT accepted"
        title = (
            f"Page {number}: sample scan, registered by {result.method.value}, "
            f"agreement {result.agreement:.3f} ({verdict})"
        )
        sections.append((title, drawn, template.dpi))
    title = f"{definition.form_id} {definition.version}"
    figures = "\n".join(
        f"<figure><figcaption>{html.escape(caption)}</figcaption>"
        f'<img alt="{html.escape(caption)}" '
        f'src="data:image/png;base64,{_shown(image, dpi)}"></figure>'
        for caption, image, dpi in sections
    )
    legend = (
        '<p class="legend"><b style="color:#005ac8">field</b> · '
        '<b style="color:#009632">character box</b> · <b style="color:#dc7800">radio option</b> · '
        '<b style="color:#c80000">anchor</b></p>'
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)} preview</title>"
        "<style>body{font-family:sans-serif;margin:16px}figure{margin:0 0 24px}"
        "img{max-width:100%;border:1px solid #ccc}figcaption{font-weight:600;margin:8px 0}"
        "</style></head><body>"
        f"<h1>{html.escape(title)}</h1>{legend}{figures}</body></html>"
    )
