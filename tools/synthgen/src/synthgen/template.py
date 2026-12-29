"""Render the blank template pages of a fictional form from its Form Definition and layout.

Deterministic: the same Form Definition, layout, fonts and Pillow version give byte-identical PNGs,
which the tests compare against the committed templates (golden-image regression, BUILD_PLAN §10).
"""

from __future__ import annotations

import hashlib
import io
import re
import time
from dataclasses import dataclass
from pathlib import Path

import segno
from PIL import Image, ImageDraw, ImageFont

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    FormDefinition,
    PageDef,
    PresenceSpec,
    RadioGroupSpec,
    TextLineSpec,
    load_form_definition,
)
from synthgen import fonts
from synthgen.geometry import mm_to_px, pt_to_px, rect_px, split_boxes
from synthgen.layout import FrameItem, Layout, LineItem, TextItem, load_layout

DEFAULT_DPI = 300
INK = 0
FIELD_LINE = 70
"""Grey level of field outlines: dark enough to print, light enough to tell apart from ink."""
PDF_DATE = time.gmtime(1_767_225_600)  # 2026-01-01T00:00:00Z
"""Fixed PDF metadata date so the printable PDF is reproducible."""


@dataclass(frozen=True, slots=True)
class FormBundle:
    root: Path
    form: FormDefinition
    layout: Layout

    @property
    def form_path(self) -> Path:
        return self.root / "form.yaml"


def load_bundle(root: Path) -> FormBundle:
    return FormBundle(
        root, load_form_definition(root / "form.yaml"), load_layout(root / "layout.yaml")
    )


def page_dpi(page: PageDef) -> int:
    return page.template.dpi if page.template else DEFAULT_DPI


def char_boxes(field: FieldDef) -> list[Rect]:
    """Box rectangles of a char-box or boxed-date field (mm); empty for other types."""
    spec = field.spec
    if isinstance(spec, CharBoxesSpec):
        return list(spec.boxes) if spec.boxes else split_boxes(field.region, spec.count)
    if isinstance(spec, DateSpec) and spec.box_count is not None:
        return split_boxes(field.region, spec.box_count)
    return []


class _Painter:
    def __init__(self, image: Image.Image, dpi: int, layout: Layout) -> None:
        self.draw = ImageDraw.Draw(image)
        self.dpi = dpi
        self.layout = layout

    def px(self, mm: float) -> int:
        return round(mm_to_px(mm, self.dpi))

    def font(self, size_pt: float, bold: bool = False) -> ImageFont.FreeTypeFont:
        key = self.layout.printed_font_bold if bold else self.layout.printed_font
        return fonts.load(key, pt_to_px(size_pt, self.dpi))

    def text(
        self,
        x_mm: float,
        y_mm: float,
        text: str,
        size_pt: float,
        bold: bool = False,
        anchor: str = "lt",
        max_width_mm: float | None = None,
    ) -> None:
        font = self.font(size_pt, bold)
        lines = [text] if max_width_mm is None else self._wrap(text, font, self.px(max_width_mm))
        line_height = font.size * 1.25
        for i, line in enumerate(lines):
            self.draw.text(
                (self.px(x_mm), self.px(y_mm) + i * line_height),
                line,
                fill=INK,
                font=font,
                anchor=anchor,
            )

    @staticmethod
    def _wrap(text: str, font: ImageFont.FreeTypeFont, width_px: int) -> list[str]:
        lines: list[str] = []
        current = ""
        for word in text.split():
            candidate = f"{current} {word}".strip()
            if current and font.getlength(candidate) > width_px:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines

    def outline(self, rect: Rect, grey: int = FIELD_LINE, width_mm: float = 0.2) -> None:
        self.draw.rectangle(rect_px(rect, self.dpi), outline=grey, width=max(1, self.px(width_mm)))

    def fill(self, rect: Rect) -> None:
        self.draw.rectangle(rect_px(rect, self.dpi), fill=INK)


def draw_qr(image: Image.Image, payload: str, rect: Rect, dpi: int) -> None:
    qr = segno.make_qr(payload, error="m")
    buffer = io.BytesIO()
    qr.save(buffer, kind="png", scale=1, border=0, dark="black", light="white")
    left, top, right, bottom = rect_px(rect, dpi)
    side = min(right - left, bottom - top)
    modules = Image.open(io.BytesIO(buffer.getvalue())).convert("L")
    image.paste(modules.resize((side, side), Image.Resampling.NEAREST), (left, top))


def _draw_field(p: _Painter, field: FieldDef) -> None:
    label_pt = p.layout.label_size_pt
    region = field.region
    spec = field.spec
    if isinstance(spec, CheckboxSpec):
        p.outline(region, grey=INK)
        p.text(
            region.right + 1.5, region.y + region.height / 2, field.label.en, label_pt, anchor="lm"
        )
        return
    if isinstance(spec, RadioGroupSpec):
        p.text(region.x, region.y - 0.8, field.label.en, label_pt, anchor="lb")
        for option in spec.options:
            box = option.region
            p.outline(box, grey=INK)
            p.text(box.right + 1.5, box.y + box.height / 2, option.label.en, label_pt, anchor="lm")
        return
    if isinstance(spec, PresenceSpec):
        p.outline(region, grey=INK, width_mm=0.3)
        p.text(
            region.x + region.width / 2, region.bottom + 1.0, field.label.en, label_pt, anchor="mt"
        )
        return
    p.text(region.x, region.y - 0.8, field.label.en, label_pt, anchor="lb")
    boxes = char_boxes(field)
    if boxes:
        for box in boxes:
            p.outline(box)
    elif isinstance(spec, TextLineSpec | DateSpec):
        p.outline(region)


def render_page(bundle: FormBundle, number: int) -> Image.Image:
    page = bundle.form.page(number)
    dpi = page_dpi(page)
    size = (round(mm_to_px(page.size_mm.width, dpi)), round(mm_to_px(page.size_mm.height, dpi)))
    image = Image.new("L", size, 255)
    painter = _Painter(image, dpi, bundle.layout)
    layout_page = next((lp for lp in bundle.layout.pages if lp.number == number), None)
    for item in layout_page.items if layout_page else ():
        if isinstance(item, TextItem):
            painter.text(
                item.x, item.y, item.text, item.size_pt, item.bold, max_width_mm=item.max_width_mm
            )
        elif isinstance(item, LineItem):
            start = (painter.px(item.x1), painter.px(item.y1))
            end = (painter.px(item.x2), painter.px(item.y2))
            painter.draw.line([start, end], fill=INK, width=max(1, painter.px(item.width_mm)))
        elif isinstance(item, FrameItem):
            painter.outline(item.rect, grey=INK, width_mm=item.width_mm)
    for anchor in page.anchors:
        if anchor.kind == "corner_mark":
            painter.fill(anchor.region)
        elif anchor.kind == "qr_code" and bundle.form.identification.qr_payload:
            draw_qr(image, bundle.form.identification.qr_payload, anchor.region, dpi)
    for field in bundle.form.fields:
        if field.page == number:
            _draw_field(painter, field)
    return image


def png_bytes(image: Image.Image, dpi: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", dpi=(dpi, dpi))
    return buffer.getvalue()


def pdf_bytes(
    images: list[Image.Image], dpi: int, title: str = "Demo template (synthetic)"
) -> bytes:
    buffer = io.BytesIO()
    # 1-bit pages keep the printable PDF small; the PNG templates keep full grey levels.
    first, *rest = [image.point(lambda v: 255 if v > 160 else 0, mode="1") for image in images]
    first.save(
        buffer,
        format="PDF",
        save_all=True,
        append_images=rest,
        resolution=dpi,
        title=title,
        creationDate=PDF_DATE,
        modDate=PDF_DATE,
    )
    return buffer.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_templates(bundle: FormBundle) -> dict[str, str]:
    """Write template PNGs and the printable PDF; return {relative path: sha256}."""
    written: dict[str, str] = {}
    images = []
    for page in bundle.form.pages:
        if page.template is None:
            continue
        image = render_page(bundle, page.number)
        images.append(image)
        data = png_bytes(image, page.template.dpi)
        target = bundle.root / page.template.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written[page.template.path] = sha256(data)
    if images:
        data = pdf_bytes(images, page_dpi(bundle.form.pages[0]))
        (bundle.root / "printable.pdf").write_bytes(data)
        written["printable.pdf"] = sha256(data)
    return written


def update_template_hashes(form_path: Path, hashes: dict[str, str]) -> None:
    """Rewrite ``sha256`` values of template entries in form.yaml, keeping comments and layout."""
    text = form_path.read_text(encoding="utf-8")
    for path, digest in hashes.items():
        pattern = re.compile(
            r'(path:\s*"?' + re.escape(path) + r'"?\s*,\s*sha256:\s*")[0-9a-f]{64}(")'
        )
        text, count = pattern.subn(rf"\g<1>{digest}\g<2>", text)
        if count == 0 and path.endswith(".png"):
            raise ValueError(f"no template entry for {path} in {form_path.name}")
    form_path.write_text(text, encoding="utf-8")


def write_provenance(root: Path, hashes: dict[str, str], generator: str) -> None:
    lines = [
        "# Synthetic media provenance (ADR 0011). Regenerate with the generator command below.",
        'origin = "synthetic"',
        f'generator = "{generator}"',
        "",
        "[files]",
        *(f'"{path}" = "{digest}"' for path, digest in sorted(hashes.items())),
        "",
    ]
    (root / "PROVENANCE.toml").write_text("\n".join(lines), encoding="utf-8")
