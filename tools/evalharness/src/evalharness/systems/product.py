"""The product's own recognizers on whole scans (demo plan item 2; ADR 0045).

Pages are matched to the template as in the baseline, then registered, cropped and read with the
code the worker runs. Nothing is auto-accepted. The ``recognize`` stage's time is the cost of
reading alone; registration and cropping have their own stage.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

from evalharness.imaging import match_pages
from evalharness.systems.common import extracted_result, write_all
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.lifecycle import FieldState
from ocricr.core.schemas.result import (
    ComponentRef,
    DocumentResult,
    FieldResult,
    FieldValue,
    RoutingDecision,
    StageRun,
    ValueCandidate,
)
from ocricr.ml.api import TrustedKeys, load_model
from ocricr.pipeline.cropping import crop_field
from ocricr.pipeline.quality import assess
from ocricr.pipeline.quality import normalize as normalize_page
from ocricr.pipeline.registration import register
from ocricr.recognition.api import FieldImage, PpOcrReader, Recognizers, default_recognizers
from ocricr.validation.api import KeyingError, normalize, prepare

HARNESS = ComponentRef(name="evalharness.product", version="1.0.0")
DEFAULT_DPI = 300


def load_reader(models: Path, reference: str, trusted: Sequence[Path], threads: int) -> PpOcrReader:
    model = load_model(models, reference, TrustedKeys.from_files(trusted))
    return PpOcrReader.load(model, threads)


def load(models: Path, reference: str, trusted: Sequence[Path], threads: int) -> Recognizers:
    return default_recognizers(load_reader(models, reference, trusted, threads))


def _dpi(image: Image.Image) -> int:
    value = image.info.get("dpi")
    return round(float(value[0])) if value else DEFAULT_DPI


def field_crops(
    form: FormDefinition, form_dir: Path, pages: Sequence[Image.Image]
) -> dict[str, FieldImage]:
    """Every field's crop, as the worker's registration and crop stages make them."""
    templates = {
        p.number: Image.open(form_dir / p.template.path)
        for p in form.pages
        if p.template is not None
    }
    crops: dict[str, FieldImage] = {}
    for scan, number in zip(pages, match_pages(pages, templates), strict=True):
        if number is None:
            continue
        page = form.page(number)
        template_dpi = page.template.dpi if page.template is not None else DEFAULT_DPI
        template = normalize_page(np.asarray(templates[number].convert("L")), template_dpi)
        gray, dpi = np.asarray(scan.convert("L")), _dpi(scan)
        clean = normalize_page(gray, dpi)
        aligned = register(
            clean, dpi, assess(gray, dpi, 8).skew_degrees, template, float(template_dpi), page
        )
        for field in form.fields:
            if field.page == number and field.name not in crops:
                c = crop_field(
                    scan.convert("L"),
                    clean,
                    template,
                    float(template_dpi),
                    aligned.homography,
                    field.region,
                )
                crops[field.name] = FieldImage(field, c.gray, c.template, c.dpi, c.margin_mm)
    return crops


def predict_document(
    form: FormDefinition,
    form_dir: Path,
    pages: Sequence[Image.Image],
    truth_like: DocumentResult,
    recognizers: Recognizers,
) -> DocumentResult:
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    crops = field_crops(form, form_dir, pages)
    seconds = time.perf_counter() - t0
    return read_document(form, crops, truth_like, recognizers, started, seconds)


def read_document(
    form: FormDefinition,
    crops: Mapping[str, FieldImage],
    truth_like: DocumentResult,
    recognizers: Recognizers,
    started: datetime,
    crop_seconds: float,
) -> DocumentResult:
    t1 = time.perf_counter()
    fields = []
    for field in form.fields:
        crop, recognizer = crops.get(field.name), recognizers.for_field(field)
        candidates: tuple[ValueCandidate, ...] = ()
        if crop is not None and recognizer is not None:
            read = recognizer.recognize(crop)
            candidates = tuple(
                ValueCandidate(
                    value=c.value,
                    normalized=_normalized(form, field.name, c.value),
                    confidence=c.confidence,
                    source=read.component,
                )
                for c in read.candidates
            )
        fields.append(
            FieldResult(
                name=field.name,
                state=FieldState.NEEDS_REVIEW,
                confidence=candidates[0].confidence if candidates else None,
                candidates=candidates,
                routing=RoutingDecision(
                    route="review", reasons=() if crop is not None else ("page_missing",)
                ),
            )
        )
    t2 = time.perf_counter()
    split = started + timedelta(seconds=crop_seconds)
    stages = (
        StageRun(
            stage="register_and_crop", component=HARNESS, started_at=started, finished_at=split
        ),
        StageRun(
            stage="recognize",
            component=HARNESS,
            started_at=split,
            finished_at=split + timedelta(seconds=t2 - t1),
        ),
    )
    return extracted_result(truth_like, tuple(fields), stages, started)


def _normalized(form: FormDefinition, name: str, value: FieldValue) -> FieldValue:
    """As the product would normalize it; a value it would refuse stays as read."""
    if value is None:
        return None
    field = form.field(name)
    try:
        return normalize(field, prepare(field, value).base)
    except KeyingError:
        return value


def write_predictions(
    manifest_path: Path,
    form_dirs: dict[str, Path],
    forms: dict[str, FormDefinition],
    out: Path,
    recognizers: Recognizers,
    limit: int | None = None,
) -> int:
    return write_all(
        manifest_path,
        out,
        lambda key, pages, truth: predict_document(
            forms[key], form_dirs[key], pages, truth, recognizers
        ),
        limit,
    )
