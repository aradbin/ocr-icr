"""Signed model packages built from throwaway keys."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ocricr.ml.api import key_id, signed_bytes

from .onnx_bytes import identity_model

type Package = Callable[..., Path]


@pytest.fixture
def signer() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


def sign(directory: Path, key: Ed25519PrivateKey, context: bool = True) -> None:
    manifest = (directory / "manifest.json").read_bytes()
    signature = key.sign(signed_bytes(manifest) if context else manifest)
    (directory / "manifest.sig").write_text(
        json.dumps(
            {
                "key_id": key_id(key.public_key()),
                "signature": base64.b64encode(signature).decode(),
            }
        )
    )


@pytest.fixture
def package(tmp_path: Path, signer: Ed25519PrivateKey) -> Package:
    """Writes a signed package below ``tmp_path/models``; keyword arguments override manifest
    entries."""

    def make(model: bytes | None = None, version: str = "1.0.0", **overrides: Any) -> Path:
        data = identity_model() if model is None else model
        charset = json.dumps(["", "a", " "]).encode()
        directory = tmp_path / "models" / "tiny" / version
        directory.mkdir(parents=True)
        (directory / "model.onnx").write_bytes(data)
        (directory / "charset.json").write_bytes(charset)
        manifest = {
            "model_id": "tiny",
            "version": version,
            "adapter": "ppocr_ctc",
            "files": [
                {
                    "role": role,
                    "name": name,
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "size": len(content),
                }
                for role, name, content in (
                    ("model", "model.onnx", data),
                    ("charset", "charset.json", charset),
                )
            ],
            "lineage": {
                "source": "tests",
                "revision": "1",
                "license": "Apache-2.0",
                "training_data": "none",
            },
            "created_at": "2026-12-29T00:00:00Z",
        } | overrides
        (directory / "manifest.json").write_text(json.dumps(manifest))
        sign(directory, signer)
        return directory

    return make
