"""Aggregate field records into the metrics of BUILD_PLAN §8, always with exact confidence
intervals, and always broken down by field type, criticality, field and edge case."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from evalharness.data import Evaluation, FieldRecord
from evalharness.stats import clopper_pearson
from evalharness.textmetrics import char_errors, word_errors
from ocricr.core.schemas.formdef import FieldType

REPORT_VERSION = "0.1"
CONFIDENCE = 0.95
_TEXT_TYPES = {FieldType.CHAR_BOXES, FieldType.TEXT_LINE, FieldType.DATE}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Rate(Model):
    """k of n, with an exact two-sided Clopper-Pearson interval."""

    k: int
    n: int
    value: float | None
    ci_low: float
    ci_high: float

    @classmethod
    def of(cls, k: int, n: int) -> Rate:
        low, high = clopper_pearson(k, n, CONFIDENCE)
        return cls(k=k, n=n, value=k / n if n else None, ci_low=low, ci_high=high)


class Group(Model):
    fields: int
    accuracy: Rate
    """Share of fields whose machine value equals the truth (normalized)."""
    automation: Rate
    """Share of fields auto-accepted (no human touch)."""
    auto_accuracy: Rate
    """Accuracy among auto-accepted fields: must meet the accuracy target."""
    cer: float | None
    """Grapheme error rate of raw values over text-like fields (None if there are none)."""
    wer: float | None
    empty_truth: int
    """Fields whose correct value is empty (blank, unticked)."""


class TargetCheck(Model):
    scope: str
    """'criticality:<level>' or 'field:<name>'."""
    target: float
    auto_accuracy: Rate
    status: Literal["met", "not_met", "insufficient_evidence", "no_auto_accepted"]
    """'met' only if the interval's lower bound clears the target."""


class DatasetInfo(Model):
    dataset_id: str
    version: str
    provenance: str
    items: int
    splits: list[str]


class Report(Model):
    report_version: str = REPORT_VERSION
    created_at: datetime | None = None
    system: str
    dataset: DatasetInfo
    forms: list[str]
    confidence_level: float = CONFIDENCE
    summary: Group
    by_field_type: dict[str, Group]
    by_criticality: dict[str, Group]
    by_field: dict[str, Group]
    by_edge_case: dict[str, Group]
    documents: int
    stp: Rate
    """Share of documents with every field auto-accepted (straight-through processing)."""
    stp_by_document_case: dict[str, Rate]
    targets: list[TargetCheck]
    warnings: list[str]


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def group(records: Iterable[FieldRecord]) -> Group:
    records = list(records)
    correct = sum(r.correct for r in records)
    auto = [r for r in records if r.auto_accepted]
    char_edits = char_total = word_edits = word_total = 0
    for r in records:
        if r.field.type not in _TEXT_TYPES:
            continue
        truth = _text(r.truth_value) or ""
        prediction = _text(r.pred_value) or ""
        if not truth and not prediction:
            continue
        e, n = char_errors(truth, prediction)
        char_edits, char_total = char_edits + e, char_total + max(n, 1 if e else 0)
        e, n = word_errors(truth, prediction)
        word_edits, word_total = word_edits + e, word_total + max(n, 1 if e else 0)
    return Group(
        fields=len(records),
        accuracy=Rate.of(correct, len(records)),
        automation=Rate.of(len(auto), len(records)),
        auto_accuracy=Rate.of(sum(r.correct for r in auto), len(auto)),
        cer=char_edits / char_total if char_total else None,
        wer=word_edits / word_total if word_total else None,
        empty_truth=sum(r.truth_normalized in (None, "", False) for r in records),
    )


def _grouped(records: list[FieldRecord], key: object) -> dict[str, Group]:
    buckets: dict[str, list[FieldRecord]] = defaultdict(list)
    for r in records:
        for k in key(r):  # type: ignore[operator]
            buckets[k].append(r)
    return {k: group(v) for k, v in sorted(buckets.items())}


def _check(scope: str, target: float, records: list[FieldRecord]) -> TargetCheck:
    auto = [r for r in records if r.auto_accepted]
    rate = Rate.of(sum(r.correct for r in auto), len(auto))
    if not auto:
        status: Literal["met", "not_met", "insufficient_evidence", "no_auto_accepted"] = (
            "no_auto_accepted"
        )
    elif rate.ci_low >= target:
        status = "met"
    elif rate.ci_high < target:
        status = "not_met"
    else:
        status = "insufficient_evidence"
    return TargetCheck(scope=scope, target=target, auto_accuracy=rate, status=status)


def target_checks(records: list[FieldRecord]) -> list[TargetCheck]:
    checks = []
    by_level: dict[str, list[FieldRecord]] = defaultdict(list)
    by_field: dict[str, list[FieldRecord]] = defaultdict(list)
    for r in records:
        by_level[r.field.criticality.value].append(r)
        by_field[r.field.name].append(r)
    for level, rs in sorted(by_level.items()):
        targets = {r.form.accuracy_target(r.field) for r in rs if r.field.accuracy_target is None}
        if len(targets) == 1:
            checks.append(_check(f"criticality:{level}", targets.pop(), rs))
    for name, rs in sorted(by_field.items()):
        checks.append(_check(f"field:{name}", rs[0].form.accuracy_target(rs[0].field), rs))
    return checks


def build_report(evaluation: Evaluation, system: str, created_at: datetime | None = None) -> Report:
    records = evaluation.records
    manifest = evaluation.manifest
    documents = evaluation.documents
    stp_docs = [all(r.auto_accepted for r in rs) for rs in documents.values()]
    by_case: dict[str, list[bool]] = defaultdict(list)
    for item_id, rs in documents.items():
        for case in evaluation.document_tags.get(item_id, ()):
            by_case[case].append(all(r.auto_accepted for r in rs))
    warnings = []
    if evaluation.missing_predictions:
        warnings.append(
            f"{len(evaluation.missing_predictions)} item(s) have no prediction file; "
            "their fields count as wrong and not automated"
        )
    if manifest.provenance.value == "synthetic":
        warnings.append("Synthetic data: never use these numbers as accuracy claims.")
    return Report(
        created_at=created_at,
        system=system,
        dataset=DatasetInfo(
            dataset_id=manifest.dataset_id,
            version=manifest.version,
            provenance=manifest.provenance.value,
            items=len(documents),
            splits=sorted({r.split.value for r in records}),
        ),
        forms=sorted({r.form.key for r in records}),
        summary=group(records),
        by_field_type=_grouped(records, lambda r: [r.field.type.value]),
        by_criticality=_grouped(records, lambda r: [r.field.criticality.value]),
        by_field=_grouped(records, lambda r: [r.field.name]),
        by_edge_case=_grouped(records, lambda r: list(r.tags) or ["none"]),
        documents=len(documents),
        stp=Rate.of(sum(stp_docs), len(stp_docs)),
        stp_by_document_case={k: Rate.of(sum(v), len(v)) for k, v in sorted(by_case.items())},
        targets=target_checks(records),
        warnings=warnings,
    )
