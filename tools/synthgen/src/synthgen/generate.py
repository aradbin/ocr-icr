"""Generate synthetic filled forms with ground truth and a dataset manifest."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ocricr.core.ids import DocumentId, EntityId, PageId, TenantId
from ocricr.core.schemas.common import SCHEMA_VERSION as SCHEMA_VERSION_WRITTEN
from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.dataset import (
    DatasetItem,
    DatasetManifest,
    DatasetProvenance,
    FileRef,
    Split,
)
from ocricr.core.schemas.formdef import Charset, CheckboxSpec, FieldDef
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    Alignment,
    Classification,
    DocumentResult,
    FieldLocation,
    FieldResult,
    FinalValue,
    ImageQuality,
    PageResult,
    Point,
    Quad,
    RuleActor,
    StateChange,
)
from synthgen.config import SynthConfig
from synthgen.edgecases import FieldPlan, plan_field
from synthgen.fill import Pen, write_field
from synthgen.geometry import Matrix, apply, rect_corners_mm, scale_matrix
from synthgen.pages import attachment, blank_back, stamp
from synthgen.scan import PROFILES, ScanProfile, choose_dpi, scan
from synthgen.template import FormBundle, page_dpi, png_bytes, render_page
from synthgen.values import (
    GENERATORS,
    Context,
    GenerationError,
    Value,
    default_generator,
    fits,
    is_presence,
)
from synthgen.writers import WriterStyle, assign_splits, make_writer

SCHEMA_VERSION = SCHEMA_VERSION_WRITTEN
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
TRUTH_ACTOR = RuleActor(rule="synthgen")
SYNTHETIC_TENANT = TenantId.parse("ten_" + "0" * 31 + "1")


@dataclass(slots=True)
class GeneratedPage:
    image: Image.Image
    role: str
    """'form_page', 'blank' or 'attachment' (as in PageResult)."""
    form_page: int | None
    dpi: int
    homography: Matrix | None
    """Template millimetres to this image's pixels (form pages only)."""
    skew_degrees: float = 0.0
    blur: float = 0.0
    encoded: bytes = b""
    """File bytes as delivered by the simulated scanner."""
    suffix: str = ".png"


@dataclass(slots=True)
class GeneratedItem:
    item_id: str
    writer: WriterStyle
    values: dict[str, Value]
    pages: list[GeneratedPage]
    meta: dict[str, Any] = field(default_factory=dict)


def _rng(seed: int, *stream: int) -> np.random.Generator:
    return np.random.default_rng(np.random.SeedSequence([seed, *stream]))


def _entity[T: EntityId](cls: type[T], rng: np.random.Generator, at: datetime) -> T:
    from ocricr.core.ids import uuid7

    return cls(uuid7(int(at.timestamp() * 1000), rng.bytes(10)))


def generate_values(
    fields: Iterable[FieldDef], config: SynthConfig, rng: np.random.Generator
) -> dict[str, Value]:
    values: dict[str, Value] = {}
    for f in fields:
        values[f.name] = _value_for(f, config, rng, values)
    return values


def _value_for(
    f: FieldDef, config: SynthConfig, rng: np.random.Generator, values: dict[str, Value]
) -> Value:
    if is_presence(f):
        present = rng.random() < (config.presence_rate if f.required else 0.5)
        return Value(bool(present), bool(present))
    setting = config.fields.get(f.name)
    empty_rate = config.default_empty_rate
    if setting is not None and setting.empty_rate is not None:
        empty_rate = setting.empty_rate
    # An unticked checkbox is an answer ("no"), not a blank: its generator decides True/False.
    if not f.required and not isinstance(f.spec, CheckboxSpec) and rng.random() < empty_rate:
        return Value(None, None)
    name = setting.generator if setting else default_generator(f)
    params = setting.params if setting else {}
    generator = GENERATORS.get(name)
    if generator is None:
        raise GenerationError(f"unknown generator {name!r} for field {f.name!r}")
    for _ in range(config.max_attempts):
        value = generator(Context(rng, f, config.reference_date, params, values))
        if f.charset is Charset.LATIN_UPPER and isinstance(value.written, str):
            value = Value(value.written.upper(), value.normalized, value.attributes)
        if fits(f, value):
            return value
    raise GenerationError(f"could not generate a value that fits field {f.name!r}")


def _as_written(value: Value, writer: WriterStyle, f: FieldDef) -> Value:
    """Free-text lines are written in the writer's own case; the normalized value is unchanged."""
    if (
        writer.case == "upper"
        and isinstance(value.written, str)
        and f.charset is Charset.LATIN_TEXT
        and "@" not in value.written  # e-mail addresses keep their case
    ):
        return Value(value.written.upper(), value.normalized, value.attributes)
    return value


def _scan(
    image: Image.Image,
    dpi: int,
    profile: ScanProfile,
    rng: np.random.Generator,
    role: str,
    form_page: int | None,
    meta: list[dict[str, Any]],
    scan_dpi: int,
) -> GeneratedPage:
    result = scan(image, dpi, profile, rng, scan_dpi)
    homography = result.matrix @ scale_matrix(dpi) if role == "form_page" else None
    meta.append({"role": role, "form_page": form_page, "scan": result.params})
    return GeneratedPage(
        result.image,
        role,
        form_page,
        result.dpi,
        homography,
        result.skew_degrees,
        result.blur,
        result.encoded,
        result.suffix,
    )


def generate_item(
    bundle: FormBundle,
    config: SynthConfig,
    index: int,
    seed: int,
    writer: WriterStyle,
    profile: ScanProfile = PROFILES["none"],
) -> GeneratedItem:
    rng = _rng(seed, index)
    edge_rng = _rng(seed, index, 2)
    scan_rng = _rng(seed, index, 3)
    rates = config.edge_cases
    raw = generate_values(bundle.form.fields, config, rng)
    plans: dict[str, FieldPlan] = {
        f.name: plan_field(f, _as_written(raw[f.name], writer, f), rates, edge_rng)
        for f in bundle.form.fields
    }
    form_images: dict[int, Image.Image] = {}
    stamps: list[dict[str, Any]] = []
    for page in bundle.form.pages:
        image = render_page(bundle, page.number)
        dpi = page_dpi(page)
        pen = Pen(image, dpi, writer, rng)
        on_page = [f for f in bundle.form.fields if f.page == page.number]
        for f in on_page:
            write_field(pen, f, plans[f.name])
        if on_page and edge_rng.random() < rates.stamp:
            target = on_page[int(edge_rng.integers(len(on_page)))].region
            centre = (target.x + target.width / 2, target.y + target.height / 2)
            lines = (_issuer(bundle), _stamp_label(raw), "RECEIVED")
            box = stamp(image, dpi, centre, lines, edge_rng)
            over = [f.name for f in on_page if _overlaps(box, f.region)]
            stamps.append({"page": page.number, "over_fields": over})
        form_images[page.number] = image

    document_cases: list[str] = []
    order = [p.number for p in bundle.form.pages]
    if len(order) > 1 and edge_rng.random() < rates.missing_page:
        order = order[:-1]
        document_cases.append("missing_page")
    if len(order) > 1 and edge_rng.random() < rates.page_order_swapped:
        order = order[::-1]
        document_cases.append("page_order_swapped")
    duplex = edge_rng.random() < rates.blank_back
    with_attachment = edge_rng.random() < rates.attachment
    if duplex:
        document_cases.append("blank_back")
    if with_attachment:
        document_cases.append("attachment")

    scan_dpi = choose_dpi(profile, scan_rng)
    page_meta: list[dict[str, Any]] = []
    pages: list[GeneratedPage] = []
    for number in order:
        image, dpi = form_images[number], page_dpi(bundle.form.page(number))
        pages.append(_scan(image, dpi, profile, scan_rng, "form_page", number, page_meta, scan_dpi))
        if duplex:
            back = blank_back(image, edge_rng)
            pages.append(_scan(back, dpi, profile, scan_rng, "blank", None, page_meta, scan_dpi))
    if with_attachment:
        first = bundle.form.pages[0]
        dpi = page_dpi(first)
        sheet = attachment(form_images[first.number].size, dpi, edge_rng)
        pages.append(_scan(sheet, dpi, profile, scan_rng, "attachment", None, page_meta, scan_dpi))

    present = set(order)
    values = {
        f.name: plans[f.name].value if f.page in present else Value(None, None)
        for f in bundle.form.fields
    }
    meta: dict[str, Any] = {
        "writer": writer.as_dict(),
        "empty_fields": sorted(n for n, v in values.items() if v.is_empty or v.written is False),
        "field_edge_cases": {n: p.tags for n, p in plans.items() if p.tags},
        "document_edge_cases": document_cases,
        "stamps": stamps,
        "pages": page_meta,
    }
    return GeneratedItem(f"s{index:06d}", writer, values, pages, meta)


def _issuer(bundle: FormBundle) -> str:
    """Stamp heading: the first identification title (e.g. the bank name)."""
    titles = bundle.form.identification.title_text
    return titles[0][:18] if titles else "RECEIVED"


def _stamp_label(values: dict[str, Value]) -> str:
    """Stamp middle line: the first short single-word value (e.g. a branch), or a generic label."""
    for value in values.values():
        if isinstance(value.written, str) and value.written.isalpha() and len(value.written) <= 14:
            return value.written.upper()
    return "BRANCH"


def _overlaps(a: Rect, b: Rect) -> bool:
    return a.x < b.right and b.x < a.right and a.y < b.bottom and b.y < a.bottom


def _quad(f: FieldDef, homography: Matrix) -> Quad:
    corners = apply(homography, rect_corners_mm(f.region))
    return Quad(points=tuple(Point(x=max(0.0, x), y=max(0.0, y)) for x, y in corners))  # type: ignore[arg-type]


def build_truth(
    bundle: FormBundle,
    item: GeneratedItem,
    index: int,
    seed: int,
    page_files: list[tuple[str, str]],
) -> DocumentResult:
    """Ground truth in the canonical result schema: every field final, produced by ``synthgen``."""
    rng = _rng(seed, index, 1)
    at = EPOCH + timedelta(minutes=index)
    form = bundle.form
    pages: list[PageResult] = []
    page_ids: dict[int, PageId] = {}
    for position, (page, (key, digest)) in enumerate(zip(item.pages, page_files, strict=True)):
        page_id = _entity(PageId, rng, at)
        alignment = None
        if page.form_page is not None and page.homography is not None:
            page_ids[page.form_page] = page_id
            h = page.homography / page.homography[2, 2]
            matrix = tuple(float(v) for v in h.ravel())
            alignment = Alignment(quality=1.0, homography=matrix)  # type: ignore[arg-type]
        pages.append(
            PageResult(
                page_id=page_id,
                source_index=position,
                role=page.role,  # type: ignore[arg-type]
                form_page=page.form_page,
                image_key=key,
                image_sha256=digest,
                width_px=page.image.width,
                height_px=page.image.height,
                quality=ImageQuality(
                    dpi_x=page.dpi,
                    dpi_y=page.dpi,
                    skew_degrees=page.skew_degrees,
                    blur_score=page.blur,
                    is_blank=page.role == "blank",
                ),
                alignment=alignment,
            )
        )
    by_page = {p.form_page: p for p in item.pages if p.form_page is not None}
    fields = []
    for f in form.fields:
        value = item.values[f.name]
        source = by_page.get(f.page)
        location = None
        if source is not None and source.homography is not None:
            location = FieldLocation(page_id=page_ids[f.page], quad=_quad(f, source.homography))
        fields.append(
            FieldResult(
                name=f.name,
                state=FieldState.FINAL,
                location=location,
                final=FinalValue(
                    value=value.written, normalized=value.normalized, produced_by=TRUTH_ACTOR, at=at
                ),
            )
        )
    chain = [
        None,
        DocumentState.RECEIVED,
        DocumentState.PREPROCESSED,
        DocumentState.CLASSIFIED,
        DocumentState.EXTRACTED,
        DocumentState.VERIFIED,
    ]
    history = tuple(
        StateChange(from_state=a, to_state=b, at=at, actor=TRUTH_ACTOR)
        for a, b in pairwise(chain)
        if b is not None
    )
    return DocumentResult(
        schema_version=SCHEMA_VERSION,
        document_id=_entity(DocumentId, rng, at),
        tenant_id=SYNTHETIC_TENANT,
        state=DocumentState.VERIFIED,
        history=history,
        classification=Classification(
            form_id=form.form_id, form_version=form.version, confidence=1.0, method="human"
        ),
        pages=tuple(pages),
        fields=tuple(fields),
    )


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def generate_dataset(
    bundle: FormBundle,
    config: SynthConfig,
    *,
    count: int,
    seed: int,
    writer_count: int,
    out: Path,
    command: str,
    dataset_id: str = "synthetic",
    profile: ScanProfile = PROFILES["none"],
) -> DatasetManifest:
    splits = assign_splits(writer_count)
    writers = [make_writer(i, seed) for i in range(writer_count)]
    items: list[DatasetItem] = []
    for index in range(count):
        writer = writers[index % writer_count]
        generated = generate_item(bundle, config, index, seed, writer, profile)
        base = Path("items") / generated.item_id
        page_refs: list[FileRef] = []
        page_files: list[tuple[str, str]] = []
        for number, page in enumerate(generated.pages, start=1):
            rel = (base / f"page-{number}{page.suffix}").as_posix()
            digest = _write(out / rel, page.encoded or png_bytes(page.image, page.dpi))
            page_refs.append(FileRef(path=rel, sha256=digest))
            page_files.append((rel, digest))
        truth = build_truth(bundle, generated, index, seed, page_files)
        truth_rel = (base / "truth.json").as_posix()
        truth_digest = _write(out / truth_rel, truth.model_dump_json(indent=2).encode("utf-8"))
        meta = json.dumps(generated.meta, indent=2, sort_keys=True).encode("utf-8")
        _write(out / base / "meta.json", meta)
        items.append(
            DatasetItem(
                item_id=generated.item_id,
                split=Split(splits[index % writer_count]),
                group_key=writer.writer_id,
                form_id=bundle.form.form_id,
                form_version=bundle.form.version,
                pages=tuple(page_refs),
                ground_truth=FileRef(path=truth_rel, sha256=truth_digest),
            )
        )
    manifest = DatasetManifest(
        schema_version=SCHEMA_VERSION,
        dataset_id=dataset_id,
        version="0.1.0",
        provenance=DatasetProvenance.SYNTHETIC,
        description=f"Synthetic {bundle.form.key}: {count} items, {writer_count} writers",
        created_at=EPOCH,
        generator=command,
        items=tuple(items),
    )
    _write(out / "manifest.json", manifest.model_dump_json(indent=2).encode("utf-8"))
    return manifest
