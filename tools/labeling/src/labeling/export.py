"""Export labeling tasks: one aligned crop per field, assigned to annotators.

Double annotation: every task in the ``test`` split, and a random share of the others
(Phase 0 plan §4.7: at least 10%, 100% for the golden test split). For forms from our own
collection (``collected.json`` beside the scans) the first annotator checks each field against the
instruction sheet, and the second keys it blind.
"""

from __future__ import annotations

import hashlib
import io
import json
import random
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageDraw
from pydantic import TypeAdapter

from evalharness.imaging import PageView, field_crop, match_pages, page_view
from labeling.models import GUIDE_VERSION, Bundle, CollectedItem, Option, ScanItem, Task
from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.dataset import DatasetManifest, Split
from ocricr.core.schemas.formdef import FieldDef, FormDefinition, RadioGroupSpec
from ocricr.pipeline.cropping import picture_reach

CROP_MARGIN_MM = 3.0
"""Least context around the field, so writing just outside the box is visible."""


def task_region(f: FieldDef, fields: Sequence[FieldDef]) -> Rect:
    """The part of the template page an annotator sees for ``f``: as an operator does, with the
    space around the field where people write corrections."""
    reach = picture_reach(f, fields, CROP_MARGIN_MM)
    x, y = max(0.0, f.region.x - reach.left), max(0.0, f.region.y - reach.above)
    return Rect(
        x=x, y=y, width=f.region.right + reach.right - x, height=f.region.bottom + reach.below - y
    )


def task_picture(view: PageView, f: FieldDef, fields: Sequence[FieldDef]) -> Image.Image:
    """``task_region`` cut from the scan. The scan isn't straightened, so on a tilted page the
    crop's corners reach further than the region: they are left white, as they can hold the
    writing of another field."""
    seen = task_region(f, fields)
    crop = field_crop(view, seen, margin_mm=0.0, refine_on=f.region)
    corners = [
        view.to_px(x, y)
        for x, y in (
            (seen.x, seen.y),
            (seen.right, seen.y),
            (seen.right, seen.bottom),
            (seen.x, seen.bottom),
        )
    ]
    left, top = crop.origin
    dx, dy = crop.shift
    inside = Image.new("L", crop.scan.size, 0)
    ImageDraw.Draw(inside).polygon([(x + dx - left, y + dy - top) for x, y in corners], fill=255)
    return Image.composite(crop.scan, Image.new("L", crop.scan.size, 255), inside)


def scan_items(manifest_path: Path) -> list[ScanItem]:
    """Items of a dataset manifest (any ground truth is ignored) or of a ``scans.json`` list."""
    text = manifest_path.read_text(encoding="utf-8")
    if manifest_path.name == "scans.json":
        return list(TypeAdapter(list[ScanItem]).validate_json(text))
    manifest = DatasetManifest.model_validate_json(text)
    return [
        ScanItem(item_id=i.item_id, split=i.split, group_key=i.group_key, form_id=i.form_id,
                 form_version=i.form_version, pages=i.pages)
        for i in manifest.items
    ]  # fmt: skip


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def export_bundle(
    manifest_path: Path,
    forms: dict[str, tuple[FormDefinition, Path]],
    annotators: list[str],
    out: Path,
    *,
    double_rate: float = 0.1,
    seed: int = 0,
    provenance: str = "synthetic",
    bundle_id: str = "bundle",
) -> Bundle:
    if len(annotators) < 2:
        raise ValueError("double annotation needs at least two annotators")
    rng = random.Random(seed)  # noqa: S311 - task assignment, not security
    source = manifest_path.parent
    items = scan_items(manifest_path)
    masked_path = manifest_path.parent / "masked.json"
    masked: dict[str, list[str]] = (
        json.loads(masked_path.read_text("utf-8")) if masked_path.is_file() else {}
    )
    collected_path = manifest_path.parent / "collected.json"
    collected: dict[str, CollectedItem] = (
        TypeAdapter(dict[str, CollectedItem]).validate_json(collected_path.read_text("utf-8"))
        if collected_path.is_file()
        else {}
    )
    tasks: list[Task] = []
    turn = 0
    for item in items:
        key = f"{item.form_id}@{item.form_version}"
        form, form_dir = forms[key]
        templates = {
            p.number: Image.open(form_dir / p.template.path) for p in form.pages if p.template
        }
        scans = [Image.open(source / p.path) for p in item.pages]
        matched = match_pages(scans, templates)
        views = {}
        for scan, number in zip(scans, matched, strict=True):
            if number is not None and number not in views:
                views[number] = page_view(scan, templates[number], form.page(number))
        for f in form.fields:
            view = views.get(f.page)
            if view is None or f.name in masked.get(item.item_id, []):
                continue  # page missing from the scan, or masked: nothing to label
            crop = task_picture(view, f, form.fields)
            task_id = f"t{len(tasks):06d}"
            rel = f"crops/{task_id}.png"
            data = _png(crop)
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes(data)
            double = item.split is Split.TEST or rng.random() < double_rate
            first = annotators[turn % len(annotators)]
            second = annotators[(turn + 1) % len(annotators)]
            turn += 1
            options: tuple[Option, ...] = ()
            if isinstance(f.spec, RadioGroupSpec):
                options = tuple(Option(value=o.value, label=o.label.en) for o in f.spec.options)
            sheet = collected.get(item.item_id)
            tasks.append(Task(
                task_id=task_id, item_id=item.item_id, field=f.name, field_type=f.type.value,
                label=f.label.en, charset=f.charset.value if f.charset else None, options=options,
                crop=rel, crop_sha256=hashlib.sha256(data).hexdigest(),
                assigned_to=(first, second) if double else (first,),
                has_expected=sheet is not None and f.name in sheet.expected,
            ))  # fmt: skip
    bundle = Bundle(
        bundle_id=bundle_id,
        source_dataset=str(manifest_path.resolve()),
        provenance=provenance,  # type: ignore[arg-type]
        guide_version=GUIDE_VERSION,
        created_at=datetime.now(UTC),
        form_dirs={k: str(d.resolve()) for k, (_, d) in forms.items()},
        items=tuple(items),
        tasks=tuple(tasks),
        masked={k: tuple(v) for k, v in masked.items() if v},
        collected=collected,
    )
    (out / "bundle.json").write_text(bundle.model_dump_json(indent=2), encoding="utf-8")
    return bundle
