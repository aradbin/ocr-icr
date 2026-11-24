"""Reference systems that make the harness checkable: their scores are known in advance.

- ``oracle``: returns the truth, auto-accepted, confidence 1: 100% accuracy and automation.
- ``null``: returns nothing and sends everything to review: 0% automation.
- ``noisy``: draws a confidence c per field and is wrong with probability 1 - c, so it is perfectly
  calibrated by construction; auto-accepts when c >= threshold.
"""

from __future__ import annotations

import random
from itertools import pairwise
from pathlib import Path

from evalharness.textmetrics import graphemes
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    ComponentRef,
    DocumentResult,
    FieldResult,
    FieldValue,
    RoutingDecision,
    StateChange,
    ValueCandidate,
)

KINDS = ("oracle", "null", "noisy")
_CHAIN = (
    None,
    DocumentState.RECEIVED,
    DocumentState.PREPROCESSED,
    DocumentState.CLASSIFIED,
    DocumentState.EXTRACTED,
)


def corrupt(value: FieldValue, rng: random.Random) -> FieldValue:
    """A different value of the same kind."""
    if isinstance(value, bool):
        return not value
    if value is None or value == "":
        return "X"
    chars = graphemes(value)
    i = rng.randrange(len(chars))
    replacement = "7" if chars[i] != "7" else "1"
    if not chars[i].isdigit():
        replacement = "Q" if chars[i] != "Q" else "Z"
    chars[i] = replacement
    return "".join(chars)


def _field(
    name: str,
    value: FieldValue,
    normalized: FieldValue,
    confidence: float,
    auto: bool,
    source: ComponentRef,
) -> FieldResult:
    candidate = ValueCandidate(
        value=value, normalized=normalized, confidence=confidence, source=source
    )
    return FieldResult(
        name=name,
        state=FieldState.AUTO_ACCEPTED if auto else FieldState.NEEDS_REVIEW,
        confidence=confidence,
        candidates=(candidate,),
        routing=RoutingDecision(route="auto_accept" if auto else "review"),
    )


def predict(
    truth: DocumentResult, kind: str, rng: random.Random, threshold: float = 0.9
) -> DocumentResult:
    source = ComponentRef(name=f"baseline_{kind}", version="0.1.0")
    fields = []
    for f in truth.fields:
        if f.final is None:
            raise ValueError("ground truth field without a final value")
        if kind == "oracle":
            fields.append(_field(f.name, f.final.value, f.final.normalized, 1.0, True, source))
        elif kind == "null":
            fields.append(
                FieldResult(
                    name=f.name,
                    state=FieldState.NEEDS_REVIEW,
                    routing=RoutingDecision(route="review"),
                )
            )
        elif kind == "noisy":
            confidence = rng.uniform(0.5, 1.0)
            value, normalized = f.final.value, f.final.normalized
            if rng.random() > confidence:
                value = corrupt(value, rng)
                normalized = corrupt(normalized, rng) if normalized == f.final.value else value
                if normalized == f.final.normalized:
                    normalized = corrupt(normalized, rng)
            fields.append(
                _field(f.name, value, normalized, confidence, confidence >= threshold, source)
            )
        else:
            raise ValueError(f"unknown baseline {kind!r}; choose from {KINDS}")
    at = truth.history[0].at
    history = tuple(
        StateChange(from_state=a, to_state=b, at=at) for a, b in pairwise(_CHAIN) if b is not None
    )
    return DocumentResult(
        schema_version=truth.schema_version,
        document_id=truth.document_id,
        tenant_id=truth.tenant_id,
        state=DocumentState.EXTRACTED,
        history=history,
        pages=truth.pages,
        fields=tuple(fields),
    )


def write_predictions(manifest_path: Path, kind: str, out: Path, seed: int = 0) -> int:
    manifest = DatasetManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    for item in manifest.items:
        truth_path = manifest_path.parent / item.ground_truth.path
        truth = DocumentResult.model_validate_json(truth_path.read_text(encoding="utf-8"))
        rng = random.Random(f"{seed}:{item.item_id}")
        result = predict(truth, kind, rng)
        (out / f"{item.item_id}.json").write_text(result.model_dump_json(indent=2), "utf-8")
    return len(manifest.items)
