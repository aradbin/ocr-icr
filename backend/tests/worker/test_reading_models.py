"""The worker starts with a verified text model, without one, or not at all (ADR 0044)."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ocricr.core.config import MlSettings, Settings
from ocricr.ml.api import ModelError
from ocricr.worker.wiring import build_recognizers

from ..ml.conftest import Package, package, signer

__all__ = ["package", "signer"]  # fixtures


@pytest.fixture
def settings(tmp_path: Path, signer: Ed25519PrivateKey) -> Settings:
    public = tmp_path / "keys" / "model.pub"
    public.parent.mkdir()
    public.write_bytes(
        signer.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    return Settings(
        ml=MlSettings(
            models_dir=tmp_path / "models", trusted_key_files=(public,), text_model="tiny@1.0.0"
        )
    )


def test_without_a_model_text_is_left_to_people() -> None:
    assert [r.component.name for r in build_recognizers(Settings())] == [
        "presence.ink_ratio",
        "marks.ink_ratio",
    ]


def test_a_tampered_model_stops_the_worker(package: Package, settings: Settings) -> None:
    directory = package()
    (directory / "model.onnx").write_bytes(b"x" * (directory / "model.onnx").stat().st_size)
    with pytest.raises(ModelError, match="model_hash_mismatch"):
        build_recognizers(settings)


def test_a_verified_model_that_does_not_fit_its_reader_stops_the_worker(
    package: Package, settings: Settings
) -> None:
    package()  # an identity model: no character outputs
    with pytest.raises(ModelError, match="model_charset_mismatch"):
        build_recognizers(settings)


def test_an_unknown_adapter_stops_the_worker(package: Package, settings: Settings) -> None:
    package(adapter="something_else")
    with pytest.raises(ModelError, match="model_adapter_unknown"):
        build_recognizers(settings)
