"""The 1.0.0 freeze (ADR 0006 addendum): fixtures of every frozen line keep parsing, and only
readable versions are accepted."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from ocricr.core.schemas.common import SCHEMA_VERSION, SchemaVersion
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import load_form_definition
from ocricr.core.schemas.result import DocumentResult

ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "schemas"
LINES = ("v0.1", "v1.0")


@pytest.mark.parametrize("line", LINES)
def test_every_frozen_line_keeps_parsing(line: str) -> None:
    folder = ROOT / line
    result = DocumentResult.model_validate(
        json.loads((folder / "document-result.json").read_text(encoding="utf-8"))
    )
    assert DocumentResult.model_validate_json(result.model_dump_json()) == result
    load_form_definition(folder / "form-definition.yaml")
    DatasetManifest.model_validate(
        json.loads((folder / "dataset-manifest.json").read_text(encoding="utf-8"))
    )


def test_the_1_0_fixture_uses_what_1_0_added() -> None:
    data = json.loads((ROOT / "v1.0" / "document-result.json").read_text(encoding="utf-8"))
    result = DocumentResult.model_validate(data)
    assert result.schema_version == SCHEMA_VERSION == "1.0.0"
    assert result.provenance is not None
    assert result.provenance.channel == "watched_folder"
    assert result.pages[0].alignment is not None
    assert result.pages[0].alignment.method == "corner_marks"
    assert all(p.upload_id is not None for p in result.pages)
    assert result.exports
    assert result.warnings
    email = next(f for f in result.fields if f.name == "email")
    assert email.final is not None
    assert email.final.mark == "empty"


@pytest.mark.parametrize("version", ["0.1.0", "0.1.7", "1.0.0", "1.0.3"])
def test_readable_versions(version: str) -> None:
    assert TypeAdapter(SchemaVersion).validate_python(version) == version


@pytest.mark.parametrize("version", ["0.2.0", "1.1.0", "2.0.0", "1.0", "01.0.0", "1.0.0-rc1"])
def test_other_versions_are_refused(version: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(SchemaVersion).validate_python(version)
