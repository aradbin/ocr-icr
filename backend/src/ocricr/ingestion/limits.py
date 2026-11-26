"""Intake limits checked before and during decoding (Phase 1 plan §5.4, threats T01, T04, T05).

Defaults suit an AOF scanned at 300 DPI. Tenants may change them, but never above the hard caps.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Final, Self


@dataclass(frozen=True, slots=True)
class IntakeLimits:
    max_file_bytes: int = 100 * 1024 * 1024
    max_pages: int = 200
    max_pixels_per_page: int = 80_000_000
    """A3 at 600 DPI is about 70 megapixels."""
    page_seconds: float = 20.0
    """Wall-clock time allowed per page; also the time allowed to read the file's structure."""
    memory_bytes: int = 1536 * 1024 * 1024
    """Address-space limit of the decoding process."""

    def __post_init__(self) -> None:
        for f in fields(self):
            if getattr(self, f.name) <= 0:
                raise ValueError(f"{f.name} must be positive")

    def within(self, caps: IntakeLimits) -> Self:
        """Return self, or raise if any limit exceeds ``caps`` (the hard caps)."""
        for f in fields(self):
            if getattr(self, f.name) > getattr(caps, f.name):
                raise ValueError(f"{f.name} exceeds its hard cap")
        return self

    def as_dict(self) -> dict[str, float]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict[str, float]) -> Self:
        values = {f.name: type(getattr(DEFAULT_LIMITS, f.name))(data[f.name]) for f in fields(cls)}
        return cls(**values).within(HARD_CAPS)


HARD_CAPS: Final = IntakeLimits(
    max_file_bytes=500 * 1024 * 1024,
    max_pages=1000,
    max_pixels_per_page=150_000_000,
    page_seconds=60.0,
    memory_bytes=4096 * 1024 * 1024,
)
DEFAULT_LIMITS: Final = IntakeLimits()
