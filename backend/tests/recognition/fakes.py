"""Stand-ins for a text model, so tests need no model file."""

from __future__ import annotations

import numpy as np

from ocricr.core.schemas.result import ComponentRef
from ocricr.ml.api import FloatArray
from ocricr.recognition.api import PpOcrReader

CHARACTERS = ["", *"0123456789ABCabc", " "]
COMPONENT = ComponentRef(name="fake_rec", version="1.0.0", artifact_sha256="0" * 64)


class FakeNetwork:
    """One output row per 8 pixels: a character where the column has ink, blank elsewhere."""

    output_shape: tuple[int | str | None, ...] = ("n", "t", len(CHARACTERS))

    def __init__(self) -> None:
        self.batches: list[FloatArray] = []

    def run(self, batch: FloatArray) -> FloatArray:
        self.batches.append(batch)
        columns = batch[0, 0, :, : batch.shape[3] // 8 * 8].min(axis=0).reshape(-1, 8).min(axis=1)
        out = np.full((1, len(columns), len(CHARACTERS)), 0.01, dtype=np.float32)
        for i, darkest in enumerate(columns):
            out[0, i, 1 + i % 10 if darkest < 0 else 0] = 0.8
        return out


def fake_reader() -> PpOcrReader:
    return PpOcrReader(COMPONENT, CHARACTERS, FakeNetwork())
