"""ONNX Runtime: verified models run, and the installed library has no telemetry (ADR 0045)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import onnxruntime
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ocricr.ml.api import ModelError, OnnxModel, TrustedKeys, VerifiedModel, verify_directory

from .conftest import Package
from .onnx_bytes import identity_model

TELEMETRY_MARKS = (b"events.data.microsoft.com", b"ORT_DISABLE_TELEMETRY", b"OneCollector")


@pytest.fixture
def verified(package: Package, signer: Ed25519PrivateKey) -> VerifiedModel:
    return verify_directory(package(), TrustedKeys([signer.public_key()]))


def test_the_runtime_contains_no_telemetry_client() -> None:
    """Releases from 1.29 send usage events to Microsoft by default (BUILD_PLAN §1 rule 2)."""
    libraries = sorted((Path(onnxruntime.__file__).parent / "capi").glob("*.so*"))
    assert libraries
    for library in libraries:
        content = library.read_bytes()
        assert not [m for m in TELEMETRY_MARKS if m in content], library.name


def test_a_verified_model_runs_on_the_cpu(verified: VerifiedModel) -> None:
    model = OnnxModel(verified)
    batch = np.arange(8, dtype=np.float32).reshape(1, 2, 2, 2)
    assert np.array_equal(model.run(batch), batch)
    assert len(model.output_shape) == 4


@pytest.mark.parametrize("content", [b"not a model", identity_model(outputs=2)])
def test_an_unusable_model_is_refused(verified: VerifiedModel, content: bytes) -> None:
    broken = VerifiedModel(verified.manifest, {**verified.files, "model": content})
    with pytest.raises(ModelError, match="model_unusable"):
        OnnxModel(broken)
