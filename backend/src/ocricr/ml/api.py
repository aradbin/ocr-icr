"""Public interface of ocricr.ml (ADR 0044).

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.ml.inference import FloatArray, OnnxModel
from ocricr.ml.loader import (
    ModelError,
    TrustedKeys,
    VerifiedModel,
    load_model,
    verify_directory,
)
from ocricr.ml.manifest import (
    MANIFEST_NAME,
    SIGNATURE_NAME,
    Lineage,
    ManifestSignature,
    ModelFile,
    ModelManifest,
    key_id,
    signed_bytes,
)

__all__ = [
    "MANIFEST_NAME",
    "SIGNATURE_NAME",
    "FloatArray",
    "Lineage",
    "ManifestSignature",
    "ModelError",
    "ModelFile",
    "ModelManifest",
    "OnnxModel",
    "TrustedKeys",
    "VerifiedModel",
    "key_id",
    "load_model",
    "signed_bytes",
    "verify_directory",
]
