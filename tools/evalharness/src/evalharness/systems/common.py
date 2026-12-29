"""What every evaluated system shares: reading the dataset and writing its results."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from PIL import Image

from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.schemas.result import DocumentResult, FieldResult, StageRun, StateChange

type Predict = Callable[[str, Sequence[Image.Image], DocumentResult], DocumentResult]
"""(form key, page images, truth for its IDs only) to the system's result."""


def extracted_result(
    truth_like: DocumentResult,
    fields: tuple[FieldResult, ...],
    stages: tuple[StageRun, ...],
    at: datetime,
) -> DocumentResult:
    """A document in state ``extracted``. ``truth_like`` supplies only IDs."""
    chain = [
        None,
        DocumentState.RECEIVED,
        DocumentState.PREPROCESSED,
        DocumentState.CLASSIFIED,
        DocumentState.EXTRACTED,
    ]
    return DocumentResult(
        schema_version=truth_like.schema_version,
        document_id=truth_like.document_id,
        tenant_id=truth_like.tenant_id,
        state=DocumentState.EXTRACTED,
        history=tuple(
            StateChange(from_state=a, to_state=b, at=at)
            for a, b in pairwise(chain)
            if b is not None
        ),
        fields=fields,
        stages=stages,
    )


def write_all(manifest_path: Path, out: Path, predict: Predict, limit: int | None = None) -> int:
    manifest = DatasetManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in manifest.items[:limit]:
        truth = DocumentResult.model_validate_json(
            (manifest_path.parent / item.ground_truth.path).read_text(encoding="utf-8")
        )
        pages = [Image.open(manifest_path.parent / p.path) for p in item.pages]
        result = predict(f"{item.form_id}@{item.form_version}", pages, truth)
        (out / f"{item.item_id}.json").write_text(result.model_dump_json(indent=2), "utf-8")
        count += 1
    return count
