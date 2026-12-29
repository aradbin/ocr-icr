"""Synthetic identity cards on scanned pages, with ground truth (docs/plans/nid-cards.md).

A card is described by its Form Definition (one card-sized page per side), ``synth.yaml`` (values)
and ``card.yaml`` (printed labels, tone, barcode). Both sides are placed on one A4 page, as a
photocopy or a flatbed scan would show them, at a random place, angle and enlargement.

**These cards must never pass for real ones.** The heading, the SPECIMEN marks and the empty
photo box are drawn by this module and no setting turns them off. Pages are grey, there is no
emblem or face, and labels naming the state or the document are refused.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

import numpy as np
import yaml
import zxingcpp
from PIL import Image, ImageDraw, ImageFilter
from pydantic import Field, model_validator

from ocricr.core.schemas.common import Millimetres, NfcText, Rect, StrictModel
from ocricr.core.schemas.dataset import (
    DatasetItem,
    DatasetManifest,
    DatasetProvenance,
    FileRef,
    Split,
)
from ocricr.core.schemas.formdef import (
    DateSpec,
    FieldDef,
    FormDefinition,
    PresenceSpec,
    load_form_definition,
)
from synthgen import fonts
from synthgen.config import SynthConfig, load_config
from synthgen.generate import (
    EPOCH,
    SCHEMA_VERSION,
    GeneratedItem,
    GeneratedPage,
    build_truth,
    generate_values,
)
from synthgen.geometry import Matrix, mm_to_px, pt_to_px, rect_px, scale_matrix
from synthgen.layout import Layout
from synthgen.scan import PROFILES, ScanProfile, scan
from synthgen.template import FormBundle, sha256
from synthgen.values import Value
from synthgen.writers import assign_splits, make_writer

PAGE_DPI: Final = 300
CARD_DPI: Final = 600
"""Cards are drawn finer than the page, so turning them doesn't blur the print."""
A4_MM: Final = (210.0, 297.0)
ID1_WIDTH_MM: Final = 85.6
ID1_HEIGHT_MM: Final = 54.0
HEADING: Final = "SPECIMEN - SYNTHETIC TEST CARD - NOT A DOCUMENT"
MARK: Final = "SPECIMEN"
MARK_GREY: Final = 40
"""How much darker than the card the SPECIMEN pattern is. A photocopy can wash it out, so the
photo box carries a black SPECIMEN too."""
_FORBIDDEN: Final = re.compile(
    r"government|republic|bangladesh|national id|গণপ্রজাতন্ত্রী|বাংলাদেশ|সরকার|জাতীয়|জাতীয়", re.IGNORECASE
)
_FILLER: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


class Label(StrictModel):
    side: Annotated[int, Field(ge=1, le=2)]
    x: Millimetres
    y: Millimetres
    text: Annotated[NfcText, Field(min_length=1, max_length=30)]
    size_pt: Annotated[float, Field(gt=3, le=9)]

    @model_validator(mode="after")
    def _not_official(self) -> Self:
        if _FORBIDDEN.search(self.text):
            raise ValueError("a synthetic card may not name the state or the document")
        return self


class BarcodeLook(StrictModel):
    side: Annotated[int, Field(ge=1, le=2)]
    region: Rect
    content: Annotated[str, Field(min_length=1, max_length=500)]
    """Text with ``{name}``, ``{number}``, ``{old_number}``, ``{birth_text}``,
    ``{birth_compact}`` and ``{filler}``, random characters where a real card holds binary data."""
    filler_lengths: Annotated[
        tuple[Annotated[int, Field(ge=0, le=800)], ...], Field(min_length=1)
    ] = (0,)


class CardLook(StrictModel):
    paper: Annotated[int, Field(ge=150, le=255)]
    text_size_pt: Annotated[float, Field(gt=4, le=12)]
    number_groups: tuple[Annotated[int, Field(ge=1, le=17)], ...] = ()
    """Digits printed in groups, e.g. 3 3 4; empty: without spaces."""
    labels: tuple[Label, ...]
    barcode: BarcodeLook


@dataclass(frozen=True, slots=True)
class CardBundle:
    form: FormDefinition
    config: SynthConfig
    look: CardLook


def load_card(root: Path) -> CardBundle:
    look = CardLook.model_validate(yaml.safe_load((root / "card.yaml").read_text("utf-8")))
    return CardBundle(
        load_form_definition(root / "form.yaml"), load_config(root / "synth.yaml"), look
    )


def _date(value: Value) -> date:
    return date.fromisoformat(str(value.normalized))


def printed(field: FieldDef, value: Value, look: CardLook) -> Value:
    """The value as the card prints it: ``07 Mar 1985``, ``123 456 7890``."""
    if not isinstance(value.written, str):
        return value
    text = value.written
    if isinstance(field.spec, DateSpec):
        text = _date(value).strftime("%d %b %Y")
    elif field.name == "nid_number" and sum(look.number_groups) == len(text):
        parts, start = [], 0
        for size in look.number_groups:
            parts.append(text[start : start + size])
            start += size
        text = " ".join(parts)
    return Value(text, value.normalized, value.attributes)


def barcode_text(look: BarcodeLook, values: dict[str, Value], rng: np.random.Generator) -> str:
    birth = _date(values["date_of_birth"])
    length = int(rng.choice(look.filler_lengths))
    return look.content.format(
        name=values["name_en"].normalized,
        number=values["nid_number"].normalized,
        old_number=f"{birth.year}" + "".join(str(d) for d in rng.integers(0, 10, 13)),
        birth_text=birth.strftime("%d %b %Y"),
        birth_compact=birth.strftime("%Y%m%d"),
        filler="".join(_FILLER[i] for i in rng.integers(0, len(_FILLER), length)),
    )


def _is_bengali(text: str) -> bool:
    return any("\u0980" <= c <= "\u09ff" for c in text)


def _text(
    draw: ImageDraw.ImageDraw, region: Rect, text: str, size_pt: float, *, bold: bool
) -> None:
    """Text in ``region``, on as many lines as it needs, made smaller until it fits."""
    left, top, right, bottom = rect_px(region, CARD_DPI)
    key = "hindsiliguri" if _is_bengali(text) else "lato_bold" if bold else "lato"
    while True:
        font = fonts.load(key, pt_to_px(size_pt, CARD_DPI))
        lines, line_height = [""], round(font.size * 1.35)
        for word in text.split():
            joined = f"{lines[-1]} {word}".strip()
            if lines[-1] and font.getlength(joined) > right - left:
                lines.append(word)
            else:
                lines[-1] = joined
        widest = max(font.getlength(line) for line in lines)
        if (widest <= right - left and len(lines) * line_height <= bottom - top) or size_pt < 4:
            break
        size_pt -= 0.25
    middle = (top + bottom) / 2 - (len(lines) - 1) * line_height / 2
    for i, line in enumerate(lines):
        draw.text((left, middle + i * line_height), line, font=font, fill=25, anchor="lm")


def _specimen_background(size: tuple[int, int], paper: int) -> Image.Image:
    """The card's tone with SPECIMEN across all of it, under the print."""
    diagonal = math.ceil(math.hypot(*size))
    layer = Image.new("L", (diagonal, diagonal), paper)
    draw = ImageDraw.Draw(layer)
    font = fonts.load("lato_bold", pt_to_px(15, CARD_DPI))
    step_x = round(font.getlength(MARK) * 1.25)
    for row, y in enumerate(range(0, diagonal, round(font.size * 1.6))):
        for x in range(-(row % 2) * step_x // 2, diagonal, step_x):
            draw.text((x, y), MARK, font=font, fill=paper - MARK_GREY)
    turned = layer.rotate(25, Image.Resampling.BICUBIC, fillcolor=paper)
    left, top = (diagonal - size[0]) // 2, (diagonal - size[1]) // 2
    return turned.crop((left, top, left + size[0], top + size[1]))


def render_side(
    bundle: CardBundle, side: int, values: dict[str, Value], barcode: str
) -> Image.Image:
    page = bundle.form.page(side)
    size = (
        round(mm_to_px(page.size_mm.width, CARD_DPI)),
        round(mm_to_px(page.size_mm.height, CARD_DPI)),
    )
    image = _specimen_background(size, bundle.look.paper)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, size[0], round(mm_to_px(6.5, CARD_DPI))), fill=70)
    draw.text(
        (size[0] / 2, mm_to_px(3.25, CARD_DPI)),
        HEADING,
        font=fonts.load("lato_bold", pt_to_px(7, CARD_DPI)),
        fill=255,
        anchor="mm",
    )
    for label in bundle.look.labels:
        if label.side == side:
            key = "hindsiliguri" if _is_bengali(label.text) else "lato"
            font = fonts.load(key, pt_to_px(label.size_pt, CARD_DPI))
            position = (mm_to_px(label.x, CARD_DPI), mm_to_px(label.y, CARD_DPI))
            draw.text(position, label.text, font=font, fill=60, anchor="lt")
    for field in bundle.form.fields:
        if field.page != side:
            continue
        written = values[field.name].written
        if isinstance(field.spec, PresenceSpec):
            left, top, right, bottom = rect_px(field.region, CARD_DPI)
            draw.rectangle((left, top, right, bottom), outline=90, width=4)
            draw.line((left, top, right, bottom), fill=140, width=4)
            draw.line((left, bottom, right, top), fill=140, width=4)
            middle = ((left + right) / 2, (top + bottom) / 2)
            mark = fonts.load("lato_bold", pt_to_px(8, CARD_DPI))
            draw.text(middle, MARK, font=mark, fill=0, anchor="mm")
        elif isinstance(written, str):
            critical = field.name == "nid_number"
            _text(draw, field.region, written, bundle.look.text_size_pt, bold=critical)
    if bundle.look.barcode.side == side:
        left, top, right, bottom = rect_px(bundle.look.barcode.region, CARD_DPI)
        symbol = zxingcpp.create_barcode(barcode, zxingcpp.BarcodeFormat.PDF417)
        bars = Image.fromarray(np.array(symbol.to_image(scale=4)))
        image.paste(
            bars.resize((right - left, bottom - top), Image.Resampling.LANCZOS), (left, top)
        )
    draw.rectangle((0, 0, size[0] - 1, size[1] - 1), outline=110, width=5)
    return image


def card_values(
    bundle: CardBundle, rng: np.random.Generator
) -> tuple[dict[str, Value], dict[str, Value]]:
    """The values of one invented person: as generated, and as the card prints them."""
    raw = generate_values(bundle.form.fields, bundle.config, rng)
    return raw, {f.name: printed(f, raw[f.name], bundle.look) for f in bundle.form.fields}


def shifted(bundle: CardBundle, rng: np.random.Generator, most_mm: float) -> CardBundle:
    """The same card with its print moved by up to ``most_mm`` and stretched a little downwards.

    The definitions' positions are estimates, and card printers vary, so a reader must not depend on
    exact positions. Labels and values move together; the truth moves with them.
    """
    if not most_mm:
        return bundle
    moves = {side: rng.uniform(-most_mm, most_mm, 2).tolist() for side in (1, 2)}
    stretch = float(rng.uniform(0.96, 1.04))

    def move(side: int, x: float, y: float) -> dict[str, float]:
        dx, dy = moves[side]
        return {"x": max(0.0, x + dx), "y": max(0.0, 8 + (y - 8) * stretch + dy)}

    def region(side: int, r: Rect) -> Rect:
        moved = move(side, r.x, r.y)
        moved["x"] = min(moved["x"], ID1_WIDTH_MM - r.width)
        moved["y"] = min(moved["y"], ID1_HEIGHT_MM - r.height)
        return r.model_copy(update=moved)

    look, code = bundle.look, bundle.look.barcode
    fields = [f.model_copy(update={"region": region(f.page, f.region)}) for f in bundle.form.fields]
    labels = [m.model_copy(update=move(m.side, m.x, m.y)) for m in look.labels]
    return CardBundle(
        bundle.form.model_copy(update={"fields": tuple(fields)}),
        bundle.config,
        look.model_copy(
            update={
                "labels": tuple(labels),
                "barcode": code.model_copy(update={"region": region(code.side, code.region)}),
            }
        ),
    )


def _place(
    page: Image.Image, card: Image.Image, centre_mm: tuple[float, float], scale: float, angle: float
) -> Matrix:
    """Put ``card`` on ``page``; returns the matrix from card millimetres to page pixels."""
    theta = math.radians(angle)
    cos, sin = math.cos(theta), math.sin(theta)
    s = scale * PAGE_DPI / CARD_DPI
    cx, cy = mm_to_px(centre_mm[0], PAGE_DPI), mm_to_px(centre_mm[1], PAGE_DPI)
    w, h = card.size
    matrix = np.array(
        [
            [s * cos, -s * sin, cx - s * (cos * w - sin * h) / 2],
            [s * sin, s * cos, cy - s * (sin * w + cos * h) / 2],
            [0.0, 0.0, 1.0],
        ]
    )
    inverse = tuple(float(v) for v in np.linalg.inv(matrix).ravel()[:6])
    # Smoothed first: the page has fewer pixels than the card.
    smooth = card.filter(ImageFilter.GaussianBlur(0.5 / s / 2))
    options: dict[str, Any] = {"resample": Image.Resampling.BICUBIC}
    turned = smooth.transform(page.size, Image.Transform.AFFINE, inverse, **options)
    mask = Image.new("L", card.size, 255).transform(
        page.size, Image.Transform.AFFINE, inverse, **options
    )
    page.paste(turned, (0, 0), mask)
    placed: Matrix = matrix @ scale_matrix(CARD_DPI)
    return placed


def _photocopy(page: Image.Image, rng: np.random.Generator) -> Image.Image:
    """A copier's look: soft, then high contrast, with light greys washed out."""
    soft = page.filter(ImageFilter.GaussianBlur(float(rng.uniform(0.6, 1.5))))
    low, high = float(rng.uniform(30, 70)), float(rng.uniform(190, 235))
    return soft.point(lambda v: round(min(255.0, max(0.0, (v - low) * 255 / (high - low)))))


type Copy = Literal["scan", "photocopy"]


def generate_card(
    bundle: CardBundle, index: int, seed: int, profile: ScanProfile, copy: Copy
) -> GeneratedItem:
    """One card on one page, front above back: two pages of the result with one image."""
    rng = np.random.default_rng(np.random.SeedSequence([seed, index]))
    raw, values = card_values(bundle, rng)
    code = barcode_text(bundle.look.barcode, raw, rng)
    width, height = (round(mm_to_px(mm, PAGE_DPI)) for mm in A4_MM)
    page = Image.new("L", (width, height), 255)
    scale = float(rng.uniform(1.0, 1.4)) if copy == "photocopy" else 1.0
    sides: list[tuple[int, Matrix, float]] = []
    for side in (1, 2):
        angle = float(rng.normal(0, 3)) + (180.0 if rng.random() < 0.1 else 0.0)
        centre = (
            105 + float(rng.uniform(-20, 20)),
            80 + 125 * (side - 1) + float(rng.uniform(-15, 15)),
        )
        card = render_side(bundle, side, values, code)
        sides.append((side, _place(page, card, centre, scale, angle), angle))
    if copy == "photocopy":
        page = _photocopy(page, rng)
    scanned = scan(page, PAGE_DPI, profile, rng)
    pages = [
        GeneratedPage(
            scanned.image,
            "form_page",
            side,
            scanned.dpi,
            scanned.matrix @ placed,
            scanned.skew_degrees,
            scanned.blur,
            scanned.encoded,
            scanned.suffix,
        )
        for side, placed, _ in sides
    ]
    meta = {
        "copy": copy,
        "enlargement": scale,
        "angles_deg": [angle for _, _, angle in sides],
        "barcode_characters": len(code),
        "scan": scanned.params,
    }
    return GeneratedItem(f"c{index:06d}", make_writer(index, seed), values, pages, meta)


def generate_cards(
    bundle: CardBundle,
    *,
    count: int,
    seed: int,
    out: Path,
    command: str,
    profile: ScanProfile = PROFILES["typical"],
    copy: Copy = "scan",
    shift_mm: float = 0.0,
) -> DatasetManifest:
    """Write ``count`` card pages, truth and a manifest, laid out as ``synthgen generate`` does."""
    splits = assign_splits(count)
    items = []
    for index in range(count):
        layout_rng = np.random.default_rng(np.random.SeedSequence([seed, index, 1]))
        card = shifted(bundle, layout_rng, shift_mm)
        form = FormBundle(Path(), card.form, Layout(pages=()))
        item = generate_card(card, index, seed, profile, copy)
        base = f"items/{item.item_id}"
        (out / base).mkdir(parents=True, exist_ok=True)

        def write(name: str, data: bytes, base: str = base) -> FileRef:
            (out / base / name).write_bytes(data)
            return FileRef(path=f"{base}/{name}", sha256=sha256(data))

        image = write(f"page-1{item.pages[0].suffix}", item.pages[0].encoded)
        truth = build_truth(form, item, index, seed, [(image.path, image.sha256)] * 2)
        # Both sides come from the first and only page of the upload.
        same_page = tuple(p.model_copy(update={"source_index": 0}) for p in truth.pages)
        truth = truth.model_copy(update={"pages": same_page})
        truth_ref = write("truth.json", truth.model_dump_json(indent=2).encode())
        write("meta.json", json.dumps(item.meta, indent=2, sort_keys=True).encode())
        items.append(
            DatasetItem(
                item_id=item.item_id,
                split=Split(splits[index]),
                group_key=item.item_id,
                form_id=bundle.form.form_id,
                form_version=bundle.form.version,
                pages=(image,),
                ground_truth=truth_ref,
            )
        )
    manifest = DatasetManifest(
        schema_version=SCHEMA_VERSION,
        dataset_id="synthetic_cards",
        version="0.1.0",
        provenance=DatasetProvenance.SYNTHETIC,
        description=f"Synthetic {bundle.form.key}: {count} cards, {copy}",
        created_at=EPOCH,
        generator=command,
        items=tuple(items),
    )
    (out / "manifest.json").write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    return manifest
