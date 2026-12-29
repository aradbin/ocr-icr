"""Packaging a downloaded model into the signed layout of ``ocricr.ml`` (ADR 0044)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)

from modelkit.sources import Source
from ocricr.ml.api import (
    MANIFEST_NAME,
    SIGNATURE_NAME,
    Lineage,
    ManifestSignature,
    ModelFile,
    ModelManifest,
    key_id,
    signed_bytes,
)


class PackageError(ValueError):
    pass


def check_sha256(data: bytes, expected: str, name: str) -> None:
    if hashlib.sha256(data).hexdigest() != expected:
        raise PackageError(f"{name}: SHA-256 differs from the pinned one")


def charset(config: bytes) -> bytes:
    """The characters of a PP-OCR recognizer, in output order, as JSON.

    Its outputs are: the CTC blank, the dictionary, then a space."""
    characters = yaml.safe_load(config)["PostProcess"]["character_dict"]
    if not isinstance(characters, list) or not all(isinstance(c, str) and c for c in characters):
        raise PackageError("character_dict is not a list of characters")
    return json.dumps(["", *characters, " "], ensure_ascii=False).encode()


def build(source: Source, model: bytes, config: bytes, out: Path, created_at: datetime) -> Path:
    """Write the unsigned package of ``source`` below ``out``; returns its directory."""
    check_sha256(model, source.model_sha256, "model")
    check_sha256(config, source.config_sha256, "configuration")
    directory = out / source.model_id / source.version
    directory.mkdir(parents=True, exist_ok=True)
    contents = {"model": ("model.onnx", model), "charset": ("charset.json", charset(config))}
    files = []
    for role, (name, data) in contents.items():
        (directory / name).write_bytes(data)
        files.append(
            {
                "role": role,
                "name": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
            }
        )
    manifest = ModelManifest(
        model_id=source.model_id,
        version=source.version,
        adapter="ppocr_ctc",
        files=tuple(ModelFile.model_validate(f) for f in files),
        lineage=Lineage(
            source=source.repository,
            revision=source.revision,
            license="Apache-2.0",
            training_data="Upstream training data (arXiv 2606.13108); none of ours",
        ),
        created_at=created_at,
    )
    (directory / MANIFEST_NAME).write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    (directory / SIGNATURE_NAME).unlink(missing_ok=True)
    return directory


def new_key(private: Path, public: Path) -> str:
    """A new signing key pair; the private file is readable by its owner only. Returns the key ID.

    For development and demos. Release keys follow ADR 0010 (HSM or KMS, two people)."""
    key = Ed25519PrivateKey.generate()
    fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    public.write_bytes(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    )
    return key_id(key.public_key())


def sign(directory: Path, private: Path) -> str:
    """Sign a package's manifest; returns the key ID."""
    key = load_pem_private_key(private.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise PackageError("the signing key is not Ed25519")
    manifest = (directory / MANIFEST_NAME).read_bytes()
    ModelManifest.model_validate_json(manifest)
    signature = ManifestSignature(
        key_id=key_id(key.public_key()),
        signature=base64.b64encode(key.sign(signed_bytes(manifest))).decode(),
    )
    (directory / SIGNATURE_NAME).write_text(signature.model_dump_json(), encoding="utf-8")
    return signature.key_id
