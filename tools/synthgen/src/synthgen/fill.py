"""Write values onto template pages in a writer's hand."""

from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    PresenceSpec,
    RadioGroupSpec,
    TextLineSpec,
)
from synthgen import fonts
from synthgen.geometry import mm_to_px, rect_px
from synthgen.template import char_boxes
from synthgen.values import Value
from synthgen.writers import WriterStyle


def _is_bengali(char: str) -> bool:
    return "ঀ" <= char <= "৿"


class Pen:
    """Draws one writer's strokes on a page."""

    def __init__(self, page: Image.Image, dpi: int, writer: WriterStyle, rng: np.random.Generator):
        self.page = page
        self.dpi = dpi
        self.writer = writer
        self.rng = rng
        self.draw = ImageDraw.Draw(page)

    def px(self, mm: float) -> float:
        return mm_to_px(mm, self.dpi)

    def _font(self, text: str, size_px: int) -> ImageFont.FreeTypeFont:
        key = self.writer.bengali_font if any(_is_bengali(c) for c in text) else self.writer.font
        return fonts.load(key, max(8, size_px))

    def _glyph(self, char: str, size_px: int) -> Image.Image:
        """Anti-aliased glyph mask (white on black), slanted and rotated."""
        font = self._font(char, size_px)
        left, top, right, bottom = (
            round(v) for v in font.getbbox(char, stroke_width=self.writer.stroke)
        )
        pad = size_px // 2
        mask = Image.new("L", (right - left + 2 * pad, bottom - top + 2 * pad), 0)
        ImageDraw.Draw(mask).text(
            (pad - left, pad - top), char, font=font, fill=255, stroke_width=self.writer.stroke,
            stroke_fill=255,
        )  # fmt: skip
        shear = self.writer.slant
        mask = mask.transform(
            mask.size, Image.Transform.AFFINE, (1, shear, -shear * mask.height / 2, 0, 1, 0),
            resample=Image.Resampling.BILINEAR,
        )  # fmt: skip
        angle = float(self.rng.normal(0, self.writer.rotation_sd))
        return mask.rotate(angle, resample=Image.Resampling.BILINEAR, expand=True)

    def _stamp(self, mask: Image.Image, cx: float, cy: float) -> None:
        bbox = mask.getbbox()
        if bbox is None:
            return
        mask = mask.crop(bbox)
        x, y = round(cx - mask.width / 2), round(cy - mask.height / 2)
        self.page.paste(Image.new("L", mask.size, self.writer.ink), (x, y), mask)

    def _jitter(self, scale: float) -> float:
        return float(self.rng.normal(0, self.writer.offset_sd * scale))

    def boxes(self, text: str, boxes: list[Rect]) -> None:
        for char, box in zip(text, boxes, strict=False):
            if char == " ":
                continue
            left, top, right, bottom = rect_px(box, self.dpi)
            height = bottom - top
            glyph = self._glyph(char, round(height * self.writer.size * 1.25))
            cx = (left + right) / 2 + self._jitter(right - left)
            cy = (top + bottom) / 2 + self._jitter(height)
            self._stamp(glyph, cx, cy)

    def line(self, text: str, region: Rect) -> None:
        left, top, right, bottom = rect_px(region, self.dpi)
        height = bottom - top
        size = round(height * self.writer.size * 1.3)
        available = (right - left) - height * 0.4
        while size > 12:
            font = self._font(text, size)
            width = sum(font.getlength(c) for c in text) * self.writer.spacing
            if width <= available:
                break
            size -= 2
        font = self._font(text, size)
        x = left + height * 0.2
        drift = math.tan(math.radians(self.writer.baseline_drift_deg))
        start = x
        for char in text:
            advance = font.getlength(char) * self.writer.spacing
            if char != " ":
                cy = (top + bottom) / 2 + (x - start) * drift + self._jitter(height)
                self._stamp(self._glyph(char, size), x + advance / 2, cy)
            x += advance

    def tick(self, box: Rect) -> None:
        left, top, right, bottom = rect_px(box, self.dpi)
        w, h = right - left, bottom - top
        width = max(2, round(self.px(0.35)) + self.writer.stroke)

        def p(fx: float, fy: float) -> tuple[float, float]:
            return (left + (fx + self._jitter(0.6)) * w, top + (fy + self._jitter(0.6)) * h)

        if self.writer.tick == "check":
            self.draw.line([p(0.15, 0.55), p(0.4, 0.85), p(0.95, 0.05)], fill=self.writer.ink,
                           width=width, joint="curve")  # fmt: skip
        elif self.writer.tick == "cross":
            self.draw.line([p(0.15, 0.15), p(0.85, 0.85)], fill=self.writer.ink, width=width)
            self.draw.line([p(0.85, 0.15), p(0.15, 0.85)], fill=self.writer.ink, width=width)
        else:
            inset = 0.22
            self.draw.rectangle(
                (left + w * inset, top + h * inset, right - w * inset, bottom - h * inset),
                fill=self.writer.ink,
            )

    def signature(self, region: Rect) -> None:
        left, top, right, bottom = rect_px(region, self.dpi)
        w, h = right - left, bottom - top
        width = max(2, round(self.px(0.3)) + self.writer.stroke)
        x = left + w * self.rng.uniform(0.08, 0.2)
        for _ in range(int(self.rng.integers(2, 5))):
            points = [(x, top + h * self.rng.uniform(0.3, 0.75))]
            for _ in range(3):
                points.append(
                    (points[-1][0] + w * self.rng.uniform(0.04, 0.2),
                     top + h * self.rng.uniform(0.15, 0.85))
                )  # fmt: skip
            self.draw.line(_bezier(points, 40), fill=self.writer.ink, width=width, joint="curve")
            x = min(points[-1][0], left + w * 0.75)

    def photo(self, region: Rect) -> None:
        """An abstract head-and-shoulders placeholder: clearly not a real person's photo."""
        inset = self.px(1.5)
        left, top, right, bottom = rect_px(region, self.dpi)
        box = (round(left + inset), round(top + inset), round(right - inset), round(bottom - inset))
        w, h = box[2] - box[0], box[3] - box[1]
        background = int(self.rng.integers(150, 225))
        patch = Image.new("L", (w, h), background)
        d = ImageDraw.Draw(patch)
        tone = int(self.rng.integers(40, 120))
        d.ellipse((w * 0.3, h * 0.12, w * 0.7, h * 0.55), fill=tone)
        d.chord((w * 0.08, h * 0.55, w * 0.92, h * 1.35), 180, 360, fill=tone - 20)
        noise = self.rng.normal(0, 6, size=(h, w))
        pixels = np.clip(np.asarray(patch, dtype=np.float64) + noise, 0, 255).astype(np.uint8)
        patch = Image.fromarray(pixels, mode="L").filter(ImageFilter.GaussianBlur(1.2))
        self.page.paste(patch, box[:2])


def _bezier(points: list[tuple[float, float]], steps: int) -> list[tuple[float, float]]:
    p = np.asarray(points, dtype=np.float64)
    t = np.linspace(0, 1, steps)[:, None]
    curve = (
        (1 - t) ** 3 * p[0] + 3 * (1 - t) ** 2 * t * p[1] + 3 * (1 - t) * t**2 * p[2] + t**3 * p[3]
    )
    return [(float(x), float(y)) for x, y in curve]


def write_field(pen: Pen, field: FieldDef, value: Value) -> None:
    """Put ``value.written`` on the page. Empty values leave the field blank."""
    if value.is_empty or value.written is False:
        return
    spec, written = field.spec, value.written
    if isinstance(spec, CheckboxSpec):
        pen.tick(field.region)
    elif isinstance(spec, RadioGroupSpec):
        pen.tick(next(o.region for o in spec.options if o.value == written))
    elif isinstance(spec, PresenceSpec):
        (pen.signature if spec.type.value == "signature" else pen.photo)(field.region)
    elif isinstance(spec, CharBoxesSpec | DateSpec) and char_boxes(field):
        pen.boxes(str(written), char_boxes(field))
    elif isinstance(spec, TextLineSpec | DateSpec):
        pen.line(str(written), field.region)
