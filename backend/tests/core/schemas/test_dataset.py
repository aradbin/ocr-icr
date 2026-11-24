import json
from typing import Any

import pytest
from pydantic import ValidationError

from ocricr.core.schemas.dataset import DatasetManifest, Split

from .conftest import FIXTURES


@pytest.fixture
def data() -> dict[str, Any]:
    loaded = json.loads((FIXTURES / "dataset-manifest.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_fixture_loads(data: dict[str, Any]) -> None:
    manifest = DatasetManifest.model_validate(data)
    assert manifest.split_counts() == {
        Split.TRAIN: 2,
        Split.DEV: 0,
        Split.CALIBRATION: 0,
        Split.TEST: 1,
    }


def test_group_may_not_span_splits(data: dict[str, Any]) -> None:
    data["items"][2]["group_key"] = "writer-a"
    with pytest.raises(ValidationError, match="never random"):
        DatasetManifest.model_validate(data)


def test_synthetic_needs_generator(data: dict[str, Any]) -> None:
    del data["generator"]
    with pytest.raises(ValidationError, match="generator"):
        DatasetManifest.model_validate(data)


def test_real_needs_labeling_guide(data: dict[str, Any]) -> None:
    data["provenance"] = "real-controlled"
    with pytest.raises(ValidationError, match="labeling guide"):
        DatasetManifest.model_validate(data)
    data["labeling_guide_version"] = "1.0.0"
    assert DatasetManifest.model_validate(data).labeling_guide_version == "1.0.0"


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("items", 1, "item_id"), "s000001"),
        (("items", 0, "item_id"), "Rahim Uddin"),
        (("items", 0, "pages", 0, "path"), "../../etc/passwd"),
        (("items", 0, "pages", 0, "path"), "/abs/page.png"),
        (("items", 0, "ground_truth", "sha256"), "abc"),
        (("items", 0, "split"), "validation"),
    ],
)
def test_invalid_manifests(data: dict[str, Any], path: tuple[Any, ...], value: str) -> None:
    target: Any = data
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        DatasetManifest.model_validate(data)
