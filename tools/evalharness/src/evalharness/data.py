"""Load a dataset, its ground truth, a system's predictions and the Form Definitions, and turn
them into one record per (document, field)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from evalharness.operations import Operations, Pair
from ocricr.core.schemas.dataset import DatasetItem, DatasetManifest, Split
from ocricr.core.schemas.formdef import FieldDef, FormDefinition, load_form_definition
from ocricr.core.schemas.result import DocumentResult, FieldResult, FieldValue


class EvaluationInputError(ValueError):
    pass


EXCLUDED_TAGS = frozenset({"illegible", "bad_crop", "masked"})
"""Fields whose truth is unknown (labeling guide §4): left out of scoring, but counted."""


@dataclass(frozen=True, slots=True)
class FieldRecord:
    item_id: str
    split: Split
    field: FieldDef
    form: FormDefinition
    truth_value: FieldValue
    truth_normalized: FieldValue
    predicted: bool
    """The system returned this field at all."""
    pred_value: FieldValue
    pred_normalized: FieldValue
    confidence: float | None
    auto_accepted: bool
    tags: tuple[str, ...] = ()

    @property
    def correct(self) -> bool:
        """Exact match of normalized values (BUILD_PLAN §8 field accuracy)."""
        return self.predicted and self.pred_normalized == self.truth_normalized


@dataclass(slots=True)
class Evaluation:
    manifest: DatasetManifest
    records: list[FieldRecord]
    documents: dict[str, list[FieldRecord]] = field(default_factory=dict)
    document_tags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    missing_predictions: list[str] = field(default_factory=list)
    excluded_fields: int = 0
    """Fields left out of scoring because their truth is unknown (EXCLUDED_TAGS)."""
    stage_seconds: dict[str, list[float]] = field(default_factory=dict)
    """Per pipeline stage: duration of each run, from the predictions' provenance."""
    document_seconds: list[float] = field(default_factory=list)
    """Per document with stage records: first stage start to last stage end."""
    pages: int = 0
    operations: Operations = field(default_factory=Operations)
    """Page outcomes and review durations, for the alignment and handling-time reports."""


def load_forms(forms_dir: Path) -> dict[str, FormDefinition]:
    return {key: form for key, (form, _) in load_form_dirs(forms_dir).items()}


def load_form_dirs(forms_dir: Path) -> dict[str, tuple[FormDefinition, Path]]:
    """Form Definitions by key, with the directory holding each (for template images)."""
    forms = {}
    for path in sorted(forms_dir.rglob("form.yaml")):
        form = load_form_definition(path)
        forms[form.key] = (form, path.parent)
    return forms


def _machine_value(result: FieldResult) -> tuple[FieldValue, FieldValue, float | None]:
    """The system's own answer: its final value if it has one, else its top candidate."""
    confidence = result.confidence
    if result.final is not None:
        return result.final.value, result.final.normalized, confidence
    if result.candidates:
        top = result.candidates[0]
        normalized = top.normalized if top.normalized is not None else top.value
        return top.value, normalized, confidence if confidence is not None else top.confidence
    return None, None, confidence


def _tags(
    dataset_dir: Path, item: DatasetItem
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Edge-case tags (per field, per document) from a synthetic item's meta.json, if present."""
    meta_path = dataset_dir / Path(item.ground_truth.path).parent / "meta.json"
    if not meta_path.is_file():
        return {}, ()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    fields = {name: tuple(t) for name, t in meta.get("field_edge_cases", {}).items()}
    return fields, tuple(meta.get("document_edge_cases", []))


def load_evaluation(
    manifest_path: Path,
    predictions_dir: Path,
    forms: dict[str, FormDefinition],
    splits: set[Split] | None = None,
) -> Evaluation:
    dataset_dir = manifest_path.parent
    manifest = DatasetManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    evaluation = Evaluation(manifest, [])
    for item in manifest.items:
        if splits and item.split not in splits:
            continue
        form = forms.get(f"{item.form_id}@{item.form_version}")
        if form is None:
            raise EvaluationInputError(
                f"no Form Definition for {item.form_id}@{item.form_version} in the forms directory"
            )
        truth_path = dataset_dir / item.ground_truth.path
        truth = DocumentResult.model_validate_json(truth_path.read_text(encoding="utf-8"))
        prediction_path = predictions_dir / f"{item.item_id}.json"
        prediction = None
        if prediction_path.is_file():
            prediction = DocumentResult.model_validate_json(
                prediction_path.read_text(encoding="utf-8")
            )
        else:
            evaluation.missing_predictions.append(item.item_id)
        evaluation.operations.add(Pair(item.item_id, truth, prediction, form))
        predicted = {f.name: f for f in prediction.fields} if prediction else {}
        if prediction and prediction.stages:
            for run in prediction.stages:
                seconds = (run.finished_at - run.started_at).total_seconds()
                evaluation.stage_seconds.setdefault(run.stage, []).append(seconds)
            start = min(r.started_at for r in prediction.stages)
            end = max(r.finished_at for r in prediction.stages)
            evaluation.document_seconds.append((end - start).total_seconds())
            evaluation.pages += len(truth.pages)
        tags, document_tags = _tags(dataset_dir, item)
        evaluation.document_tags[item.item_id] = document_tags
        doc_records = []
        for truth_field in truth.fields:
            if EXCLUDED_TAGS & set(tags.get(truth_field.name, ())):
                evaluation.excluded_fields += 1
                continue
            if truth_field.final is None:
                raise EvaluationInputError(
                    f"{item.item_id}: ground truth field without final value"
                )
            definition = form.field(truth_field.name)
            result = predicted.get(truth_field.name)
            value, normalized, confidence = _machine_value(result) if result else (None, None, None)
            auto = bool(result and result.routing and result.routing.route == "auto_accept")
            record = FieldRecord(
                item_id=item.item_id,
                split=item.split,
                field=definition,
                form=form,
                truth_value=truth_field.final.value,
                truth_normalized=truth_field.final.normalized,
                predicted=result is not None,
                pred_value=value,
                pred_normalized=normalized,
                confidence=confidence,
                auto_accepted=auto,
                tags=tags.get(truth_field.name, ()),
            )
            doc_records.append(record)
        evaluation.records.extend(doc_records)
        evaluation.documents[item.item_id] = doc_records
    if not evaluation.records:
        raise EvaluationInputError("no items to evaluate (check the split filter)")
    return evaluation
