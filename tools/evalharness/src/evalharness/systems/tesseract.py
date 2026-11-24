"""Baseline: Tesseract OCR with template-based cropping (Phase 0 plan §4.6).

What it does, per document:

1. **Page identification:** blank pages are detected by low pixel variance; other pages are matched
   to the Form Definition's template pages by correlation of small thumbnails, so swapped pages and
   attachments are handled.
2. **No registration:** field regions are scaled from template millimetres by the page size. This is
   only accurate on well-aligned scans (``clean`` or ``none`` profiles); Phase 1 adds registration.
3. **Form drop-out:** the blank template is subtracted, so only ink is left in each crop.
4. **Reading:** Tesseract (subprocess, line mode, character whitelist per charset) for text and
   boxed fields; ink ratio for checkboxes, radio buttons, signatures and photos.
5. **Normalization:** a few baseline-only normalizers named in the Form Definition. Phase 2 replaces
   them with real plugins.
6. **Routing:** auto-accept when confidence >= 0.95. The confidence is Tesseract's own and
   uncalibrated, which the report's calibration section makes visible.

Tesseract runs locally with no network access, like everything else.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

from PIL import Image, ImageOps

from evalharness.imaging import PageView, field_crop, ink_ratio, match_pages, page_view
from evalharness.normalize import normalize
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import (
    Charset,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    FormDefinition,
    PresenceSpec,
    RadioGroupSpec,
)
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    ComponentRef,
    DocumentResult,
    FieldResult,
    FieldValue,
    RoutingDecision,
    StageRun,
    StateChange,
    ValueCandidate,
)

AUTO_ACCEPT = 0.95
TICK_RATIO = 0.04
PRESENCE_RATIO = 0.01
_WHITELIST = {
    Charset.DIGITS: "0123456789",
    Charset.LATIN_UPPER: "ABCDEFGHIJKLMNOPQRSTUVWXYZ ",
    Charset.LATIN_UPPER_DIGITS: "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ",
}


class TesseractMissingError(RuntimeError):
    pass


def tesseract_version() -> str:
    exe = shutil.which("tesseract")
    if exe is None:
        raise TesseractMissingError("tesseract is not installed (apt-get install tesseract-ocr)")
    out = subprocess.run([exe, "--version"], capture_output=True, text=True, check=True)  # noqa: S603
    return out.stdout.split()[1]


def ocr_line(image: Image.Image, whitelist: str | None) -> tuple[str, float]:
    """Read one line of text: (text, confidence 0-1)."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    args = ["tesseract", "stdin", "stdout", "--psm", "7", "-l", "eng"]
    if whitelist:
        args += ["-c", f"tessedit_char_whitelist={whitelist}", "-c", "preserve_interword_spaces=1"]
    out = subprocess.run(  # noqa: S603
        [*args, "tsv"],
        input=buffer.getvalue(),
        capture_output=True,
        check=True,
        timeout=60,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},  # parallelism comes from our thread pool
    )
    words, confidences = [], []
    for row in out.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) == 12 and cols[11].strip() and float(cols[10]) >= 0:
            words.append(cols[11].strip())
            confidences.append(float(cols[10]) / 100)
    if not words:
        return "", 0.0
    return " ".join(words), min(confidences)


def _confidence_from_ratio(ratio: float, threshold: float) -> float:
    """Distance from the decision threshold mapped to 0.5-1."""
    distance = abs(ratio - threshold) / max(threshold, 1e-9)
    return float(min(1.0, 0.5 + 0.5 * min(distance, 1.0)))


def read_field(field: FieldDef, view: PageView) -> tuple[FieldValue, FieldValue, float]:
    """(raw value, normalized value, confidence) for one field."""
    spec = field.spec
    if isinstance(spec, CheckboxSpec):
        ratio = ink_ratio(view, field.region)
        return ratio > TICK_RATIO, ratio > TICK_RATIO, _confidence_from_ratio(ratio, TICK_RATIO)
    if isinstance(spec, RadioGroupSpec):
        ratios = {o.value: ink_ratio(view, o.region) for o in spec.options}
        best = max(ratios, key=lambda v: ratios[v])
        if ratios[best] <= TICK_RATIO:
            return None, None, _confidence_from_ratio(ratios[best], TICK_RATIO)
        others = sorted(ratios.values())[-2] if len(ratios) > 1 else 0.0
        margin = (ratios[best] - others) / max(ratios[best], 1e-9)
        return best, best, float(min(1.0, 0.5 + 0.5 * margin))
    if isinstance(spec, PresenceSpec):
        ratio = ink_ratio(view, field.region, inset_mm=1.5)
        present = ratio > PRESENCE_RATIO
        return present, present, _confidence_from_ratio(ratio, PRESENCE_RATIO)
    if ink_ratio(view, field.region, inset_mm=0.8) < 0.002:
        return None, None, 0.97  # nothing written
    crop = ImageOps.autocontrast(field_crop(view, field.region, margin_mm=1.0).clean)
    whitelist = _WHITELIST.get(field.charset) if field.charset else None
    if isinstance(spec, DateSpec):
        whitelist = _WHITELIST[Charset.DIGITS]
    text, confidence = ocr_line(crop, whitelist)
    if field.charset is Charset.DIGITS or isinstance(spec, DateSpec):
        text = text.replace(" ", "")
    return text or None, normalize(field, text), confidence


def predict_document(
    form: FormDefinition,
    form_dir: Path,
    pages: Sequence[Image.Image],
    truth_like: DocumentResult,
    workers: int = 4,
) -> DocumentResult:
    """Run the baseline on one document's page images. ``truth_like`` supplies only IDs."""
    started = datetime.now(UTC)
    t0 = time.perf_counter()
    templates = {
        p.number: Image.open(form_dir / p.template.path)
        for p in form.pages
        if p.template is not None
    }
    matched = match_pages(pages, templates)
    views: dict[int, PageView] = {}
    for scan, number in zip(pages, matched, strict=True):
        if number is not None and number not in views:
            views[number] = page_view(scan, templates[number], form.page(number).size_mm.width)
    t1 = time.perf_counter()
    source = ComponentRef(name="baseline_tesseract", version=tesseract_version())

    def run(field: FieldDef) -> FieldResult:
        view = views.get(field.page)
        if view is None:
            return FieldResult(
                name=field.name,
                state=FieldState.NEEDS_REVIEW,
                routing=RoutingDecision(route="review", reasons=("page_missing",)),
            )
        value, normalized, confidence = read_field(field, view)
        auto = confidence >= AUTO_ACCEPT
        return FieldResult(
            name=field.name,
            state=FieldState.AUTO_ACCEPTED if auto else FieldState.NEEDS_REVIEW,
            confidence=confidence,
            candidates=(
                ValueCandidate(
                    value=value, normalized=normalized, confidence=confidence, source=source
                ),
            ),
            routing=RoutingDecision(route="auto_accept" if auto else "review"),
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        fields = tuple(pool.map(run, form.fields))
    t2 = time.perf_counter()
    stages = (
        StageRun(
            stage="page_match",
            component=source,
            started_at=started,
            finished_at=started + timedelta(seconds=t1 - t0),
        ),
        StageRun(
            stage="recognize",
            component=source,
            started_at=started + timedelta(seconds=t1 - t0),
            finished_at=started + timedelta(seconds=t2 - t0),
        ),
    )
    chain = [
        None,
        DocumentState.RECEIVED,
        DocumentState.PREPROCESSED,
        DocumentState.CLASSIFIED,
        DocumentState.EXTRACTED,
    ]
    return DocumentResult(
        schema_version=truth_like.schema_version,
        document_id=truth_like.document_id,
        tenant_id=truth_like.tenant_id,
        state=DocumentState.EXTRACTED,
        history=tuple(
            StateChange(from_state=a, to_state=b, at=started)
            for a, b in pairwise(chain)
            if b is not None
        ),
        fields=fields,
        stages=stages,
    )


def write_predictions(
    manifest_path: Path,
    form_dirs: dict[str, Path],
    forms: dict[str, FormDefinition],
    out: Path,
    limit: int | None = None,
) -> int:
    manifest = DatasetManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in manifest.items[:limit]:
        key = f"{item.form_id}@{item.form_version}"
        truth = DocumentResult.model_validate_json(
            (manifest_path.parent / item.ground_truth.path).read_text(encoding="utf-8")
        )
        pages = [Image.open(manifest_path.parent / p.path) for p in item.pages]
        result = predict_document(forms[key], form_dirs[key], pages, truth)
        (out / f"{item.item_id}.json").write_text(result.model_dump_json(indent=2), "utf-8")
        count += 1
    return count
