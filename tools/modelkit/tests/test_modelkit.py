"""Packaging, signing and verifying a model from the command line, without the network."""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from modelkit import cli
from modelkit.package import PackageError, charset
from modelkit.sources import SOURCES

MODEL = b"stand-in for an ONNX file"
CONFIG = b"PostProcess:\n  character_dict: ['!', a, \"\xe0\xa6\x95\"]\n"
MODEL_ID = "ppocr_v6_small_rec"


@pytest.fixture
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    source = replace(
        SOURCES[MODEL_ID],
        model_sha256=hashlib.sha256(MODEL).hexdigest(),
        config_sha256=hashlib.sha256(CONFIG).hexdigest(),
    )
    monkeypatch.setitem(SOURCES, MODEL_ID, source)
    monkeypatch.setattr(cli, "_download", lambda u: MODEL if u.endswith(".onnx") else CONFIG)


@pytest.mark.usefixtures("_offline")
def test_fetch_sign_and_verify(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    private, public = tmp_path / "k.key", tmp_path / "k.pub"
    package = tmp_path / "models" / MODEL_ID / SOURCES[MODEL_ID].version
    assert cli.main(["fetch", "--model", MODEL_ID, "--out", str(tmp_path / "models")]) == 0
    assert json.loads((package / "charset.json").read_text()) == ["", "!", "a", "ক", " "]
    keygen = ["keygen", "--private", str(private), "--public", str(public)]
    assert cli.main(keygen) == 0
    assert stat.S_IMODE(private.stat().st_mode) == 0o600
    assert cli.main(keygen) == 1  # never overwrites a key
    verify = ["verify", "--package", str(package), "--trusted", str(public)]
    assert cli.main(verify) == 1  # not signed yet
    assert cli.main(["sign", "--package", str(package), "--key", str(private)]) == 0
    assert cli.main(verify) == 0
    (package / "model.onnx").write_bytes(MODEL[::-1])
    assert cli.main(verify) == 1
    assert "model_hash_mismatch" in capsys.readouterr().err


def test_a_download_that_differs_from_the_pin_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_download", lambda _url: b"We had to rate limit your IP")
    assert cli.main(["fetch", "--model", MODEL_ID, "--out", str(tmp_path)]) == 1
    assert "SHA-256" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_sources_are_pinned() -> None:
    for source in SOURCES.values():
        assert len(source.revision) == 40
        assert source.url("x").startswith("https://huggingface.co/")


def test_a_configuration_without_characters_is_refused() -> None:
    with pytest.raises(PackageError):
        charset(b"PostProcess: {character_dict: [1, 2]}")
