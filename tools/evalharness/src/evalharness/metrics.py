"""Aggregate field records into the metrics of BUILD_PLAN §8, always with exact confidence
intervals, and always broken down by field type, criticality, field and edge case."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from evalharness import calibration as cal
from evalharness import operations as ops
from evalharness.data import Evaluation, FieldRecord
from evalharness.stats import clopper_pearson, percentile
from evalharness.textmetrics import char_errors, word_errors
from ocricr.core.schemas.formdef import FieldType

REPORT_VERSION = "0.2"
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


class ReliabilityBin(Model):
    low: float
    high: float
    count: int
    mean_confidence: float
    accuracy: float


class CurvePoint(Model):
    threshold: float
    coverage: float
    accuracy: float


class OperatingPoint(Model):
    """Lowest threshold whose accepted fields meet the target by the interval's lower bound."""

    target: float
    threshold: float | None
    coverage: float | None
    accepted_accuracy: Rate | None


class Calibration(Model):
    scored_fields: int
    """Fields with a prediction and a confidence; others are excluded here."""
    ece: float | None
    aurc: float | None
    reliability: list[ReliabilityBin]
    risk_coverage: list[CurvePoint]
    operating_point: OperatingPoint | None


class StageTiming(Model):
    runs: int
    p50_s: float
    p95_s: float
    total_s: float


class Timings(Model):
    """From the predictions' stage records; measured on whatever machine produced them."""

    documents: int
    pages: int
    document_p50_s: float
    document_p95_s: float
    pages_per_hour_single_worker: float
    stages: dict[str, StageTiming]


class CornerError(Model):
    """Worst corner per automatically aligned page against the true homography, in mm."""

    pages: int
    mean_mm: float
    p95_mm: float
    max_mm: float
    accepted_above_check: int
    """Accepted pages whose worst corner is off by more than ``check_mm``: possible gate escapes."""
    check_mm: float = ops.GATE_CHECK_MM


class AlignmentReport(Model):
    """Plan §12.1: identified form pages and how they were aligned."""

    identified_pages: int
    unidentified_pages: int
    """Form pages of the truth that no prediction identified (missing predictions included)."""
    automatic: Rate
    """Share of identified pages whose automatic alignment passed the quality gate."""
    manual: Rate
    not_aligned: Rate
    automatic_by_form: dict[str, Rate]
    automatic_by_channel: dict[str, Rate]
    corner_error: CornerError | None
    """Only where the truth carries the true homography (synthetic data)."""


class SecondsSummary(Model):
    count: int
    median_s: float
    p90_s: float


class HandlingReport(Model):
    """Plan §12.2: active handling time from the review actions."""

    per_document: SecondsSummary
    per_field_by_type: dict[str, SecondsSummary]
    actions: dict[str, int]
    untimed_actions: int
    """Review actions without a duration (not counted in the times)."""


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
    calibration: dict[str, Calibration]
    """'all' and per criticality level."""
    timings: Timings | None
    alignment: AlignmentReport | None = None
    handling: HandlingReport | None = None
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


def calibration_for(records: list[FieldRecord], target: float | None) -> Calibration:
    points = cal.scored(records)
    operating = None
    if target is not None:
        found = cal.threshold_for_target(points, target, CONFIDENCE)
        operating = OperatingPoint(
            target=target,
            threshold=found[0] if found else None,
            coverage=found[1] if found else None,
            accepted_accuracy=Rate.of(found[2], found[3]) if found else None,
        )
    return Calibration(
        scored_fields=len(points),
        ece=cal.expected_calibration_error(points),
        aurc=cal.aurc(points),
        reliability=[
            ReliabilityBin(low=lo, high=hi, count=n, mean_confidence=c, accuracy=a)
            for lo, hi, n, c, a in cal.reliability(points)
        ],
        risk_coverage=[
            CurvePoint(threshold=t, coverage=c, accuracy=a) for t, c, a in cal.risk_coverage(points)
        ],
        operating_point=operating,
    )


def _calibration(records: list[FieldRecord]) -> dict[str, Calibration]:
    out = {"all": calibration_for(records, None)}
    levels: dict[str, list[FieldRecord]] = defaultdict(list)
    for r in records:
        levels[r.field.criticality.value].append(r)
    for level, rs in sorted(levels.items()):
        out[level] = calibration_for(rs, rs[0].form.accuracy_target(rs[0].field))
    return out


def _timings(evaluation: Evaluation) -> Timings | None:
    docs = evaluation.document_seconds
    if not docs:
        return None
    total = sum(docs)
    return Timings(
        documents=len(docs),
        pages=evaluation.pages,
        document_p50_s=percentile(docs, 50),
        document_p95_s=percentile(docs, 95),
        pages_per_hour_single_worker=evaluation.pages / total * 3600 if total > 0 else 0.0,
        stages={
            name: StageTiming(
                runs=len(v), p50_s=percentile(v, 50), p95_s=percentile(v, 95), total_s=sum(v)
            )
            for name, v in sorted(evaluation.stage_seconds.items())
        },
    )


def _rate_by(outcomes: list[ops.PageOutcome], key: str) -> dict[str, Rate]:
    groups: dict[str, list[ops.PageOutcome]] = defaultdict(list)
    for outcome in outcomes:
        groups[getattr(outcome, key)].append(outcome)
    return {
        k: Rate.of(sum(o.outcome == "automatic" for o in v), len(v))
        for k, v in sorted(groups.items())
    }


def _alignment(evaluation: Evaluation) -> AlignmentReport | None:
    outcomes, unidentified = (
        evaluation.operations.outcomes,
        evaluation.operations.unidentified_pages,
    )
    if not outcomes:
        return None
    n = len(outcomes)
    counts = {kind: sum(o.outcome == kind for o in outcomes) for kind in ("automatic", "manual")}
    errors = [o.corner_error_mm for o in outcomes if o.corner_error_mm is not None]
    corner = None
    if errors:
        corner = CornerError(
            pages=len(errors),
            mean_mm=sum(errors) / len(errors),
            p95_mm=percentile(errors, 95),
            max_mm=max(errors),
            accepted_above_check=sum(e > ops.GATE_CHECK_MM for e in errors),
        )
    return AlignmentReport(
        identified_pages=n,
        unidentified_pages=unidentified,
        automatic=Rate.of(counts["automatic"], n),
        manual=Rate.of(counts["manual"], n),
        not_aligned=Rate.of(n - counts["automatic"] - counts["manual"], n),
        automatic_by_form=_rate_by(outcomes, "form_key"),
        automatic_by_channel=_rate_by(outcomes, "channel"),
        corner_error=corner,
    )


def _seconds(values: list[float]) -> SecondsSummary:
    median, p90 = ops.median_p90(values)
    return SecondsSummary(count=len(values), median_s=median, p90_s=p90)


def _handling(evaluation: Evaluation) -> HandlingReport | None:
    found = evaluation.operations
    if not found.per_document:
        return None
    return HandlingReport(
        per_document=_seconds(found.per_document),
        per_field_by_type={k: _seconds(v) for k, v in sorted(found.by_field_type.items()) if v},
        actions=dict(sorted(found.actions.items())),
        untimed_actions=found.untimed_actions,
    )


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
    if evaluation.excluded_fields:
        warnings.append(
            f"{evaluation.excluded_fields} field(s) excluded: illegible, bad crop or masked"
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
        calibration=_calibration(records),
        timings=_timings(evaluation),
        alignment=_alignment(evaluation),
        handling=_handling(evaluation),
        warnings=warnings,
    )
