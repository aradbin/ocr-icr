"""How well identity cards are read (docs/plans/nid-cards.md, step 6). Only counts leave here.

Every card is read as it would be behind a form that asks for its values, by the product's own code:
once with the barcode and once by its print alone, as if the back had not been copied. For each
field the result is one of

- **right** or **wrong**: a value was offered. Wrong ones matter most: a person may let them pass.
- **withheld**: the card's details don't agree with each other, so nothing was offered.
- **not read**: no value, and the person is told so.

Works on any dataset in the manifest format, so the same command runs on real cards inside the
controlled environment. The report names datasets, card types, fields and resolutions, and never a
value or an item.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
from PIL import Image

from evalharness.stats import clopper_pearson
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import FieldType, FormDefinition, Script
from ocricr.core.schemas.result import DocumentResult
from ocricr.pipeline.attached_cards import (
    CardPage,
    CardReading,
    CardState,
    read_attached_cards,
    same_value,
)
from ocricr.pipeline.quality import normalize as normalize_page
from ocricr.recognition.api import LineReader
from ocricr.validation.api import KeyingError, normalize, prepare

WAYS = ("print and barcode", "print only")
OUTCOMES = ("right", "wrong", "withheld", "not read")
TEXT = {FieldType.TEXT_LINE, FieldType.DATE, FieldType.CHAR_BOXES}


@dataclass(frozen=True, slots=True)
class Row:
    dataset: str
    way: str
    card: str
    field: str
    dpi: int


def as_form(card: FormDefinition) -> FormDefinition:
    """A form for one person that asks for everything the card states in Latin letters."""
    fields = tuple(
        f.model_copy(update={"card_fields": (f.name,), "group": "holder"})
        if f.type in TEXT and f.script is Script.LATIN
        else f
        for f in card.fields
    )
    return card.model_copy(update={"fields": fields})


def outcome(form: FormDefinition, reading: CardReading, truth: str) -> str:
    if reading.state is CardState.CONFLICT:
        return "withheld"
    if not reading.values:
        return "not read"
    field = form.field(reading.field_name)
    try:
        said = normalize(field, prepare(field, reading.values[0]).base)
    except KeyingError:
        return "wrong"
    return "right" if isinstance(said, str) and same_value(said, truth) else "wrong"


def measure(
    manifests: Iterable[Path],
    cards: Sequence[FormDefinition],
    reader: LineReader,
    today: date,
    part: tuple[int, int] = (1, 1),
) -> Counter[tuple[Row, str]]:
    """``part`` (k, n) takes every n-th card, starting with the k-th, to spread the work."""
    counts: Counter[tuple[Row, str]] = Counter()
    known = {c.form_id: as_form(c) for c in cards}
    definitions = {
        WAYS[0]: list(cards),
        WAYS[1]: [c.model_copy(update={"barcodes": ()}) for c in cards],
    }
    for path in manifests:
        manifest = DatasetManifest.model_validate_json(path.read_text(encoding="utf-8"))
        for item in manifest.items[part[0] - 1 :: part[1]]:
            form = known[item.form_id]
            truth = DocumentResult.model_validate_json(
                (path.parent / item.ground_truth.path).read_text(encoding="utf-8")
            )
            quality = truth.pages[0].quality
            dpi = (quality.dpi_x if quality else None) or 300.0
            pages = []
            for ref in item.pages:
                with Image.open(path.parent / ref.path) as image:
                    gray = np.asarray(image.convert("L"), dtype=np.uint8)
                pages.append(CardPage(normalize_page(gray, dpi), dpi))
            values = {
                f.name: f.final.normalized
                for f in truth.fields
                if f.final is not None and isinstance(f.final.normalized, str)
            }
            for way, known_cards in definitions.items():
                for reading in read_attached_cards(pages, form, known_cards, reader, {}, today):
                    if reading.field_name not in values:
                        continue
                    row = Row(path.parent.name, way, item.form_id, reading.field_name, round(dpi))
                    result = outcome(form, reading, values[reading.field_name])
                    counts[row, result] += 1
    return counts


def to_lines(counts: Counter[tuple[Row, str]]) -> str:
    """Counts as CSV, to add up parts and to take out of a controlled environment."""
    lines = ["dataset,way,card,field,dpi,outcome,count"]
    for (r, result), n in sorted(counts.items(), key=lambda c: (str(c[0][0]), c[0][1])):
        lines.append(f"{r.dataset},{r.way},{r.card},{r.field},{r.dpi},{result},{n}")
    return "\n".join(lines) + "\n"


def from_lines(text: str) -> Counter[tuple[Row, str]]:
    counts: Counter[tuple[Row, str]] = Counter()
    for line in text.splitlines()[1:]:
        dataset, way, card, field, dpi, result, n = line.split(",")
        if result not in OUTCOMES:
            raise ValueError("unknown outcome")
        counts[Row(dataset, way, card, field, int(dpi)), result] += int(n)
    return counts


def render_cards(counts: Counter[tuple[Row, str]]) -> str:
    """The report as Markdown."""
    lines = ["# Reading identity cards", ""]
    groups = (
        ("Field", lambda r: r.field),
        ("Dataset", lambda r: r.dataset),
        ("Card type", lambda r: r.card),
        ("Resolution", lambda r: f"{r.dpi} DPI"),
    )
    for way in WAYS:
        lines += [f"## {way.capitalize()}", ""]
        for title, key in groups:
            table: dict[str, Counter[str]] = {}
            for (row, result), n in counts.items():
                if row.way == way:
                    table.setdefault(key(row), Counter())[result] += n
            lines += [
                f"| {title} | Values | Right | Wrong | Withheld | Not read "
                "| Share right (95% interval) |",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
            for name, c in sorted(table.items()):
                low, high = clopper_pearson(c["right"], c.total())
                cells = " | ".join(str(c[o]) for o in OUTCOMES)
                lines.append(
                    f"| {name} | {c.total()} | {cells} "
                    f"| {c['right'] / c.total():.1%} ({low:.1%} to {high:.1%}) |"
                )
            lines.append("")
    lines += [
        "Wrong: a value was offered and it is not the card's. Withheld: the card's details "
        "disagree. Not read: nothing offered. In every case a person decides.",
        "",
    ]
    return "\n".join(lines)
