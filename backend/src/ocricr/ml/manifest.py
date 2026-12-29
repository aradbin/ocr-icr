"""The signed model manifest (ADR 0010, ADR 0044).

A model is a directory::

    <model id>/<version>/
      manifest.json   what the model is, where it came from, and the SHA-256 of every file
      manifest.sig    Ed25519 signature over the exact bytes of manifest.json, and the key's ID
      model.onnx ...  the files the manifest lists

``signed_bytes`` prefixes the manifest, so a signature made for anything else with the same key
can never be passed off as a model signature.
"""

from __future__ import annotations

import base64
import hashlib
from typing import Annotated, Final, Literal, Self

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import AwareDatetime, Field, field_validator, model_validator

from ocricr.core.schemas.common import SemVer, Sha256Hex, Slug, StrictModel

MANIFEST_NAME: Final = "manifest.json"
SIGNATURE_NAME: Final = "manifest.sig"
SIGNING_CONTEXT: Final = b"ocricr model manifest v1\n"
MAX_MODEL_BYTES: Final = 1 << 30


def signed_bytes(manifest: bytes) -> bytes:
    """What is signed: a fixed context, then the manifest exactly as stored."""
    return SIGNING_CONTEXT + manifest


def key_id(key: Ed25519PublicKey) -> str:
    """Short, stable name of a public key: the start of its SHA-256."""
    return hashlib.sha256(key.public_bytes(Encoding.Raw, PublicFormat.Raw)).hexdigest()[:16]


class ModelFile(StrictModel):
    role: Literal["model", "charset"]
    """``model``: the ONNX network. ``charset``: the characters its outputs stand for (JSON)."""
    name: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.\-]{0,63}$")]
    """A plain file name next to the manifest, never a path."""
    sha256: Sha256Hex
    size: Annotated[int, Field(ge=1, le=MAX_MODEL_BYTES)]

    @model_validator(mode="after")
    def _known_format(self) -> Self:
        expected = {"model": ".onnx", "charset": ".json"}[self.role]
        if not self.name.endswith(expected):
            raise ValueError(f"a {self.role} file must be {expected}")  # never pickle
        return self


class Lineage(StrictModel):
    """Where the model came from (BUILD_PLAN §5.2)."""

    source: Annotated[str, Field(min_length=1, max_length=300)]
    revision: Annotated[str, Field(min_length=1, max_length=100)]
    license: Annotated[str, Field(min_length=1, max_length=100)]
    training_data: Annotated[str, Field(min_length=1, max_length=300)]


class ModelManifest(StrictModel):
    schema_version: Literal["1"] = "1"
    model_id: Slug
    version: SemVer
    format: Literal["onnx"] = "onnx"
    adapter: Slug
    """How to feed the model and read its outputs, e.g. ``ppocr_ctc``."""
    files: Annotated[tuple[ModelFile, ...], Field(min_length=1, max_length=8)]
    lineage: Lineage
    metrics: dict[Slug, float] = Field(default_factory=dict)
    """A summary of the benchmark that led to its release; the report has the details."""
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _one_file_per_role(self) -> Self:
        roles = [f.role for f in self.files]
        if len(set(roles)) != len(roles) or "model" not in roles:
            raise ValueError("a manifest lists one model file and at most one file per other role")
        if len({f.name for f in self.files}) != len(self.files):
            raise ValueError("file names must be unique")
        return self

    def file(self, role: str) -> ModelFile | None:
        return next((f for f in self.files if f.role == role), None)


class ManifestSignature(StrictModel):
    key_id: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    signature: str

    @field_validator("signature")
    @classmethod
    def _ed25519(cls, value: str) -> str:
        if len(base64.b64decode(value, validate=True)) != 64:
            raise ValueError("an Ed25519 signature has 64 bytes")
        return value

    @property
    def raw(self) -> bytes:
        return base64.b64decode(self.signature, validate=True)
