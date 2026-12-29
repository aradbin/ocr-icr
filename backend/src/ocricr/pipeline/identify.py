"""Form identification of one preprocessed page (Phase 1 plan §5.6; ADR 0025).

1. **QR code** (zxing-cpp): a payload equal to a published form's ``qr_payload`` names the form
   and version. The page is the form's page carrying the QR anchor. If several pages carry one,
   template matching picks among them.
2. **Template matching:** the deskewed page thumbnail is correlated with every template page of
   every published form. A clear winner (score and lead over the runner-up) identifies the page.
3. **Alignment:** without a clear lead, the page is aligned with each of the close templates
   (``pipeline.registration``). The one whose printed lines fit identifies the page, if no other's
   do. Pages of one form often share a coloured margin or header, which
   dominates a thumbnail, and handwriting narrows the lead further. A black and white scan loses
   that shading and may resemble no thumbnail, so there the best few templates are always tried.
4. Otherwise the page is ``unidentified`` (nothing looks like it: later an attachment, or the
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
from ocricr.pipeline.registration import Registration, register

MATCH_MIN: Final = 0.4
"""Correlation needed to accept a template match. Synthetic scans of form pages score 0.69 or
more against their own template; attachment pages at most 0.19 (ADR 0025)."""
MATCH_MARGIN: Final = 0.1
"""Lead over the next-best template needed to decide without a person (synthetic: 0.36 or more)."""
MAX_ALIGNED: Final = 4
"""Templates aligned at most for one page (seconds each); a wider tie goes to a person."""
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


def _identified(match: tuple[float, TemplatePage], method: Method) -> Identification:
    score, page = match
    return Identification(
        IdentifyOutcome.IDENTIFIED,
        page.form_id,
        page.form_version,
        page.page,
        method,
        round(score, 3),
    )


def _decide(scored: list[tuple[float, TemplatePage]], method: Method) -> Identification:
    if not scored:
        return Identification(IdentifyOutcome.UNIDENTIFIED)
    best_score = scored[0][0]
    runner_up = scored[1][0] if len(scored) > 1 else -1.0
    if best_score < MATCH_MIN:
        return Identification(IdentifyOutcome.UNIDENTIFIED, score=round(best_score, 3))
    if best_score - runner_up < MATCH_MARGIN:
        return Identification(IdentifyOutcome.NEEDS_CLASSIFICATION, score=round(best_score, 3))
    return _identified(scored[0], method)


def _align(
    gray: Gray,
    dpi: float,
    skew: float,
    forms: Sequence[CatalogForm],
    scored: list[tuple[float, TemplatePage]],
    black_and_white: bool,
) -> tuple[float, TemplatePage] | None:
    """The one close match whose printed lines fit the scan clearly better than the others'."""
    if black_and_white and scored[0][0] < MATCH_MIN:
        close = scored[:MAX_ALIGNED]  # thumbnails cannot rank a page that lost its shading
    else:
        close = [(score, page) for score, page in scored if scored[0][0] - score < MATCH_MARGIN]
    if len(close) > MAX_ALIGNED:
        return None
    definitions = {f.key: f.definition for f in forms}

    def fit(page: TemplatePage) -> Registration:
        definition = definitions[page.form_id, page.form_version].page(page.page)
        return register(
            gray, dpi, skew, page.image, page.dpi, definition, black_and_white=black_and_white
        )

    fits = sorted(((fit(m[1]), m) for m in close), key=lambda f: f[0].agreement, reverse=True)
    best, match = fits[0]
    clear = all(
        best.agreement - other.agreement >= MATCH_MARGIN and not other.accepted
        for other, _ in fits[1:2]
    )
    return match if best.accepted and clear else None


def identify(
    gray: Gray,
    dpi: float,
    skew_degrees: float,
    forms: Sequence[CatalogForm],
    *,
    black_and_white: bool = False,
) -> Identification:
    """Which form page this is. ``black_and_white``: scanned with 1 bit per pixel."""
    thumb = thumbnail(gray, skew_degrees)

    def match(pages: Sequence[TemplatePage], method: Method) -> Identification:
        scored = _scores(thumb, pages)
        result = _decide(scored, method)
        if result.outcome is IdentifyOutcome.IDENTIFIED or not scored:
            return result
        if result.outcome is IdentifyOutcome.UNIDENTIFIED and not black_and_white:
            return result
        winner = _align(gray, dpi, skew_degrees, forms, scored, black_and_white)
        return result if winner is None else _identified(winner, method)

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
            return match(qr_pages, Method.QR_CODE)
    all_pages = [p for f in forms for p in f.pages]
    return match(all_pages, Method.TEMPLATE)
