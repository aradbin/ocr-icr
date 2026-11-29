import json
from pathlib import Path

import pytest

from export_schemas import main
from ocricr.core.schemas.export import PUBLIC_SCHEMAS, json_schema, render, schema_filename

DOCS = Path(__file__).resolve().parents[4] / "docs" / "schemas"


@pytest.mark.parametrize("name", sorted(PUBLIC_SCHEMAS))
def test_checked_in_schemas_are_current(name: str) -> None:
    path = DOCS / schema_filename(name)
    assert path.read_text(encoding="utf-8") == render(name), (
        "Run: uv run python tools/ci/export_schemas.py"
    )


@pytest.mark.parametrize("name", sorted(PUBLIC_SCHEMAS))
def test_schemas_are_closed_and_identified(name: str) -> None:
    schema = json_schema(name)
    assert schema["$id"] == f"urn:ocricr:schema:{name}:1.0"
    assert schema["additionalProperties"] is False
    json.dumps(schema)


def test_export_cli_writes_and_checks(tmp_path: Path) -> None:
    assert main(["--out", str(tmp_path), "--check"]) == 1
    assert main(["--out", str(tmp_path)]) == 0
    assert main(["--out", str(tmp_path), "--check"]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        schema_filename(n) for n in PUBLIC_SCHEMAS
    )
