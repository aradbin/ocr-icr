"""Page matching, local alignment and form drop-out for template-based forms.

Shared by the OCR baseline and the labeling crop exporter. Phase 1's registration stage will replace
this with proper page registration; until then it handles well-aligned scans (small shift and skew).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from ocricr.core.schemas.common import Rect

INK_DELTA = 60
"""Grey-level drop (vs the template) that counts as ink."""
MATCH_MIN, MATCH_MARGIN = 0.25, 0.08
"""Thumbnail correlation needed to accept a page match, and its lead over the next template."""
SEARCH_MM = 2.0
"""Local alignment search radius around each field (covers small shifts and skew)."""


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
    scan: Image.Image
    """The aligned crop as scanned (what a human labeler sees)."""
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
    scan_crop = Image.fromarray(np.clip(patch, 0, 255).astype(np.uint8), mode="L")
    return FieldCrop(ink, Image.fromarray(255 - ink, mode="L"), scan_crop, view.scale)


def ink_ratio(view: PageView, rect: Rect, inset_mm: float = 0.6) -> float:
    crop = field_crop(view, rect, margin_mm=0.0)
    k = round(inset_mm * crop.inset_px)
    region = crop.ink[k : crop.ink.shape[0] - k, k : crop.ink.shape[1] - k] if k > 0 else crop.ink
    return float((region > INK_DELTA).mean()) if region.size else 0.0
