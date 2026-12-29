"""Blank pages from a PDF or image file, straightened and at one resolution.

A customer's file is untrusted: it is decoded in the sandbox like any upload (ADR 0022).
"""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from ocricr.ingestion.api import DEFAULT_LIMITS, SNIFF_BYTES, SandboxDecoder, detect_kind
from ocricr.pipeline.quality import assess

type Gray = NDArray[np.uint8]

DPI: Final = 300
A4_WIDTH_MM: Final = 210.0
LOW_DPI: Final = 150.0
SKEW_DEGREES: Final = 0.1


class SetupError(ValueError):
    """A problem the engineer can fix; the message is for their terminal."""


@dataclass(frozen=True, slots=True)
class BlankPage:
    source_page: int
    """1-based page in the customer's file."""
    image: Gray
    """Straight, at ``DPI``."""
    notes: tuple[str, ...] = ()

    @property
    def size_mm(self) -> tuple[float, float]:
        height, width = self.image.shape
        return width * 25.4 / DPI, height * 25.4 / DPI


def prepare(image: Image.Image, dpi: float | None, source_page: int) -> BlankPage:
    notes = []
    if dpi is None:
        dpi = image.width * 25.4 / A4_WIDTH_MM
        notes.append("the file gives no resolution; assumed the page is 210 mm wide (A4)")
    if dpi < LOW_DPI:
        notes.append(
            f"only {dpi:.0f} DPI, enlarged; if boxes are missed, export this page at 300 DPI"
        )
    gray = image.convert("L")
    skew = assess(np.asarray(gray, dtype=np.uint8), dpi, 8).skew_degrees
    if abs(skew) > SKEW_DEGREES:
        gray = gray.rotate(skew, resample=Image.Resampling.BICUBIC, fillcolor=255)
        notes.append(f"straightened by {skew:.1f} degrees")
    if abs(dpi - DPI) > 0.5:
        size = (round(gray.width * DPI / dpi), round(gray.height * DPI / dpi))
        gray = gray.resize(size, Image.Resampling.LANCZOS)
    return BlankPage(source_page, np.asarray(gray, dtype=np.uint8), tuple(notes))


def read_blank(path: Path, wanted: Sequence[int] | None = None) -> list[BlankPage]:
    """The ``wanted`` pages (1-based, in that order) of a blank form, or all of them."""
    data = path.read_bytes()
    kind = detect_kind(data[:SNIFF_BYTES])
    if kind is None:
        raise SetupError("not a supported file type (PDF, TIFF, PNG or JPEG)")
    pages: dict[int, BlankPage] = {}
    for page in SandboxDecoder().decode(data, kind, DEFAULT_LIMITS):
        number = page.source_index + 1
        if wanted is None or number in wanted:
            with Image.open(io.BytesIO(page.png), formats=["PNG"]) as image:
                pages[number] = prepare(image, page.dpi_x, number)
    missing = sorted(set(wanted or ()) - set(pages))
    if missing:
        raise SetupError(f"the file has no page {missing[0]}")
    return [pages[n] for n in (wanted or sorted(pages))]


def parse_pages(text: str) -> list[int]:
    """``2-4,7`` -> [2, 3, 4, 7]."""

    def numbers() -> Iterable[int]:
        for part in text.split(","):
            first, _, last = part.partition("-")
            low, high = int(first), int(last or first)
            if not 1 <= low <= high <= 1000:
                raise ValueError("page numbers start at 1 and ranges go upwards")
            yield from range(low, high + 1)

    found = list(numbers())
    if len(set(found)) != len(found):
        raise ValueError("a page is listed twice")
    return found
