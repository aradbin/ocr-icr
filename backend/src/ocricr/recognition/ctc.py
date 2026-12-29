"""Reading one line image with a CTC text model (ADR 0045).

``LineReader`` is the seam between fields and models: it reads one dark-on-white line image,
limited to the characters a field may hold, and says where in the image each reading comes from.
``PpOcrReader`` implements it for PP-OCR recognizers (adapter ``ppocr_ctc``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import numpy as np
from PIL import Image

from ocricr.core.schemas.result import ComponentRef
from ocricr.ml.api import FloatArray, ModelError, OnnxModel, VerifiedModel
from ocricr.recognition.interface import Gray

ADAPTER: Final = "ppocr_ctc"
HEIGHT: Final = 48
MIN_WIDTH: Final = 48
MAX_WIDTH: Final = 3200
_BLANK: Final = 0


class Network(Protocol):
    """What the reader needs of a model run (``ml.api.OnnxModel``)."""

    @property
    def output_shape(self) -> tuple[int | str | None, ...]: ...

    def run(self, batch: FloatArray) -> FloatArray: ...


@dataclass(frozen=True, slots=True)
class Reading:
    """What the model saw in one line image, limited to the allowed characters."""

    characters: tuple[str, ...]
    """``characters[0]`` is the CTC blank."""
    probabilities: FloatArray
    """One row per position along the line, one column per character."""
    positions: FloatArray
    """Where each row looks, as a share of the image's width (0 left, 1 right)."""

    def text(self) -> tuple[str, float]:
        """Greedy decoding (repeats collapsed, blanks dropped), and the probability of the least
        certain character (0 for no text). Not calibrated."""
        best = self.probabilities.argmax(axis=1)
        letters: list[str] = []
        confidences: list[float] = []
        previous = _BLANK
        for row, index in enumerate(best.tolist()):
            if index != _BLANK:
                p = float(self.probabilities[row, index])
                if index != previous:
                    letters.append(self.characters[index])
                    confidences.append(p)
                else:
                    confidences[-1] = max(confidences[-1], p)
            previous = index
        return "".join(letters), min(confidences, default=0.0)

    def between(self, left: float, right: float) -> tuple[str, float]:
        """The likeliest single character in one part of the line, e.g. one box."""
        inside = (self.positions >= left) & (self.positions < right)
        if not inside.any() or len(self.characters) < 2:
            return "", 0.0
        strongest = self.probabilities[inside, 1:].max(axis=0)
        index = int(strongest.argmax())
        return self.characters[index + 1], float(strongest[index])


class LineReader(Protocol):
    @property
    def component(self) -> ComponentRef: ...

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        """Read ``image`` as one line made only of ``allowed`` characters (a space only if
        listed). With ``uppercase``, a lower-case letter counts towards its capital."""
        ...


class PpOcrReader:
    def __init__(self, component: ComponentRef, characters: Sequence[str], model: Network) -> None:
        if model.output_shape[-1] != len(characters):
            raise ModelError("model_charset_mismatch")
        self.component, self._model = component, model
        self._index = {c: i for i, c in enumerate(characters) if c}

    @classmethod
    def load(cls, model: VerifiedModel, threads: int = 1) -> PpOcrReader:
        if model.manifest.adapter != ADAPTER or "charset" not in model.files:
            raise ModelError("model_adapter_unknown")
        characters: list[str] = json.loads(model.files["charset"])
        return cls(model.component, characters, OnnxModel(model, threads))

    @staticmethod
    def _prepare(image: Gray) -> tuple[FloatArray, int]:
        """The line at the model's height, scaled to -1..1, and its width without padding."""
        height, width = image.shape
        target = min(MAX_WIDTH, max(1, round(width * HEIGHT / height)))
        resized = Image.fromarray(image).resize((target, HEIGHT), Image.Resampling.BILINEAR)
        line = np.ones((HEIGHT, max(MIN_WIDTH, target)), dtype=np.float32)  # white
        line[:, :target] = np.asarray(resized, dtype=np.float32) / 127.5 - 1.0
        return np.broadcast_to(line, (1, 3, *line.shape)).copy(), target

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        kept = [c for c in dict.fromkeys(allowed) if c in self._index]
        batch, width = self._prepare(image)
        output = self._model.run(batch)[0]
        probabilities = output[:, [_BLANK, *(self._index[c] for c in kept)]]
        if uppercase:
            for column, c in enumerate(kept, start=1):
                small = self._index.get(c.lower())
                if small is not None and c.lower() != c:
                    probabilities[:, column] += output[:, small]
        probabilities /= np.maximum(probabilities.sum(axis=1, keepdims=True), 1e-9)
        rows = len(output)
        positions = (np.arange(rows, dtype=np.float32) + 0.5) * batch.shape[3] / rows / width
        return Reading(("", *kept), probabilities, positions)
