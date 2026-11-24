"""JSON Schema export of the public schemas (checked into ``docs/schemas/``)."""

from __future__ import annotations

import json
from typing import Any, Final

from pydantic import BaseModel

from ocricr.core.schemas.common import SCHEMA_MAJOR_MINOR
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.result import DocumentResult

PUBLIC_SCHEMAS: Final[dict[str, type[BaseModel]]] = {
    "form-definition": FormDefinition,
    "document-result": DocumentResult,
    "dataset-manifest": DatasetManifest,
}


def json_schema(name: str) -> dict[str, Any]:
    schema = PUBLIC_SCHEMAS[name].model_json_schema(mode="validation")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:ocricr:schema:{name}:{SCHEMA_MAJOR_MINOR}",
        **schema,
    }


def schema_filename(name: str) -> str:
    return f"{name}.v{SCHEMA_MAJOR_MINOR}.json"


def render(name: str) -> str:
    return json.dumps(json_schema(name), indent=2, ensure_ascii=False, sort_keys=True) + "\n"
