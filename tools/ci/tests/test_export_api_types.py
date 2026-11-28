"""The in-house OpenAPI to TypeScript generator (ADR 0031)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import export_api_types
from export_api_types import Emitter, UnsupportedSchemaError, render

SCHEMAS: dict[str, Any] = {
    "Item": {
        "type": "object",
        "description": "An item. */ closes no comment",
        "properties": {
            "id": {"type": "string", "title": "Id", "maxLength": 10},
            "count": {"type": "integer", "minimum": 0},
            "ratio": {"type": "number"},
            "ok": {"type": "boolean"},
            "when": {"type": "string", "format": "date-time"},
            "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "Free text"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "status": {"$ref": "#/components/schemas/Status"},
            "kind": {"const": "item"},
            "either": {"type": ["string", "integer"]},
            "nested": {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "free": {"type": "object", "additionalProperties": True},
            "map": {"type": "object", "additionalProperties": {"type": "integer"}},
            "data-key": {"type": "string"},
        },
        "required": ["id", "count", "status"],
    },
    "Status": {"type": "string", "enum": ["open", "submitted"]},
}


def emit(schema: Any) -> str:
    return Emitter({"components": {"schemas": SCHEMAS}}).schema(schema, "test")


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "string"}, "string"),
        ({"type": "string", "format": "binary"}, "Blob"),
        ({"type": "integer"}, "number"),
        ({"type": "null"}, "null"),
        ({"type": "array", "items": {"type": "integer"}}, "number[]"),
        (
            {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "(string | null)[]",
        ),
        ({"enum": ["a", "b", 1, None]}, '"a" | "b" | 1 | null'),
        ({"const": "x"}, '"x"'),
        ({"$ref": "#/components/schemas/Status"}, 'components["schemas"]["Status"]'),
        ({"anyOf": [{"type": "string"}, {"type": "string"}]}, "string"),
        ({"type": ["string", "null"]}, "string | null"),
        ({}, "unknown"),
        (True, "unknown"),
        ({"type": "object"}, "{ [key: string]: unknown }"),
        ({"type": "object", "additionalProperties": False}, "Record<string, never>"),
        (
            {"type": "object", "additionalProperties": {"type": "string"}},
            "{ [key: string]: string }",
        ),
    ],
)
def test_schemas(schema: Any, expected: str) -> None:
    assert emit(schema) == expected


def test_objects_keep_required_and_quote_odd_keys() -> None:
    text = emit(SCHEMAS["Item"])
    assert "  id: string;" in text
    assert "  count: number;" in text
    assert "  ratio?: number;" in text
    assert "  note?: string | null;" in text
    assert '  "data-key"?: string;' in text
    assert "  /** Free text */" in text
    assert "  either?: string | number;" in text
    assert "  map?: { [key: string]: number };" in text


@pytest.mark.parametrize(
    "schema",
    [
        {"oneOf": [{"type": "string"}]},
        {"allOf": [{"type": "string"}]},
        {"not": {"type": "string"}},
        {"type": "object", "discriminator": {"propertyName": "kind"}},
        {"type": "array", "prefixItems": [{"type": "string"}]},
        {"$ref": "#/components/schemas/Missing"},
        {"$ref": "other.json#/X"},
        {"$ref": "#/components/schemas/Status", "type": "string"},
        {"anyOf": [{"type": "string"}], "type": "string"},
        {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["b"]},
        {"type": "object", "properties": {"a": {}}, "additionalProperties": {"type": "string"}},
        {"type": "tuple"},
        {"enum": [{"a": 1}]},
        "string",
    ],
)
def test_unsupported_constructs_are_refused(schema: Any) -> None:
    with pytest.raises(UnsupportedSchemaError, match="test"):
        emit(schema)


def _document(**operation: Any) -> dict[str, Any]:
    op = {"operationId": "op", "responses": {"200": {"description": "ok"}}, **operation}
    return {
        "openapi": "3.1.0",
        "paths": {"/x/{id}": {"post": op}},
        "components": {"schemas": SCHEMAS},
    }


def test_operations_have_the_openapi_fetch_shape() -> None:
    text = render(
        _document(
            parameters=[
                {"in": "path", "name": "id", "required": True, "schema": {"type": "string"}},
                {"in": "query", "name": "limit", "schema": {"type": "integer"}},
                {
                    "in": "header",
                    "name": "X-File-Name",
                    "description": "Name",
                    "schema": {"type": "string"},
                },
            ],
            requestBody={
                "required": True,
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Item"}}},
            },
            responses={
                "201": {"content": {"application/json": {"schema": {"type": "string"}}}},
                "204": {"description": "none"},
            },
        )
    )
    assert '  "/x/{id}": {\n' in text
    assert '    post: operations["op"];\n' in text
    assert "    get?: never;\n" in text
    assert "      query?: {\n        limit?: number;\n      };\n" in text
    assert "      path: {\n        id: string;\n      };\n" in text
    assert '        "X-File-Name"?: string;\n' in text
    assert "    requestBody: {\n" in text
    assert '"application/json": components["schemas"]["Item"];' in text
    assert "      201: {\n        headers: { [name: string]: unknown };\n" in text
    assert (
        "      204: {\n        headers: { [name: string]: unknown };\n        content?: never;\n"
        in text
    )


def test_document_level_refusals() -> None:
    with pytest.raises(UnsupportedSchemaError, match=r"3\.1"):
        render({"openapi": "3.0.3", "paths": {}})
    with pytest.raises(UnsupportedSchemaError, match="operationId"):
        render(_document(operationId=None))
    with pytest.raises(UnsupportedSchemaError, match="path item"):
        render({"openapi": "3.1.0", "paths": {"/x": {"parameters": []}}})
    with pytest.raises(UnsupportedSchemaError, match="parameter"):
        render(_document(parameters=[{"in": "body", "name": "x"}]))
    with pytest.raises(UnsupportedSchemaError, match=r"components\.responses"):
        render({"openapi": "3.1.0", "paths": {}, "components": {"responses": {"X": {}}}})


def test_committed_types_match_the_openapi_document() -> None:
    assert export_api_types.main(["--check"]) == 0


def test_write_and_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "openapi.json"
    source.write_text(json.dumps(_document()), encoding="utf-8")
    out = tmp_path / "schema.ts"
    assert export_api_types.main(["--source", str(source), "--out", str(out), "--check"]) == 1
    assert "out of date" in capsys.readouterr().out
    assert export_api_types.main(["--source", str(source), "--out", str(out)]) == 0
    assert export_api_types.main(["--source", str(source), "--out", str(out), "--check"]) == 0
