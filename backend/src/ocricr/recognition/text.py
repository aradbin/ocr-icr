"""Text lines, character boxes and dates, read by a line model (demo plan item 3; ADR 0045).

The printed form is removed first (``presence.ink``), so box lines and labels don't reach the
model, and only characters the field accepts can come out (``validation.keying_rules``).

- **Text lines** are cut to their ink and read as one line.
- **Character boxes** are read as one row, because the model reads lines better than lone
  characters. If it finds as many characters as there are written-in boxes, each goes to its box.
  Otherwise each written-in box takes the likeliest character at its place. Empty boxes between
  written ones are spaces.
- **Dates** in boxes are the same with digits only; written dates are read as lines.

An empty field gives ``None``. Fields that may hold Bangla are not supported and stay with people.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

import numpy as np

from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    DateSpec,
    FieldDef,
    Script,
    TextLineSpec,
)
from ocricr.core.schemas.result import ComponentRef
from ocricr.recognition.ctc import LineReader
from ocricr.recognition.interface import (
    Candidate,
    FieldImage,
    Gray,
    Recognition,
    UnsupportedFieldError,
)
from ocricr.recognition.presence import INK_DELTA, ink, ink_ratio
from ocricr.validation.api import keying_rules

READER_VERSION: Final = "1"
"""Raised when this module reads differently with the same model."""
EMPTY_RATIO: Final = 0.002
"""Less ink than this share of the field: nothing is written (ADR 0017 baseline)."""
EMPTY_INSET_MM: Final = 0.8
EMPTY_CONFIDENCE: Final = 0.9
BOX_INK_RATIO: Final = 0.012
"""A box with more ink than this is written in."""
BOX_INSET_MM: Final = 0.3
OUTSIDE_LINE_MM: Final = -1.0
OUTSIDE_BOXES_MM: Final = -0.5
"""How far outside its region a field is read: strokes cross the border."""
PADDING_PX: Final = 6
_ASCII: Final = "".join(chr(c) for c in range(32, 127))


@lru_cache(maxsize=256)
def _allowed(pattern: str) -> str:
    return "".join(c for c in _ASCII if re.fullmatch(pattern, c))


@dataclass(frozen=True, slots=True)
class _Text:
    value: str
    confidence: float


def _trim(image: Gray) -> Gray | None:
    """``image`` cut to its ink plus a little padding; None if there is hardly any."""
    dark = image < 255 - INK_DELTA
    rows, cols = np.flatnonzero(dark.sum(axis=1) > 1), np.flatnonzero(dark.sum(axis=0) > 1)
    if not rows.size or not cols.size:
        return None
    top, left = max(0, rows[0] - PADDING_PX), max(0, cols[0] - PADDING_PX)
    trimmed: Gray = image[top : rows[-1] + PADDING_PX + 1, left : cols[-1] + PADDING_PX + 1]
    return trimmed


def box_spans_mm(field: FieldDef) -> list[tuple[float, float]]:
    """Left and right edge of each character box, relative to the field's region."""
    spec = field.spec
    if isinstance(spec, CharBoxesSpec):
        if spec.boxes is not None:
            return [(b.x - field.region.x, b.right - field.region.x) for b in spec.boxes]
        count = spec.count
    elif isinstance(spec, DateSpec) and spec.box_count is not None:
        count = spec.box_count
    else:
        raise UnsupportedFieldError(field.type.value)
    width = field.region.width / count
    return [(i * width, (i + 1) * width) for i in range(count)]


class TextRecognizer:
    def __init__(self, reader: LineReader) -> None:
        self._reader = reader
        model = reader.component
        self.component: Final = ComponentRef(
            name=model.name,
            version=f"{model.version}+reader.{READER_VERSION}",
            artifact_sha256=model.artifact_sha256,
        )

    def supports(self, field: FieldDef) -> bool:
        return field.script is Script.LATIN and isinstance(
            field.spec, TextLineSpec | CharBoxesSpec | DateSpec
        )

    def recognize(self, crop: FieldImage) -> Recognition:
        field = crop.field
        if not self.supports(field):
            raise UnsupportedFieldError(field.type.value)
        ratio = ink_ratio(crop, EMPTY_INSET_MM)
        if ratio < EMPTY_RATIO:
            read = None
        elif isinstance(field.spec, TextLineSpec) or (
            isinstance(field.spec, DateSpec) and field.spec.box_count is None
        ):
            read = self._line(crop)
        else:
            read = self._boxes(crop)
        if read is None:
            best = Candidate(None, EMPTY_CONFIDENCE)
        else:
            best = Candidate(read.value or None, round(read.confidence, 4))
        return Recognition((best,), self.component, False, {"ink_ratio": round(ratio, 5)})

    @staticmethod
    def _characters(field: FieldDef) -> tuple[str, bool]:
        if isinstance(field.spec, DateSpec):
            return "0123456789", False
        rules = keying_rules(field)
        return _allowed(rules.pattern or ".*"), rules.uppercase

    def _line(self, crop: FieldImage) -> _Text | None:
        clean: Gray = 255 - ink(crop)
        rows, cols = crop.region(OUTSIDE_LINE_MM)
        image = _trim(clean[rows, cols])
        if image is None:
            return None
        allowed, uppercase = self._characters(crop.field)
        text, confidence = self._reader.read(image, allowed, uppercase=uppercase).text()
        return _Text(text.strip(), confidence)

    def _boxes(self, crop: FieldImage) -> _Text | None:
        clean: Gray = 255 - ink(crop)
        row: Gray = clean[crop.region(OUTSIDE_BOXES_MM)[0]]
        px, width = crop.dpi / 25.4, row.shape[1]
        spans = [
            ((a + crop.margin_mm) * px, (b + crop.margin_mm) * px)
            for a, b in box_spans_mm(crop.field)
        ]
        inset = BOX_INSET_MM * px
        written = [
            i
            for i, (a, b) in enumerate(spans)
            if (row[:, round(a + inset) : round(b - inset)] < 255 - INK_DELTA).mean()
            > BOX_INK_RATIO
        ]
        if not written:
            return None
        allowed, uppercase = self._characters(crop.field)
        reading = self._reader.read(row, allowed.replace(" ", ""), uppercase=uppercase)
        text, confidence = reading.text()
        if len(text) == len(written):
            found = dict(zip(written, text, strict=True))
        else:
            boxes = {i: reading.between(spans[i][0] / width, spans[i][1] / width) for i in written}
            found = {i: c or " " for i, (c, _) in boxes.items()}  # unread: 0 confidence
            confidence = min(p for _, p in boxes.values())
        filled = (found.get(i, " ") for i in range(written[-1] + 1))
        return _Text("".join(filled).strip(), confidence)
