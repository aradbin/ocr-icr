"""Building blocks shared by the schemas."""

from __future__ import annotations

import re
import unicodedata
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

SCHEMA_MAJOR_MINOR: Final = "1.0"
"""Schema line implemented by this code (frozen at 1.0.0 in Phase 1, ADR 0006 addendum)."""
SCHEMA_VERSION: Final = f"{SCHEMA_MAJOR_MINOR}.0"
"""What this build writes."""
READABLE_LINES: Final = ("0.1", SCHEMA_MAJOR_MINOR)
"""What this build reads: 1.0.x, and the 0.1.x draft it froze (1.0 only added to it, so a
0.1 document is a valid 1.0 document). Published Form Definitions are immutable, so 0.1 stays
readable for good."""

Slug = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(?:[.\-][a-z0-9_]+)*$", max_length=64)
]
"""Lowercase identifier for forms, plugins, codes: ``demo_bank.aof``, ``nid_format``."""

FieldName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
SemVer = Annotated[
    str, StringConstraints(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$", max_length=32)
]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Probability = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
Millimetres = Annotated[float, Field(ge=0.0, le=2000.0, allow_inf_nan=False)]
OpaqueId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")]
"""Opaque identifier inside a dataset. Must never be derived from personal data."""


def _check_relative_path(value: str) -> str:
    parts = value.split("/")
    if (
        len(value) > 512
        or not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]*", p) for p in parts)
        or any(p in {".", ".."} for p in parts)
    ):
        raise ValueError("must be a relative path of [A-Za-z0-9._-] segments without '.' or '..'")
    return value


RelativePath = Annotated[str, AfterValidator(_check_relative_path)]


def nfc(value: str) -> str:
    """Unicode NFC normalization (BUILD_PLAN §4.3): equal text compares equal."""
    return unicodedata.normalize("NFC", value)


NfcText = Annotated[str, AfterValidator(nfc)]


def check_schema_version(value: str) -> str:
    lines = "|".join(re.escape(line) for line in READABLE_LINES)
    if not re.fullmatch(rf"(?:{lines})\.(0|[1-9]\d*)", value):
        raise ValueError("unsupported schema_version; this build reads 1.0.x and 0.1.x")
    return value


SchemaVersion = Annotated[str, AfterValidator(check_schema_version)]


class StrictModel(BaseModel):
    """Immutable, closed models: unknown keys are errors, never silently ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class Rect(StrictModel):
    """Axis-aligned rectangle in millimetres, origin at the template page's top-left, y down."""

    x: Millimetres
    y: Millimetres
    width: Annotated[float, Field(gt=0.0, le=2000.0, allow_inf_nan=False)]
    height: Annotated[float, Field(gt=0.0, le=2000.0, allow_inf_nan=False)]

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    def contains(self, other: Rect, tolerance: float = 1e-6) -> bool:
        return (
            other.x >= self.x - tolerance
            and other.y >= self.y - tolerance
            and other.right <= self.right + tolerance
            and other.bottom <= self.bottom + tolerance
        )


class PageSize(StrictModel):
    width: Annotated[float, Field(gt=0.0, le=2000.0, allow_inf_nan=False)]
    height: Annotated[float, Field(gt=0.0, le=2000.0, allow_inf_nan=False)]

    def bounds(self) -> Rect:
        return Rect(x=0.0, y=0.0, width=self.width, height=self.height)


class LocalizedText(StrictModel):
    """Display text. English is required; Bangla is optional until the Bangla UI (Phase 6)."""

    en: Annotated[NfcText, StringConstraints(min_length=1, max_length=500)]
    bn: Annotated[NfcText, StringConstraints(min_length=1, max_length=500)] | None = None
