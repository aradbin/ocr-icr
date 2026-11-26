"""Photo and signature presence from ink after template drop-out (ADR 0017 prototype; ADR 0036).

Ink is where the scan is clearly darker than the (slightly thickened) template, so the printed box
and label don't count. A field is ``present`` when enough of its region, away from the border, is
ink. The confidence grows with the distance from the threshold; it is **not calibrated**, so the
operator confirms every presence field (Phase 1 plan §5.7).
"""

from __future__ import annotations

from typing import Final

import numpy as np

from ocricr.core.schemas.formdef import FieldDef, FieldType
from ocricr.core.schemas.result import ComponentRef
from ocricr.recognition.interface import (
    Candidate,
    FieldImage,
    Gray,
    Recognition,
    UnsupportedFieldError,
)

INK_DELTA: Final = 60
"""Grey-level drop below the template that counts as ink."""
PRESENCE_RATIO: Final = 0.01
"""Share of the region's pixels that must be ink for ``present``."""
INSET_MM: Final = 1.5
"""Border of the region left out: box lines, slight misalignment, the next field's strokes."""


def ink(crop: FieldImage) -> Gray:
    """Grey-level drop of the scan below the template, with the template's lines thickened by
    one pixel so blur and residual misalignment don't leave edges."""
    padded = np.pad(crop.template, 1, mode="edge")
    rows, cols = crop.template.shape
    thick = np.minimum.reduce(
        [padded[1 + a : rows + 1 + a, 1 + b : cols + 1 + b] for a in (-1, 0, 1) for b in (-1, 0, 1)]
    )
    drop = thick.astype(np.int16) - crop.image.astype(np.int16)
    result: Gray = np.clip(drop, 0, 255).astype(np.uint8)
    return result


def ink_ratio(crop: FieldImage, inset_mm: float = INSET_MM) -> float:
    rows, cols = crop.region(inset_mm)
    region = ink(crop)[rows, cols]
    return float((region > INK_DELTA).mean()) if region.size else 0.0


def _confidence(ratio: float) -> float:
    """Distance from the threshold, relative to it, mapped to 0.5-0.99."""
    distance = abs(ratio - PRESENCE_RATIO) / PRESENCE_RATIO
    return round(min(0.99, 0.5 + 0.5 * min(distance, 1.0)), 4)


class PresenceRecognizer:
    """``present`` / ``absent`` for photo and signature fields."""

    component: Final = ComponentRef(name="presence.ink_ratio", version="1.0.0")

    def supports(self, field: FieldDef) -> bool:
        return field.type in (FieldType.PHOTO, FieldType.SIGNATURE)

    def recognize(self, crop: FieldImage) -> Recognition:
        if not self.supports(crop.field):
            raise UnsupportedFieldError(crop.field.type.value)
        ratio = ink_ratio(crop)
        present = ratio > PRESENCE_RATIO
        confidence = _confidence(ratio)
        return Recognition(
            candidates=(
                Candidate(present, confidence),
                Candidate(not present, round(1.0 - confidence, 4)),
            ),
            component=self.component,
            calibrated=False,
            signals={"ink_ratio": round(ratio, 5)},
        )
