"""Pipeline stage benchmarks (Phase 1 plan §5.15, step 19b).

One benchmark per stage, timing the stage's own computation exactly as its job handler calls it
(``ingestion/intake.py``, ``pipeline/stages.py``, ``pipeline/fields.py``), on synthetic scans of
the demo AOF from ``synthgen``. The database, the object store and envelope encryption are left
out: they are I/O whose cost depends on the installation, and CI has no database here. The PNG
encodings the stages store are included: they are part of each stage's work.

``machine_time`` runs every stage on every page of one AOF in order: the machine time per AOF that
the plan budgets (p95 at most 30 s on the reference hardware, §10). Numbers from cloud sessions
and shared CI runners are indicative only (CLAUDE.md).
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image

from ocricr.core.schemas.formdef import FieldDef, PageDef
from ocricr.ingestion.decoding import DecodedPage, decode
from ocricr.ingestion.limits import DEFAULT_LIMITS
from ocricr.ingestion.sniff import FileKind
from ocricr.pipeline.catalog import CatalogForm, TemplatePage
from ocricr.pipeline.cropping import CROP_DPI, crop_field, picture_reach
from ocricr.pipeline.fields import _PRESENCE  # the crop stage's own rule for crop resolution
from ocricr.pipeline.identify import IdentifyOutcome, identify
from ocricr.pipeline.quality import DEFAULT_THRESHOLDS, QaOutcome, assess, normalize
from ocricr.pipeline.registration import Matrix, register
from ocricr.recognition.api import FieldImage, Recognizers

DPI = 300.0
Gray = NDArray[np.uint8]


class StageError(RuntimeError):
    """A synthetic benchmark page did not pass a stage: the benchmark would time the wrong path."""


@dataclass(frozen=True, slots=True)
class Page:
    """A page as the crop stage sees it, after every earlier stage."""

    original: Gray
    normalized: Gray
    template: TemplatePage
    fields: tuple[FieldDef, ...]
    mm_to_px: Matrix


def upload_bytes(scans: Sequence[Path]) -> bytes:
    """The AOF's pages as one multi-page TIFF, as a scanner or the upload screen sends it."""
    pages = [Image.open(p).convert("L") for p in scans]
    out = io.BytesIO()
    pages[0].save(
        out, format="TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw",
        dpi=(DPI, DPI),
    )  # fmt: skip
    return out.getvalue()


def decode_all(data: bytes) -> list[DecodedPage]:
    """The decode stage, in process (the sandbox's process start is not part of it)."""
    return list(decode(data, FileKind.TIFF, DEFAULT_LIMITS))


def gray_of(page: DecodedPage) -> Gray:
    with Image.open(io.BytesIO(page.png), formats=["PNG"]) as image:
        return np.asarray(image.convert("L"), dtype=np.uint8)


def qa(page: DecodedPage) -> float:
    """The QA stage; returns the skew it measured."""
    result = assess(gray_of(page), page.dpi_x, page.source_bits, DEFAULT_THRESHOLDS)
    if result.outcome is not QaOutcome.CHECKED:
        raise StageError(f"QA: {result.outcome}")
    return result.skew_degrees


def preprocess(gray: Gray, dpi: float) -> tuple[Gray, bytes]:
    """The preprocessing stage: the normalized page and the PNG it stores."""
    flat = normalize(gray, dpi)
    out = io.BytesIO()
    Image.fromarray(flat, "L").save(out, format="PNG", compress_level=3)
    return flat, out.getvalue()


def identify_page(
    normalized: Gray, skew: float, form: CatalogForm
) -> tuple[TemplatePage, PageDef, tuple[FieldDef, ...]]:
    result = identify(normalized, DPI, skew, [form])
    if result.outcome is not IdentifyOutcome.IDENTIFIED:
        raise StageError(f"identify: {result.outcome}")
    number = result.form_page
    template = next(t for t in form.pages if t.page == number)
    page_def = next(p for p in form.definition.pages if p.number == number)
    fields = tuple(f for f in form.definition.fields if f.page == number)
    return template, page_def, fields


def register_page(
    normalized: Gray, skew: float, template: TemplatePage, page_def: PageDef
) -> Matrix:
    result = register(normalized, DPI, skew, template.image, template.dpi, page_def)
    if not result.accepted:
        raise StageError("registration not accepted")
    return result.homography


def crop_page(page: Page, recognizers: Recognizers) -> int:
    """The crop stage for one page: every field cropped, encoded as stored, and read by its
    recognizer if it has one. Returns the bytes it would store."""
    original = Image.fromarray(page.original, "L")
    stored = 0
    for field in page.fields:
        dpi = max(CROP_DPI, round(DPI)) if field.type in _PRESENCE else CROP_DPI
        crop = crop_field(
            original, page.normalized, page.template.image, page.template.dpi,
            page.mm_to_px, field.region, dpi, reach=picture_reach(field, page.fields),
        )  # fmt: skip
        out = io.BytesIO()
        crop.image.save(out, format="PNG", compress_level=3)
        stored += len(out.getvalue())
        recognizer = recognizers.for_field(field)
        if recognizer is not None:
            recognizer.recognize(
                FieldImage(field, crop.gray, crop.template, crop.dpi, crop.margin_mm)
            )
    return stored


def through_registration(decoded: DecodedPage, form: CatalogForm) -> tuple[float, Page, PageDef]:
    """Every stage before cropping, for one page: its skew, the page and its definition."""
    gray = gray_of(decoded)
    skew = qa(decoded)
    normalized, _ = preprocess(gray, decoded.dpi_x or DPI)
    template, page_def, fields = identify_page(normalized, skew, form)
    mm_to_px = register_page(normalized, skew, template, page_def)
    return skew, Page(gray, normalized, template, fields, mm_to_px), page_def


def machine_time(data: bytes, form: CatalogForm, recognizers: Recognizers) -> int:
    """Decode → QA → preprocess → identify → register → crop for every page of one AOF;
    returns how many fields were cropped."""
    fields = 0
    for decoded in decode_all(data):
        _, page, _ = through_registration(decoded, form)
        crop_page(page, recognizers)
        fields += len(page.fields)
    return fields
