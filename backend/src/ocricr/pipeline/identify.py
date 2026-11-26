"""Form identification of one preprocessed page (Phase 1 plan §5.6; ADR 0025).

1. **QR code** (zxing-cpp): a payload equal to a published form's ``qr_payload`` names the form
   and version. The page is the form's page carrying the QR anchor. If several pages carry one,
   template matching picks among them.
2. **Template matching:** the deskewed page thumbnail is correlated with every template page of
   every published form. A clear winner (score and lead over the runner-up) identifies the page.
3. Otherwise the page is ``unidentified`` (nothing looks like it: later an attachment, or the
   document goes to a person), or ``needs_classification`` (two templates look alike: a supervisor
   decides).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import numpy as np
import zxingcpp
from numpy.typing import NDArray

from ocricr.pipeline.catalog import CatalogForm, TemplatePage, thumbnail
from ocricr.pipeline.quality import Gray

MATCH_MIN: Final = 0.4
"""Correlation needed to accept a template match. Synthetic scans of form pages score 0.69 or
more against their own template; attachment pages at most 0.19 (ADR 0025)."""
MATCH_MARGIN: Final = 0.1
"""Lead over the next-best template needed to decide without a person (synthetic: 0.36 or more)."""
SHIFT: Final = 2
"""Shift search in thumbnail pixels (about ±7 mm on A4): absorbs scanner offset."""


class Method(StrEnum):
    QR_CODE = "qr_code"
    TEMPLATE = "template"


class IdentifyOutcome(StrEnum):
    IDENTIFIED = "identified"
    UNIDENTIFIED = "unidentified"
    NEEDS_CLASSIFICATION = "needs_classification"


@dataclass(frozen=True, slots=True)
class Identification:
    outcome: IdentifyOutcome
    form_id: str | None = None
    form_version: str | None = None
    form_page: int | None = None
    method: Method | None = None
    score: float | None = None


def read_qr_codes(gray: Gray) -> list[str]:
    formats = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode)
    return [r.text for r in zxingcpp.read_barcodes(gray, formats=formats)]


def correlate(a: NDArray[np.float64], b: NDArray[np.float64], shift: int = SHIFT) -> float:
    """Best normalized correlation of two equal-sized thumbnails over small relative shifts."""
    height, width = a.shape
    best = -1.0
    for dy in range(-shift, shift + 1):
        for dx in range(-shift, shift + 1):
            pa = a[max(0, dy) : height + min(0, dy), max(0, dx) : width + min(0, dx)]
            pb = b[max(0, -dy) : height + min(0, -dy), max(0, -dx) : width + min(0, -dx)]
            pa = (pa - pa.mean()) / (pa.std() + 1e-9)
            pb = (pb - pb.mean()) / (pb.std() + 1e-9)
            best = max(best, float((pa * pb).mean()))
    return best


def _scores(
    thumb: NDArray[np.float64], pages: Sequence[TemplatePage]
) -> list[tuple[float, TemplatePage]]:
    scored = [(correlate(thumb, p.thumb), p) for p in pages]
    return sorted(scored, key=lambda s: s[0], reverse=True)


def _decide(scored: list[tuple[float, TemplatePage]], method: Method) -> Identification:
    if not scored:
        return Identification(IdentifyOutcome.UNIDENTIFIED)
    best_score, best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else -1.0
    if best_score < MATCH_MIN:
        return Identification(IdentifyOutcome.UNIDENTIFIED, score=round(best_score, 3))
    if best_score - runner_up < MATCH_MARGIN:
        return Identification(IdentifyOutcome.NEEDS_CLASSIFICATION, score=round(best_score, 3))
    return Identification(
        IdentifyOutcome.IDENTIFIED,
        best.form_id,
        best.form_version,
        best.page,
        method,
        round(best_score, 3),
    )


def identify(gray: Gray, skew_degrees: float, forms: Sequence[CatalogForm]) -> Identification:
    thumb = thumbnail(gray, skew_degrees)
    payloads = set(read_qr_codes(gray))
    by_qr = [f for f in forms if f.definition.identification.qr_payload in payloads]
    if len(by_qr) == 1:
        qr_pages = [p for p in by_qr[0].pages if p.has_qr]
        if len(qr_pages) == 1:
            page = qr_pages[0]
            score = round(correlate(thumb, page.thumb), 3)
            return Identification(
                IdentifyOutcome.IDENTIFIED,
                page.form_id,
                page.form_version,
                page.page,
                Method.QR_CODE,
                score,
            )
        if qr_pages:
            return _decide(_scores(thumb, qr_pages), Method.QR_CODE)
    all_pages = [p for f in forms for p in f.pages]
    return _decide(_scores(thumb, all_pages), Method.TEMPLATE)
