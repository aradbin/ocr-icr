"""Phase 2 security gate: a tampered model, manifest or signature is refused (ADR 0010, 0044)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ocricr.ml.api import ModelError, TrustedKeys, load_model, verify_directory

from .conftest import Package, sign
from .onnx_bytes import identity_model


@pytest.fixture
def keys(signer: Ed25519PrivateKey) -> TrustedKeys:
    return TrustedKeys([signer.public_key()])


def refused(directory: Path, keys: TrustedKeys) -> str:
    with pytest.raises(ModelError) as caught:
        verify_directory(directory, keys)
    return caught.value.code


def test_a_signed_model_loads_with_its_hash(package: Package, keys: TrustedKeys) -> None:
    directory = package()
    model = load_model(directory.parents[1], "tiny@1.0.0", keys)
    assert model.files["model"] == (directory / "model.onnx").read_bytes()
    assert model.component.name == "tiny"
    assert model.component.artifact_sha256 == model.manifest.files[0].sha256


@pytest.mark.parametrize("name", ["model.onnx", "charset.json"])
def test_a_tampered_file_is_refused(package: Package, keys: TrustedKeys, name: str) -> None:
    directory = package()
    data = bytearray((directory / name).read_bytes())
    data[len(data) // 2] ^= 1
    (directory / name).write_bytes(data)
    assert refused(directory, keys) == "model_hash_mismatch"


def test_a_longer_file_is_refused_without_reading_it(package: Package, keys: TrustedKeys) -> None:
    directory = package()
    with (directory / "model.onnx").open("ab") as handle:
        handle.write(b"\0")
    assert refused(directory, keys) == "model_file_unreadable"


def test_a_tampered_manifest_is_refused(package: Package, keys: TrustedKeys) -> None:
    directory = package()
    manifest = json.loads((directory / "manifest.json").read_text())
    manifest["version"] = "1.0.1"
    (directory / "manifest.json").write_text(json.dumps(manifest))
    assert refused(directory, keys) == "model_signature_invalid"


def test_another_key_is_refused_even_under_a_trusted_name(
    package: Package, keys: TrustedKeys
) -> None:
    directory = package()
    trusted_id = json.loads((directory / "manifest.sig").read_text())["key_id"]
    sign(directory, Ed25519PrivateKey.generate())
    assert refused(directory, keys) == "model_key_untrusted"
    signature = json.loads((directory / "manifest.sig").read_text())
    (directory / "manifest.sig").write_text(json.dumps(signature | {"key_id": trusted_id}))
    assert refused(directory, keys) == "model_signature_invalid"


def test_a_signature_made_for_something_else_is_refused(
    package: Package, keys: TrustedKeys, signer: Ed25519PrivateKey
) -> None:
    directory = package()
    sign(directory, signer, context=False)
    assert refused(directory, keys) == "model_signature_invalid"


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("manifest.json", "model_manifest_unreadable"),
        ("manifest.sig", "model_signature_unreadable"),
        ("model.onnx", "model_file_unreadable"),
    ],
)
def test_missing_and_linked_files_are_refused(
    package: Package, keys: TrustedKeys, name: str, code: str
) -> None:
    directory = package()
    (directory / name).rename(directory / "elsewhere")
    assert refused(directory, keys) == code
    (directory / name).symlink_to(directory / "elsewhere")
    assert refused(directory, keys) == code
    (directory / name).unlink()
    os.mkfifo(directory / name)
    assert refused(directory, keys) == code


@pytest.mark.parametrize("content", ["", "{}", "not json", '{"key_id": "0", "signature": "!"}'])
def test_a_malformed_signature_is_refused(
    package: Package, keys: TrustedKeys, content: str
) -> None:
    directory = package()
    (directory / "manifest.sig").write_text(content)
    assert refused(directory, keys) == "model_signature_invalid"


@pytest.mark.parametrize(
    "override",
    [
        {"format": "pickle"},
        {"files": []},
        {"files": [{"role": "model", "name": "model.pkl", "sha256": "0" * 64, "size": 1}]},
        {"files": [{"role": "model", "name": "../model.onnx", "sha256": "0" * 64, "size": 1}]},
        {"files": [{"role": "charset", "name": "c.json", "sha256": "0" * 64, "size": 1}]},
        {
            "files": [
                {"role": role, "name": "same.json", "sha256": "0" * 64, "size": 1}
                for role in ("charset", "charset")
            ]
        },
        {"surprise": 1},
    ],
)
def test_even_a_signed_manifest_must_be_valid(
    package: Package, keys: TrustedKeys, override: dict[str, Any]
) -> None:
    assert refused(package(**override), keys) == "model_manifest_invalid"


def test_weights_in_another_file_are_refused(package: Package, keys: TrustedKeys) -> None:
    assert refused(package(identity_model(external=True)), keys) == "model_external_data"


def test_a_signed_older_model_cannot_stand_in(package: Package, keys: TrustedKeys) -> None:
    old = package(version="1.0.0")
    shutil.copytree(old, old.parent / "2.0.0")
    with pytest.raises(ModelError, match="model_not_the_configured_one"):
        load_model(old.parents[1], "tiny@2.0.0", keys)


def test_trusted_keys_are_ed25519_public_keys(
    tmp_path: Path, signer: Ed25519PrivateKey, package: Package
) -> None:
    good, other, junk = tmp_path / "good.pub", tmp_path / "ec.pub", tmp_path / "junk.pub"
    pem = Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    good.write_bytes(signer.public_key().public_bytes(*pem))
    other.write_bytes(generate_private_key(SECP256R1()).public_key().public_bytes(*pem))
    junk.write_text("junk")
    assert verify_directory(package(), TrustedKeys.from_files([good])).manifest.model_id == "tiny"
    for path, code in ((other, "invalid"), (junk, "invalid"), (tmp_path / "no", "unreadable")):
        with pytest.raises(ModelError, match=f"model_key_{code}"):
            TrustedKeys.from_files([path])
