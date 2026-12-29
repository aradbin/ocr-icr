"""Pseudonymize real scans for labeling."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

from PIL import Image, ImageSequence
from pydantic import Field, TypeAdapter

from evalharness.imaging import field_crop, match_pages, page_view
from labeling.models import CollectedItem, ScanItem
from ocricr.core.schemas.common import StrictModel
from ocricr.core.schemas.dataset import FileRef, Split
from ocricr.core.schemas.formdef import FieldType, FormDefinition

MAX_PIXELS = 120_000_000
"""Refuse images larger than this (decompression-bomb guard; A3 at 600 DPI is ~70 M pixels)."""
MASK_GREY = 128
SPLIT_SHARES = ((Split.TRAIN, 0.6), (Split.DEV, 0.1), (Split.CALIBRATION, 0.1), (Split.TEST, 0.2))


class IntakeDocument(StrictModel):
    """One real document as delivered by the bank (this list stays inside the environment)."""

    bank_ref: Annotated[str, Field(min_length=1, max_length=200)]
    branch: Annotated[str, Field(min_length=1, max_length=200)]
    form_id: str
    form_version: str
    files: Annotated[tuple[str, ...], Field(min_length=1)]
    collected: CollectedItem | None = None
    """Set by ``anonymize pair`` for a form of our own collection. Its ``bank_ref`` is the sheet ID
    and its ``branch`` the writer ID. Both are already opaque, so they are kept: the writer must
    stay in one split over every session and run."""


class UnsupportedFileError(ValueError):
    pass


def load_pages(path: Path) -> list[Image.Image]:
    """Decode an image file (multi-page TIFF included) into grey pages. PDFs are refused until the
    Phase 1 decoder exists (ADR pending: safe rasterizer)."""
    if path.suffix.lower() == ".pdf":
        raise UnsupportedFileError("PDF input needs the Phase 1 decoder; export pages as images")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with Image.open(path) as image:
        return [frame.convert("L").copy() for frame in ImageSequence.Iterator(image)]


def clean_png(image: Image.Image, dpi: int) -> bytes:
    """Re-encode pixels only: no EXIF, XMP, ICC, text chunks or file names survive."""
    pixels = Image.frombytes(image.mode, image.size, image.tobytes())
    buffer = io.BytesIO()
    pixels.save(buffer, format="PNG", dpi=(dpi, dpi), compress_level=1)  # fast: noise won't shrink
    return buffer.getvalue()


def _page_dpi(page: Image.Image, default: int) -> int:
    """The file's own resolution if it states a plausible one."""
    stated = page.info.get("dpi", (default,))[0]
    return round(stated) if 100 <= stated <= 1200 else default


def _split_for(group: str) -> Split:
    bucket = int(hashlib.sha256(group.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    total = 0.0
    for split, share in SPLIT_SHARES:
        total += share
        if bucket <= total:
            return split
    return Split.TEST


def mask_presence_fields(
    pages: list[Image.Image], form: FormDefinition, templates: Mapping[int, Image.Image]
) -> tuple[list[Image.Image], list[str]]:
    """Grey out photo and signature regions (with 1 mm margin) on matched pages."""
    matched = match_pages(pages, templates)
    masked: list[str] = []
    out = [p.copy() for p in pages]
    for page, number in zip(out, matched, strict=True):
        if number is None:
            continue
        view = page_view(page, templates[number], form.page(number))
        for f in form.fields:
            if f.page != number or f.type not in {FieldType.PHOTO, FieldType.SIGNATURE}:
                continue
            crop = field_crop(view, f.region, margin_mm=1.0)
            x, y = crop.origin
            h, w = crop.ink.shape
            page.paste(MASK_GREY, (x, y, x + w, y + h))
            masked.append(f.name)
    return out, masked


def pseudonymize(
    intake_path: Path,
    forms: dict[str, tuple[FormDefinition, Path]],
    out: Path,
    mapping_out: Path,
    *,
    mask: bool = True,
    dpi: int = 300,
) -> list[ScanItem]:
    documents = TypeAdapter(list[IntakeDocument]).validate_json(intake_path.read_text("utf-8"))
    key = secrets.token_bytes(32)
    """Per-run secret: group keys can't be recomputed from branch names without the mapping."""
    items: list[ScanItem] = []
    masked_by_item: dict[str, list[str]] = {}
    collected: dict[str, CollectedItem] = {}
    mapping: dict[str, dict[str, str]] = {"documents": {}, "groups": {}}
    for index, doc in enumerate(documents):
        form, form_dir = forms[f"{doc.form_id}@{doc.form_version}"]
        pages: list[Image.Image] = []
        for name in doc.files:
            pages.extend(load_pages(intake_path.parent / name))
        masked: list[str] = []
        if mask:
            templates = {
                p.number: Image.open(form_dir / p.template.path) for p in form.pages if p.template
            }
            pages, masked = mask_presence_fields(pages, form, templates)
        if doc.collected is not None:
            item_id, group = doc.bank_ref, doc.branch
            collected[item_id] = doc.collected
        else:
            item_id = f"r{index:06d}"
            group = "g" + hmac.new(key, doc.branch.encode(), hashlib.sha256).hexdigest()[:12]
            mapping["documents"][doc.bank_ref] = item_id
            mapping["groups"][doc.branch] = group
        refs = []
        for number, page in enumerate(pages, start=1):
            rel = f"items/{item_id}/page-{number}.png"
            data = clean_png(page, _page_dpi(page, dpi))
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes(data)
            refs.append(FileRef(path=rel, sha256=hashlib.sha256(data).hexdigest()))
        items.append(
            ScanItem(
                item_id=item_id,
                split=_split_for(group),
                group_key=group,
                form_id=doc.form_id,
                form_version=doc.form_version,
                pages=tuple(refs),
            )
        )
        masked_by_item[item_id] = masked
    adapter = TypeAdapter(list[ScanItem])
    (out / "scans.json").write_bytes(adapter.dump_json(items, indent=2))
    (out / "masked.json").write_text(json.dumps(masked_by_item, indent=2), "utf-8")
    if collected:
        collected_adapter = TypeAdapter(dict[str, CollectedItem])
        (out / "collected.json").write_bytes(collected_adapter.dump_json(collected, indent=2))
    mapping_out.parent.mkdir(parents=True, exist_ok=True)
    mapping_out.write_text(json.dumps(mapping, indent=2, ensure_ascii=False), "utf-8")
    return items
