from pathlib import Path
from typing import Any

import pytest
import yaml

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "schemas" / "v0.1"


@pytest.fixture
def formdef_data() -> dict[str, Any]:
    data = yaml.safe_load((FIXTURES / "form-definition.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data
