"""Printed props for collection sessions (``docs/data/handwriting-collection.md`` §5): picture
placeholders to paste into photo boxes, and an attachment page to staple behind a form.

Both say SPECIMEN. The picture is a plain silhouette, never a face. The attachment only has to be a
page that isn't part of the form: it has no emblem and resembles no identity document.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from synthgen import fonts
from synthgen.geometry import mm_to_px
from synthgen.sheets import SHEET_DPI, append_pdf

PHOTO_MM = (35.0, 45.0)


def _px(mm: float) -> int:
    return round(mm_to_px(mm, SHEET_DPI))


def photo_page(size_mm: tuple[float, float] = PHOTO_MM) -> Image.Image:
    """An A4 page of picture placeholders to cut out along their frames."""
    page = Image.new("L", (_px(210), _px(297)), 255)
    draw = ImageDraw.Draw(page)
    width, height = size_mm
    columns, rows = int(186 // (width + 4)), int(273 // (height + 4))
    if columns < 1 or rows < 1:
        raise ValueError("the photo size does not fit an A4 page")
    font = fonts.load("lato_bold", _px(width * 0.12))
    for row in range(rows):
        for column in range(columns):
            x, y = 12 + column * (width + 4), 12 + row * (height + 4)

            def box(x0: float, y0: float, x1: float, y1: float) -> tuple[int, int, int, int]:
                return (
                    _px(x + x0 * width),  # noqa: B023 - used within this iteration only
                    _px(y + y0 * height),  # noqa: B023
                    _px(x + x1 * width),  # noqa: B023
                    _px(y + y1 * height),  # noqa: B023
                )

            draw.ellipse(box(0.32, 0.12, 0.68, 0.46), fill=0)
            draw.chord(box(0.14, 0.5, 0.86, 1.1), 180, 360, fill=0)
            draw.rectangle(box(0, 0.82, 1, 1), fill=255)
            draw.rectangle(box(0, 0, 1, 1), outline=0, width=2)
            middle = (_px(x + width / 2), _px(y + height * 0.91))
            draw.text(middle, "SPECIMEN", font=font, fill=0, anchor="mm")
    return page


def attachment_page() -> Image.Image:
    page = Image.new("L", (_px(210), _px(297)), 255)
    draw = ImageDraw.Draw(page)
    draw.rectangle((_px(25), _px(30), _px(185), _px(150)), outline=0, width=_px(0.6))
    centre = _px(105)
    big, small = fonts.load("lato_bold", _px(16)), fonts.load("lato", _px(5))
    draw.text((centre, _px(65)), "SPECIMEN", font=big, fill=0, anchor="mm")
    for line, y in (("Attachment page for testing", 90), ("Not an identity document", 99)):
        draw.text((centre, _px(y)), line, font=small, fill=0, anchor="mm")
    for i in range(4):
        draw.line([(_px(45), _px(115 + 7 * i)), (_px(165), _px(115 + 7 * i))], fill=0, width=3)
    return page


def write_specimens(out: Path, photo_mm: tuple[float, float] = PHOTO_MM) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, page in (("photos", photo_page(photo_mm)), ("attachment", attachment_page())):
        path = out / f"{name}.pdf"
        path.unlink(missing_ok=True)
        append_pdf(path, [page], f"Specimen {name}")
