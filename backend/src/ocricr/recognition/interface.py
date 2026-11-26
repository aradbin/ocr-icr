"""The ``Recognizer`` plugin interface (BUILD_PLAN §4.2 item 2; ADR 0036).

A recognizer gets one field's image, already aligned to the template, and the field's definition
as hints (type, charset, script). It returns value candidates with a confidence, highest first.
Phase 1 has one plugin, presence detection for photos and signatures. Phase 2's models implement
the same interface.

Recognizers never see document identifiers, other fields or anything outside the crop, and they
never log values: a crop holds personal data.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

from ocricr.core.schemas.formdef import FieldDef
from ocricr.core.schemas.result import ComponentRef, FieldValue

type Gray = NDArray[np.uint8]

MAX_CANDIDATES: Final = 5
"""Top-k alternatives a recognizer may return."""


class UnsupportedFieldError(ValueError):
    """The recognizer was asked to read a field type it does not support."""


@dataclass(frozen=True, slots=True)
class FieldImage:
    """One field's crop in the template frame: the field region plus ``margin_mm`` on each side."""

    field: FieldDef
    image: Gray
    """The scan, normalized grey (paper near 255), warped into the template frame."""
    template: Gray
    """The blank template at the same geometry: what the printed form alone looks like."""
    dpi: float
    margin_mm: float

    def __post_init__(self) -> None:
        if self.image.shape != self.template.shape or self.image.ndim != 2:
            raise ValueError("image and template must be 2-D arrays of the same shape")
        if self.dpi <= 0 or self.margin_mm < 0:
            raise ValueError("dpi must be positive and the margin not negative")

    def region(self, inset_mm: float = 0.0) -> tuple[slice, slice]:
        """Rows and columns of the field's own region, shrunk by ``inset_mm`` on each side."""
        px = self.dpi / 25.4
        height, width = self.image.shape
        top = min(height, round((self.margin_mm + inset_mm) * px))
        left = min(width, round((self.margin_mm + inset_mm) * px))
        bottom = max(top, height - round((self.margin_mm + inset_mm) * px))
        right = max(left, width - round((self.margin_mm + inset_mm) * px))
        return slice(top, bottom), slice(left, right)


@dataclass(frozen=True, slots=True)
class Candidate:
    value: FieldValue
    confidence: float
    """0-1. Calibrated only if the recognition says so."""


@dataclass(frozen=True, slots=True)
class Recognition:
    candidates: tuple[Candidate, ...]
    """Highest confidence first; at most ``MAX_CANDIDATES``."""
    component: ComponentRef
    calibrated: bool
    """Whether confidences are calibrated probabilities. Routing only trusts calibrated ones."""
    signals: Mapping[str, float] = field(default_factory=dict)
    """Small numeric measurements for diagnostics (e.g. ``ink_ratio``). Never values or text."""

    def __post_init__(self) -> None:
        confidences = [c.confidence for c in self.candidates]
        if not self.candidates or len(self.candidates) > MAX_CANDIDATES:
            raise ValueError(f"a recognition has 1 to {MAX_CANDIDATES} candidates")
        if any(not 0.0 <= c <= 1.0 for c in confidences):
            raise ValueError("confidences must be between 0 and 1")
        if confidences != sorted(confidences, reverse=True):
            raise ValueError("candidates must be ordered by confidence, highest first")

    @property
    def best(self) -> Candidate:
        return self.candidates[0]


@runtime_checkable
class Recognizer(Protocol):
    @property
    def component(self) -> ComponentRef:
        """Name and exact version, recorded with every result (traceability)."""
        ...

    def supports(self, field: FieldDef) -> bool: ...

    def recognize(self, crop: FieldImage) -> Recognition:
        """Read one field. Deterministic; must not modify ``crop``. Raises
        ``UnsupportedFieldError`` for a field it does not support."""
        ...


class Recognizers:
    """The installed recognizers, in order of preference."""

    def __init__(self, recognizers: Sequence[Recognizer]) -> None:
        self._recognizers = tuple(recognizers)

    def for_field(self, field: FieldDef) -> Recognizer | None:
        return next((r for r in self._recognizers if r.supports(field)), None)

    def __iter__(self) -> Iterator[Recognizer]:
        return iter(self._recognizers)
