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
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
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
INK_DELTA = 60
"""Grey-level drop (vs the template) that counts as ink."""
TICK_RATIO = 0.04
MATCH_MIN, MATCH_MARGIN = 0.25, 0.08
"""Thumbnail correlation needed to accept a page match, and its lead over the next template."""
SEARCH_MM = 2.0
"""Local alignment search radius around each field (covers small shifts and skew)."""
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


@dataclass(frozen=True, slots=True)
class PageView:
    """A scanned page and its matched template, both as grey arrays of the same size."""

    scan: np.ndarray
    """Scan, paper brightness normalized to 255."""
    template: np.ndarray
    scale: float
    """Pixels per millimetre."""


@dataclass(frozen=True, slots=True)
class FieldCrop:
    """One field's region after local alignment and form drop-out."""

    ink: np.ndarray
    """Grey-level drop vs the aligned template (0 = no ink)."""
    clean: Image.Image
    """The crop with the printed form removed (white background, dark ink)."""
    inset_px: float
    """Pixels per millimetre, for insetting into the crop."""


def _thumb(image: Image.Image) -> np.ndarray:
    small = np.asarray(image.convert("L").resize((62, 88), Image.Resampling.BILINEAR), np.float64)
    return (small - small.mean()) / (small.std() + 1e-9)


def match_pages(
    scans: Sequence[Image.Image], templates: Mapping[int, Image.Image]
) -> list[int | None]:
    """Template page number per scan, or None for blank pages and unknown pages."""
    thumbs = {n: _thumb(t) for n, t in templates.items()}
    result: list[int | None] = []
    for scan in scans:
        grey = np.asarray(scan.convert("L"), dtype=np.float64)
        if grey.std() < 6:
            result.append(None)  # blank
            continue
        t = _thumb(scan)
        scores = sorted(((float((t * th).mean()), n) for n, th in thumbs.items()), reverse=True)
        best_score, best = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else 0.0
        clear = best_score >= MATCH_MIN and best_score - runner_up >= MATCH_MARGIN
        result.append(best if clear else None)
    return result


def page_view(scan: Image.Image, template: Image.Image, width_mm: float) -> PageView:
    grey = scan.convert("L")
    tmpl = template.convert("L").resize(grey.size, Image.Resampling.BILINEAR)
    s = np.asarray(grey, dtype=np.float32)
    # Normalize paper brightness so the drop-out compares like with like.
    paper = float(np.percentile(s, 90))
    s = np.clip(s * (255.0 / max(paper, 1.0)), 0, 255)
    return PageView(s, np.asarray(tmpl, dtype=np.float32), grey.width / width_mm)


def _box(scale: float, rect: Rect, margin_mm: float = 0.0) -> tuple[int, int, int, int]:
    return (
        round((rect.x - margin_mm) * scale),
        round((rect.y - margin_mm) * scale),
        round((rect.right + margin_mm) * scale),
        round((rect.bottom + margin_mm) * scale),
    )


def field_crop(view: PageView, rect: Rect, margin_mm: float = 1.0) -> FieldCrop:
    """Crop ``rect`` (plus margin) from the scan, shifted to where the template's printed lines
    actually are (search within SEARCH_MM), and subtract the template."""
    h, w = view.scan.shape
    left, top, right, bottom = _box(view.scale, rect, margin_mm)
    left, top = max(0, left), max(0, top)
    right, bottom = min(w, right), min(h, bottom)
    tmpl = view.template[top:bottom, left:right]
    lines = tmpl < 128  # printed box lines in the template
    radius = round(SEARCH_MM * view.scale)
    best, best_score = (0, 0), -1.0
    if lines.any():
        for step, candidates in ((3, range(-radius, radius + 1, 3)), (1, None)):
            if candidates is None:
                bx, by = best
                offsets = [
                    (bx + dx, by + dy) for dx in (-2, -1, 0, 1, 2) for dy in (-2, -1, 0, 1, 2)
                ]
            else:
                offsets = [(dx, dy) for dx in candidates for dy in candidates]
            for dx, dy in offsets:
                y0, x0 = top + dy, left + dx
                if y0 < 0 or x0 < 0 or y0 + tmpl.shape[0] > h or x0 + tmpl.shape[1] > w:
                    continue
                patch = view.scan[y0 : y0 + tmpl.shape[0], x0 : x0 + tmpl.shape[1]]
                score = float((255 - patch[lines]).mean())  # dark where the template is dark
                if score > best_score:
                    best, best_score = (dx, dy), score
            del step
    dx, dy = best
    patch = view.scan[top + dy : top + dy + tmpl.shape[0], left + dx : left + dx + tmpl.shape[1]]
    # Dilate the template's lines a little so slight blur and residual skew don't leave edges.
    padded = np.pad(tmpl, 1, mode="edge")
    dilated = np.minimum.reduce(
        [
            padded[1 + a : padded.shape[0] - 1 + a, 1 + b : padded.shape[1] - 1 + b]
            for a in (-1, 0, 1)
            for b in (-1, 0, 1)
        ]
    )
    ink = np.clip(dilated - patch, 0, 255).astype(np.uint8)
    return FieldCrop(ink, Image.fromarray(255 - ink, mode="L"), view.scale)


def ink_ratio(view: PageView, rect: Rect, inset_mm: float = 0.6) -> float:
    crop = field_crop(view, rect, margin_mm=0.0)
    k = round(inset_mm * crop.inset_px)
    region = crop.ink[k : crop.ink.shape[0] - k, k : crop.ink.shape[1] - k] if k > 0 else crop.ink
    return float((region > INK_DELTA).mean()) if region.size else 0.0


def _confidence_from_ratio(ratio: float, threshold: float) -> float:
    """Distance from the decision threshold mapped to 0.5-1."""
    distance = abs(ratio - threshold) / max(threshold, 1e-9)
    return float(min(1.0, 0.5 + 0.5 * min(distance, 1.0)))


def normalize(field: FieldDef, raw: str) -> str | None:
    """Baseline-only versions of the normalizers named in the Form Definition."""
    text = raw
    for plugin in field.normalizers:
        if plugin.name == "collapse_whitespace":
            text = " ".join(text.split())
        elif plugin.name == "uppercase":
            text = text.upper()
        elif plugin.name == "lowercase":
            text = text.lower()
        elif plugin.name in {"digits_only", "strip_spaces"}:
            text = (
                "".join(text.split())
                if plugin.name == "strip_spaces"
                else "".join(c for c in text if c.isdigit())
            )
    if isinstance(field.spec, DateSpec):
        digits = "".join(c for c in text if c.isdigit())
        if len(digits) != 8:
            return digits or None
        return f"{digits[4:]}-{digits[2:4]}-{digits[:2]}"
    if isinstance(field.spec, CharBoxesSpec) and field.charset is Charset.LATIN_UPPER:
        text = " ".join(text.split())
    return text or None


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
