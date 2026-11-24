"""Non-form pages and page-level marks: stamps, blank duplex backs, attachment pages."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from ocricr.core.schemas.common import Rect
from synthgen import fonts
from synthgen.geometry import mm_to_px


def stamp(
    page: Image.Image,
    dpi: int,
    centre_mm: tuple[float, float],
    lines: tuple[str, str, str],
    rng: np.random.Generator,
) -> Rect:
    """Press a round stamp with three text lines at ``centre_mm``; returns its bounding box (mm)."""
    radius_mm = float(rng.uniform(11, 15))
    r = round(mm_to_px(radius_mm, dpi))
    layer = Image.new("L", (2 * r + 8, 2 * r + 8), 0)
    d = ImageDraw.Draw(layer)
    d.ellipse((4, 4, 2 * r + 4, 2 * r + 4), outline=255, width=max(3, r // 18))
    inner = round(r * 0.78)
    c = r + 4
    d.ellipse((c - inner, c - inner, c + inner, c + inner), outline=255, width=max(2, r // 30))
    font = fonts.load("lato_bold", max(10, round(r * 0.2)))
    for text, dy in zip(lines, (-0.32, 0.0, 0.32), strict=True):
        d.text((c, c + dy * r), text, font=font, fill=255, anchor="mm")
    layer = layer.rotate(float(rng.uniform(-35, 35)), resample=Image.Resampling.BILINEAR)
    strength = float(rng.uniform(0.45, 0.8))
    ink = int(rng.integers(60, 140))
    x = round(mm_to_px(centre_mm[0], dpi)) - layer.width // 2
    y = round(mm_to_px(centre_mm[1], dpi)) - layer.height // 2
    mask = layer.point(lambda v: round(v * strength))
    page.paste(Image.new("L", layer.size, ink), (x, y), mask)
    size_mm = layer.width * 25.4 / dpi
    return Rect(
        x=max(0.0, centre_mm[0] - size_mm / 2),
        y=max(0.0, centre_mm[1] - size_mm / 2),
        width=size_mm,
        height=size_mm,
    )


def blank_back(front: Image.Image, rng: np.random.Generator) -> Image.Image:
    """Back of a page: blank, with faint mirrored show-through of the front."""
    show_through = float(rng.uniform(0.0, 0.08))
    mirrored = np.asarray(ImageOps.mirror(front), dtype=np.float64)
    pixels = 255 - (255 - mirrored) * show_through
    return Image.fromarray(pixels.astype(np.uint8), mode="L")


def attachment(size: tuple[int, int], dpi: int, rng: np.random.Generator) -> Image.Image:
    """A photocopied identity card, clearly synthetic and not modelled on any real document."""
    page = Image.new("L", size, 255)
    d = ImageDraw.Draw(page)

    def px(mm: float) -> int:
        return round(mm_to_px(mm, dpi))

    x0, y0 = px(float(rng.uniform(20, 60))), px(float(rng.uniform(20, 60)))
    w, h = px(128), px(81)
    d.rounded_rectangle(
        (x0, y0, x0 + w, y0 + h),
        radius=px(4),
        fill=int(rng.integers(150, 210)),
        outline=40,
        width=px(0.5),
    )
    title = fonts.load("lato_bold", px(4))
    body = fonts.load("lato", px(3))
    d.text((x0 + px(6), y0 + px(5)), "SYNTHETIC IDENTITY CARD COPY", font=title, fill=20)
    d.text((x0 + px(6), y0 + px(11)), "Not a real document. Test data only.", font=body, fill=30)
    d.rectangle((x0 + px(6), y0 + px(20), x0 + px(36), y0 + px(58)), fill=90)
    for i in range(5):
        length = px(float(rng.uniform(40, 80)))
        y = y0 + px(22 + 8 * i)
        d.rectangle((x0 + px(42), y, x0 + px(42) + length, y + px(2.5)), fill=60)
    for i in range(int(rng.integers(20, 40))):
        x = x0 + px(6) + i * px(2.6)
        d.rectangle((x, y0 + px(64), x + px(float(rng.uniform(0.4, 1.6))), y0 + px(74)), fill=10)
    return page
