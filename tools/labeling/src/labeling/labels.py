"""Label logs → agreement, disputes, adjudication and ground truth."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from evalharness.normalize import normalize
from evalharness.stats import clopper_pearson
from evalharness.textmetrics import char_errors
from labeling.models import Bundle, LabelEvent, Marker, Task
from ocricr.core.ids import DocumentId, PageId, TenantId
from ocricr.core.schemas.common import SCHEMA_VERSION
from ocricr.core.schemas.dataset import (
    DatasetItem,
    DatasetManifest,
    DatasetProvenance,
    FileRef,
)
from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    DocumentResult,
    FieldResult,
    FieldValue,
    FinalValue,
    PageResult,
    RuleActor,
    StateChange,
)

LABEL_ACTOR = RuleActor(rule="human_labels")
LABELS_TENANT = TenantId.parse("ten_" + "0" * 31 + "2")
_AGREEMENT_MARKERS = {Marker.ILLEGIBLE, Marker.BAD_CROP}
"""Markers that change what the label means; others (uncertain, outside box ...) are notes."""


def read_events(path: Path) -> list[LabelEvent]:
    """All events from one ``.jsonl`` file or every ``.jsonl`` file in a directory."""
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    events = []
    for file in files:
        for line in file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(LabelEvent.model_validate_json(line))
    return events


def latest_labels(events: list[LabelEvent]) -> dict[str, dict[tuple[str, str], LabelEvent]]:
    """task_id → {(annotator, role): their latest event}."""
    out: dict[str, dict[tuple[str, str], LabelEvent]] = defaultdict(dict)
    for e in sorted(events, key=lambda e: e.at):
        out[e.task_id][(e.annotator, e.role)] = e
    return out


def _key(e: LabelEvent) -> tuple[object, frozenset[Marker]]:
    value: object = e.value
    if isinstance(value, str):
        value = " ".join(unicodedata.normalize("NFC", value).split())
    return value, frozenset(set(e.markers) & _AGREEMENT_MARKERS)


def agrees(a: LabelEvent, b: LabelEvent) -> bool:
    return _key(a) == _key(b)


def disputed_tasks(bundle: Bundle, events: list[LabelEvent]) -> dict[str, list[LabelEvent]]:
    """Double-annotated tasks whose annotators disagree and that have no adjudication yet."""
    latest = latest_labels(events)
    disputes = {}
    for task in bundle.tasks:
        labels = latest.get(task.task_id, {})
        if any(role == "adjudicator" for _, role in labels):
            continue
        answers = [e for (_, role), e in labels.items() if role == "annotator"]
        if len(answers) >= 2 and not all(agrees(answers[0], x) for x in answers[1:]):
            disputes[task.task_id] = answers
    return disputes


@dataclass(frozen=True, slots=True)
class FinalLabel:
    task: Task
    event: LabelEvent
    source: str
    """'single', 'agreed' or 'adjudicated'."""


class UnresolvedLabelsError(ValueError):
    pass


def final_labels(bundle: Bundle, events: list[LabelEvent]) -> dict[str, FinalLabel]:
    """One label per task. Fails if a task is unlabeled or a dispute is not adjudicated."""
    latest = latest_labels(events)
    finals: dict[str, FinalLabel] = {}
    missing, disputed = [], []
    for task in bundle.tasks:
        labels = latest.get(task.task_id, {})
        adjudications = [e for (_, role), e in labels.items() if role == "adjudicator"]
        answers = [labels[(a, "annotator")] for a in task.assigned_to if (a, "annotator") in labels]
        if adjudications:
            finals[task.task_id] = FinalLabel(task, adjudications[-1], "adjudicated")
        elif len(answers) < len(task.assigned_to):
            missing.append(task.task_id)
        elif all(agrees(answers[0], x) for x in answers[1:]):
            finals[task.task_id] = FinalLabel(
                task, answers[0], "agreed" if len(answers) > 1 else "single"
            )
        else:
            disputed.append(task.task_id)
    if missing or disputed:
        raise UnresolvedLabelsError(
            f"{len(missing)} task(s) not fully labeled, {len(disputed)} dispute(s) not adjudicated"
        )
    return finals


def agreement_report(bundle: Bundle, events: list[LabelEvent]) -> dict[str, object]:
    """Inter-annotator agreement per field type on double-annotated tasks (label quality)."""
    latest = latest_labels(events)
    per_type: dict[str, list[tuple[bool, int, int]]] = defaultdict(list)
    for task in bundle.tasks:
        if len(task.assigned_to) < 2:
            continue
        labels = latest.get(task.task_id, {})
        answers = [labels[(a, "annotator")] for a in task.assigned_to if (a, "annotator") in labels]
        if len(answers) < 2:
            continue
        a, b = answers[0], answers[1]
        edits = total = 0
        if isinstance(a.value, str) or isinstance(b.value, str):
            edits, total = char_errors(str(a.value or ""), str(b.value or ""))
        per_type[task.field_type].append((agrees(a, b), edits, total))
    rows: dict[str, object] = {}
    for field_type, results in sorted(per_type.items()):
        k, n = sum(ok for ok, _, _ in results), len(results)
        low, high = clopper_pearson(k, n)
        chars = sum(t for _, _, t in results)
        rows[field_type] = {
            "double_annotated": n,
            "exact_agreement": k / n,
            "ci_low": low,
            "ci_high": high,
            "character_disagreement_rate": (sum(e for _, e, _ in results) / chars)
            if chars
            else None,
        }
    return {"guide_version": bundle.guide_version, "by_field_type": rows}


def _value(task: Task, event: LabelEvent, form: FormDefinition) -> tuple[FieldValue, FieldValue]:
    if Marker.ILLEGIBLE in event.markers or Marker.BAD_CROP in event.markers:
        return None, None  # excluded from scoring through its tag (see meta.json)
    if isinstance(event.value, str):
        return event.value, normalize(form.field(task.field), event.value)
    return event.value, event.value


def build_dataset(
    bundle: Bundle,
    events: list[LabelEvent],
    bundle_dir: Path,
    out: Path,
    dataset_id: str,
    version: str,
) -> DatasetManifest:
    """Write ground truth (``DocumentResult`` per item, every field final), per-item ``meta.json``
    with label markers as edge-case tags, and a ``DatasetManifest`` referencing the source pages."""
    finals = final_labels(bundle, events)
    by_item: dict[str, list[FinalLabel]] = defaultdict(list)
    for label in finals.values():
        by_item[label.task.item_id].append(label)
    forms: dict[str, FormDefinition] = {}
    source_dir = Path(bundle.source_dataset).parent
    at = datetime.now(UTC)
    items = []
    for item in bundle.items:
        key = f"{item.form_id}@{item.form_version}"
        form = forms.setdefault(
            key, load_form_definition(Path(bundle.form_dirs[key]) / "form.yaml")
        )
        labels = {lab.task.field: lab for lab in by_item.get(item.item_id, [])}
        fields, tags = [], {}
        for f in form.fields:
            chosen = labels.get(f.name)
            if chosen is None:
                value, normalized = None, None
                masked = f.name in bundle.masked.get(item.item_id, ())
                tags[f.name] = ["masked" if masked else "page_missing"]
            else:
                value, normalized = _value(chosen.task, chosen.event, form)
                if chosen.event.markers:
                    tags[f.name] = [m.value for m in chosen.event.markers]
            fields.append(
                FieldResult(
                    name=f.name,
                    state=FieldState.FINAL,
                    final=FinalValue(
                        value=value, normalized=normalized, produced_by=LABEL_ACTOR, at=at
                    ),
                )
            )
        pages = tuple(
            PageResult(
                page_id=PageId.new(),
                source_index=i,
                role="unknown",
                image_key=p.path,
                image_sha256=p.sha256,
                width_px=1,
                height_px=1,
            )
            for i, p in enumerate(item.pages)
        )
        chain = [
            None,
            DocumentState.RECEIVED,
            DocumentState.PREPROCESSED,
            DocumentState.CLASSIFIED,
            DocumentState.EXTRACTED,
            DocumentState.VERIFIED,
        ]
        truth = DocumentResult(
            schema_version=SCHEMA_VERSION,
            document_id=DocumentId.new(),
            tenant_id=LABELS_TENANT,
            state=DocumentState.VERIFIED,
            history=tuple(
                StateChange(from_state=a, to_state=b, at=at, actor=LABEL_ACTOR)
                for a, b in pairwise(chain)
                if b is not None
            ),
            pages=pages,
            fields=tuple(fields),
        )
        base = Path("items") / item.item_id
        truth_bytes = truth.model_dump_json(indent=2).encode("utf-8")
        (out / base).mkdir(parents=True, exist_ok=True)
        (out / base / "truth.json").write_bytes(truth_bytes)
        sources = sorted({lab.source for lab in labels.values()})
        meta = {"field_edge_cases": tags, "label_sources": sources}
        (out / base / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True), "utf-8")
        page_refs = []
        for p in item.pages:
            target = out / p.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source_dir / p.path).read_bytes())
            page_refs.append(FileRef(path=p.path, sha256=p.sha256))
        items.append(
            DatasetItem(
                item_id=item.item_id,
                split=item.split,
                group_key=item.group_key,
                form_id=item.form_id,
                form_version=item.form_version,
                pages=tuple(page_refs),
                ground_truth=FileRef(
                    path=(base / "truth.json").as_posix(),
                    sha256=hashlib.sha256(truth_bytes).hexdigest(),
                ),
            )
        )
    provenance = DatasetProvenance(bundle.provenance)
    manifest = DatasetManifest(
        schema_version=SCHEMA_VERSION,
        dataset_id=dataset_id,
        version=version,
        provenance=provenance,
        description=f"Labeled from bundle {bundle.bundle_id}",
        created_at=at,
        generator="labeling build" if provenance is DatasetProvenance.SYNTHETIC else None,
        labeling_guide_version=bundle.guide_version,
        items=tuple(items),
    )
    (out / "manifest.json").write_text(manifest.model_dump_json(indent=2), "utf-8")
    return manifest
