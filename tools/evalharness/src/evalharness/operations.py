"""Alignment and handling-time reports (Phase 1 plan §12.1, §12.2; step 19c).

Both come from the predictions, the pipeline's own document results, compared with the dataset's
ground truth. Aggregates only: no field value ever reaches a report.

**Alignment (§12.1):** the share of identified form pages whose automatic alignment passed the
quality gate, per form version and per upload channel, with exact Clopper-Pearson intervals; the
manual-alignment and not-aligned rates beside it. Where the ground truth carries the true
homography (synthetic data), the corner error of every automatically aligned page: the template
page's four corners mapped by the predicted and by the true homography, in millimetres. That
validates the quality gate itself: an accepted page with a large corner error is a gate that let
a bad alignment through.

**Handling time (§12.2):** active seconds per field (all review actions on it: both blind keys,
adjudication, corrections) by field type, and per document (all its fields), median and p90, from
``ReviewAction.duration_ms``. Supervisors' exception handling is not part of the document result
and is not counted here.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

from evalharness.stats import percentile
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.result import DocumentResult, PageResult

AUTOMATIC = frozenset({"corner_marks", "direct"})
GATE_CHECK_MM = 1.0
"""A reporting indicator, not a pipeline threshold: accepted pages whose worst corner is further
off than this are listed as possible gate escapes."""


@dataclass(frozen=True, slots=True)
class Pair:
    """One dataset item: its truth, the system's result (None if missing) and its form."""

    item_id: str
    truth: DocumentResult
    prediction: DocumentResult | None
    form: FormDefinition


@dataclass(frozen=True, slots=True)
class PageOutcome:
    form_key: str
    channel: str
    outcome: str
    """``automatic``, ``manual`` or ``not_aligned`` (identified but never aligned). An alignment
    without a method (results written before methods were recorded, ADR 0024) is automatic."""
    corner_error_mm: float | None
    """Worst of the four corners against the true homography, if known."""


def _matrix(values: tuple[float, ...]) -> np.ndarray:
    return np.asarray(values, dtype=np.float64).reshape(3, 3)


def corner_error_mm(
    predicted: tuple[float, ...],
    true: tuple[float, ...],
    width_mm: float,
    height_mm: float,
    dpi: float,
) -> float:
    """Worst distance, in mm, between the page corners mapped by two homographies (mm → px)."""
    corners = np.array(
        [[0, 0, 1], [width_mm, 0, 1], [width_mm, height_mm, 1], [0, height_mm, 1]],
        dtype=np.float64,
    ).T
    a, b = _matrix(predicted) @ corners, _matrix(true) @ corners
    a, b = a[:2] / a[2], b[:2] / b[2]
    return float(np.max(np.hypot(*(a - b))) * 25.4 / dpi)


def _truth_page(truth: DocumentResult, number: int) -> PageResult | None:
    return next((p for p in truth.pages if p.form_page == number), None)


def _page_outcomes(pair: Pair) -> tuple[list[PageOutcome], int]:
    """The identified form pages of one prediction, and how many truth form pages it did not
    identify at all (all of them for a missing prediction)."""
    truth_pages = [p for p in pair.truth.pages if p.role == "form_page"]
    predicted = [p for p in (pair.prediction.pages if pair.prediction else ()) if p.form_page]
    unidentified = max(0, len(truth_pages) - len(predicted))
    if pair.prediction is None:
        return [], unidentified
    channel = pair.prediction.provenance.channel if pair.prediction.provenance else "unknown"
    form_key = f"{pair.form.form_id}@{pair.form.version}"
    outcomes: list[PageOutcome] = []
    for page in predicted:
        if page.form_page is None:  # filtered above; keeps the type checker informed
            continue
        alignment = page.alignment
        if alignment is None:
            outcome = "not_aligned"
        elif alignment.method == "manual":
            outcome = "manual"
        else:
            outcome = "automatic"
        error = None
        true_page = _truth_page(pair.truth, page.form_page)
        page_def = next((d for d in pair.form.pages if d.number == page.form_page), None)
        if (
            outcome == "automatic"
            and alignment is not None
            and true_page is not None
            and true_page.alignment is not None
            and page_def is not None
        ):
            dpi = float(
                (true_page.quality.dpi_x if true_page.quality else None)
                or (page.quality.dpi_x if page.quality else None)
                or 300
            )
            error = corner_error_mm(
                alignment.homography,
                true_page.alignment.homography,
                page_def.size_mm.width,
                page_def.size_mm.height,
                dpi,
            )
        outcomes.append(PageOutcome(form_key, channel, outcome, error))
    return outcomes, unidentified


@dataclass(slots=True)
class Operations:
    """What the two reports need, gathered item by item while the evaluation loads, so the
    documents themselves are not kept (they are large; keeping them all slowed loading)."""

    outcomes: list[PageOutcome] = field(default_factory=list)
    unidentified_pages: int = 0
    by_field_type: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    """Active seconds per field, by field type."""
    per_document: list[float] = field(default_factory=list)
    actions: Counter[str] = field(default_factory=Counter)
    untimed_actions: int = 0

    def add(self, pair: Pair) -> None:
        outcomes, unidentified = _page_outcomes(pair)
        self.outcomes.extend(outcomes)
        self.unidentified_pages += unidentified
        if pair.prediction is None:
            return
        document, timed = 0.0, False
        for result in pair.prediction.fields:
            if not result.reviews:
                continue
            seconds = 0.0
            for action in result.reviews:
                self.actions[action.action] += 1
                if action.duration_ms is None:
                    self.untimed_actions += 1
                    continue
                seconds += action.duration_ms / 1000
                timed = True
            self.by_field_type[pair.form.field(result.name).type.value].append(seconds)
            document += seconds
        if timed:
            self.per_document.append(document)


def median_p90(values: list[float]) -> tuple[float, float]:
    return percentile(values, 50), percentile(values, 90)
