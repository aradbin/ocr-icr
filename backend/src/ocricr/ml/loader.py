"""Loading models: only signed, hash-verified files, never pickle (BUILD_PLAN §1 rule 4; ADR 0045).

The order matters. The signature is checked over the raw manifest bytes before the manifest is
parsed; each file is read once, hashed, and used from memory, so what was verified is what runs.
Anything unexpected raises ``ModelError`` with a constant code, and the worker refuses to start.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from pydantic import ValidationError

from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.result import ComponentRef
from ocricr.ml.manifest import (
    MANIFEST_NAME,
    SIGNATURE_NAME,
    ManifestSignature,
    ModelManifest,
    key_id,
    signed_bytes,
)

log = get_logger(__name__)

MAX_MANIFEST_BYTES: Final = 64 * 1024
MAX_SIGNATURE_BYTES: Final = 4 * 1024
MAX_KEY_BYTES: Final = 4 * 1024
_EXTERNAL_DATA: Final = b"\x0a\x08location"
"""An ONNX tensor stored in another file has an ``external_data`` entry with key ``location``
(protobuf field 1, 8 bytes). Such a file would be opened without any check, so it is refused."""


class ModelError(Exception):
    """A model was refused; ``code`` is constant and safe to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = SafeStr(code)


@dataclass(frozen=True, slots=True)
class VerifiedModel:
    """A model whose signature and hashes were checked. ``files`` holds the verified bytes."""

    manifest: ModelManifest
    files: Mapping[str, bytes]

    @property
    def component(self) -> ComponentRef:
        model = self.manifest.file("model")
        assert model is not None  # noqa: S101 - the manifest requires it
        return ComponentRef(
            name=self.manifest.model_id,
            version=self.manifest.version,
            artifact_sha256=model.sha256,
        )


def _read(path: Path, limit: int, code: str) -> bytes:
    """The whole regular file, at most ``limit`` bytes; symbolic links are not followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        raise ModelError(code) from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ModelError(code)
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ModelError(code)
    return data


class TrustedKeys:
    """The public keys model signatures are checked against, by key ID."""

    def __init__(self, keys: Sequence[Ed25519PublicKey]) -> None:
        self._keys = {key_id(k): k for k in keys}

    @classmethod
    def from_files(cls, paths: Sequence[Path]) -> TrustedKeys:
        keys = []
        for path in paths:
            data = _read(path, MAX_KEY_BYTES, "model_key_unreadable")
            try:
                key = load_pem_public_key(data)
            except (ValueError, UnsupportedAlgorithm):
                raise ModelError("model_key_invalid") from None
            if not isinstance(key, Ed25519PublicKey):
                raise ModelError("model_key_invalid")
            keys.append(key)
        return cls(keys)

    def verify(self, signature: ManifestSignature, manifest: bytes) -> None:
        key = self._keys.get(signature.key_id)
        if key is None:
            raise ModelError("model_key_untrusted")
        try:
            key.verify(signature.raw, signed_bytes(manifest))
        except InvalidSignature:
            raise ModelError("model_signature_invalid") from None


def verify_directory(directory: Path, keys: TrustedKeys) -> VerifiedModel:
    """Check one model directory and return its content."""
    manifest_bytes = _read(
        directory / MANIFEST_NAME, MAX_MANIFEST_BYTES, "model_manifest_unreadable"
    )
    signature_bytes = _read(
        directory / SIGNATURE_NAME, MAX_SIGNATURE_BYTES, "model_signature_unreadable"
    )
    try:
        signature = ManifestSignature.model_validate_json(signature_bytes)
    except ValidationError:
        raise ModelError("model_signature_invalid") from None
    keys.verify(signature, manifest_bytes)
    try:
        manifest = ModelManifest.model_validate_json(manifest_bytes)
    except ValidationError:
        raise ModelError("model_manifest_invalid") from None
    files: dict[str, bytes] = {}
    for entry in manifest.files:
        data = _read(directory / entry.name, entry.size, "model_file_unreadable")
        if hashlib.sha256(data).hexdigest() != entry.sha256:
            raise ModelError("model_hash_mismatch")
        if entry.role == "model" and _EXTERNAL_DATA in data:
            raise ModelError("model_external_data")
        files[entry.role] = data
    return VerifiedModel(manifest, files)


def load_model(root: Path, reference: str, keys: TrustedKeys) -> VerifiedModel:
    """The model ``reference`` (``<model id>@<version>``) below ``root``.

    The verified manifest must name the same model and version: a correctly signed but different
    (say, older) model put in its place is refused.
    """
    model_id, _, version = reference.partition("@")
    model = verify_directory(root / model_id / version, keys)
    if (model.manifest.model_id, model.manifest.version) != (model_id, version):
        raise ModelError("model_not_the_configured_one")
    log.info(
        "model.verified",
        model=SafeStr(model.manifest.model_id),
        version=SafeStr(model.manifest.version),
    )
    return model
