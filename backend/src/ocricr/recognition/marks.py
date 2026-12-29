"""Checkboxes and radio groups, from ink inside their tick boxes (ADR 0017 prototype; ADR 0044).

The confidence is the distance from the threshold, **not calibrated**: a person confirms every
value.
"""

from __future__ import annotations

from typing import Final

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import CheckboxSpec, FieldDef, RadioGroupSpec
from ocricr.core.schemas.result import ComponentRef
from ocricr.recognition.interface import (
    MAX_CANDIDATES,
    Candidate,
    FieldImage,
    Gray,
    Recognition,
    UnsupportedFieldError,
)
from ocricr.recognition.presence import INK_DELTA, ink

TICK_RATIO: Final = 0.04
"""Share of a tick box that must be ink for ``ticked``."""
INSET_MM: Final = 0.6


def _confidence(ratio: float) -> float:
    return round(min(0.99, 0.5 + 0.5 * min(abs(ratio - TICK_RATIO) / TICK_RATIO, 1.0)), 4)


def _box_ratio(marks: Gray, crop: FieldImage, box: Rect) -> float:
    px, region = crop.dpi / 25.4, crop.field.region
    left = (box.x - region.x + crop.margin_mm + INSET_MM) * px
    top = (box.y - region.y + crop.margin_mm + INSET_MM) * px
    right = left + (box.width - 2 * INSET_MM) * px
    bottom = top + (box.height - 2 * INSET_MM) * px
    inside = marks[max(0, round(top)) : round(bottom), max(0, round(left)) : round(right)]
    return float((inside > INK_DELTA).mean()) if inside.size else 0.0


class MarkRecognizer:
    """Ticked or not, or which option is ticked (``None``: none of them)."""

    component: Final = ComponentRef(name="marks.ink_ratio", version="1.0.0")

    def supports(self, field: FieldDef) -> bool:
        return isinstance(field.spec, CheckboxSpec | RadioGroupSpec)

    def recognize(self, crop: FieldImage) -> Recognition:
        spec, marks = crop.field.spec, ink(crop)
        candidates: tuple[Candidate, ...]
        if isinstance(spec, CheckboxSpec):
            ratio = _box_ratio(marks, crop, crop.field.region)
            ticked, confidence = ratio > TICK_RATIO, _confidence(ratio)
            candidates = (
                Candidate(ticked, confidence),
                Candidate(not ticked, round(1.0 - confidence, 4)),
            )
        elif isinstance(spec, RadioGroupSpec):
            ranked = sorted(
                ((_box_ratio(marks, crop, o.region), o.value) for o in spec.options), reverse=True
            )
            ratio = ranked[0][0]
            ticks = [value for r, value in ranked if r > TICK_RATIO][:MAX_CANDIDATES]
            if not ticks:
                candidates = (Candidate(None, _confidence(ratio)),)
            else:  # more than one tick: all are candidates, and none is likely
                share = round(_confidence(ratio) / len(ticks), 4)
                candidates = tuple(Candidate(value, share) for value in ticks)
        else:
            raise UnsupportedFieldError(crop.field.type.value)
        return Recognition(candidates, self.component, False, {"ink_ratio": round(ratio, 5)})
