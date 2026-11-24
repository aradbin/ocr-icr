"""Synthetic writers: each has one consistent handwriting style for every form they fill.

Datasets are split by writer (``group_key``), mirroring the real golden set's split by
writer/branch, so a model is never tested on handwriting it was trained on.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

import numpy as np

from synthgen import fonts


@dataclass(frozen=True, slots=True)
class WriterStyle:
    writer_id: str
    font: str
    bengali_font: str
    size: float
    """Glyph height as a share of the box or line height."""
    slant: float
    """Horizontal shear; negative leans left."""
    rotation_sd: float
    """Per-character rotation jitter, degrees."""
    offset_sd: float
    """Per-character position jitter, share of box size."""
    baseline_drift_deg: float
    spacing: float
    ink: int
    """Grey level of the ink (0 = black)."""
    stroke: int
    """Extra stroke width in pixels (pen thickness)."""
    tick: Literal["check", "cross", "fill"]
    case: Literal["as_written", "upper"]
    """How the writer writes free-text lines."""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_writer(index: int, seed: int) -> WriterStyle:
    rng = np.random.default_rng(np.random.SeedSequence([seed, 7_000_000 + index]))
    latin = fonts.by_role("handwriting_latin")
    bengali = fonts.by_role("handwriting_bengali")
    tick: Literal["check", "cross", "fill"] = ("check", "cross", "fill")[
        int(rng.choice(3, p=[0.65, 0.3, 0.05]))
    ]
    case: Literal["as_written", "upper"] = "upper" if rng.random() < 0.5 else "as_written"
    return WriterStyle(
        writer_id=f"w{index:04d}",
        font=latin[index % len(latin)].key,
        bengali_font=bengali[int(rng.integers(len(bengali)))].key,
        size=float(rng.uniform(0.55, 0.8)),
        slant=float(rng.uniform(-0.15, 0.3)),
        rotation_sd=float(rng.uniform(0.5, 4.0)),
        offset_sd=float(rng.uniform(0.01, 0.06)),
        baseline_drift_deg=float(rng.normal(0, 0.6)),
        spacing=float(rng.uniform(0.95, 1.15)),
        ink=int(rng.integers(10, 80)),
        stroke=int(rng.choice(3, p=[0.6, 0.3, 0.1])),
        tick=tick,
        case=case,
    )


def assign_splits(writer_count: int) -> list[str]:
    """Split names per writer index: 70% train, then dev, calibration and test, each non-empty."""
    if writer_count < 4:
        raise ValueError("need at least 4 writers so every split gets its own writers")
    held_out = max(1, round(writer_count * 0.1))
    train = writer_count - 3 * held_out
    return ["train"] * train + ["dev"] * held_out + ["calibration"] * held_out + ["test"] * held_out
