"""The upstream models we package, each pinned to a revision and the SHA-256 of its files."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

_HUB: Final = "https://huggingface.co"


@dataclass(frozen=True, slots=True)
class Source:
    model_id: str
    version: str
    """Our version of the package: the upstream generation, then our repackaging."""
    repository: str
    revision: str
    model_sha256: str
    config_sha256: str

    def url(self, name: str) -> str:
        return f"{_HUB}/{self.repository}/resolve/{self.revision}/{name}"


SOURCES: Final = {
    s.model_id: s
    for s in (
        Source(
            "ppocr_v6_small_rec",
            "6.0.0",
            "PaddlePaddle/PP-OCRv6_small_rec_onnx",
            "b8f84f0b80c529de40b4fbb3544b84fa7233a513",
            "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634",
            "ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1",
        ),
        Source(
            "ppocr_v6_medium_rec",
            "6.0.0",
            "PaddlePaddle/PP-OCRv6_medium_rec_onnx",
            "50c7eacafc52fa7bcf4194e8cd08e46f8558504b",
            "9c09abf0957f7968c7586464b7397b84ad2387a0497a351af40e9acc71b673ba",
            "991b700facf5b50a7de193468207d5f4255b538dde0d312ae3b7c7a9b6873129",
        ),
    )
}
