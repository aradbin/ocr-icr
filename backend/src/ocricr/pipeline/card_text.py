"""Read the printed English fields on the front of a card (docs/plans/nid-cards.md, step 3).

Cards differ by a millimetre or two from their definition, so nothing is read at a fixed place:

1. **Lines.** The straightened card is split into print lines, at a strict and a lenient darkness:
   faint labels need the lenient one, patterned card paper the strict one.
2. **Labels.** Every line is read, and the lines that say what the definition's ``printed_text``
   anchors say (``Date of Birth``) are its labels. They show which card it is, that this is the
   front, and which way up it lies.
3. **Fields.** Each field is looked for where the definition puts it relative to the nearest label,
   and read again with only the characters it may hold.

Fewer than two labels, or two definitions that fit equally well: nothing is read, and a person takes
over. Values are proposals. A person confirms every one.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final

import numpy as np
from PIL import Image

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    Charset,
    DateSpec,
    FieldDef,
    FormDefinition,
    PageDef,
    Script,
    TextLineSpec,
)
from ocricr.pipeline.cards import FoundCard, blobs, count_around
from ocricr.pipeline.cropping import warp
from ocricr.pipeline.quality import Gray
from ocricr.pipeline.registration import Matrix
from ocricr.recognition.api import LineReader
from ocricr.validation.api import (
    Context,
    KeyingError,
    keying_rules,
    normalize,
    prepare,
    warnings,
)

CARD_DPI: Final = 300
FRONT: Final = 1
PRINT_LEVELS: Final = (130, 175)
"""Darkness of print on a normalized page, strict first."""
JOIN_MM: Final = 1.6
"""Words closer than this are one line."""
LINE_HEIGHT_MM: Final = (1.0, 6.0)
MIN_LINE_WIDTH_MM: Final = 1.5
LABEL_REACH_MM: Final = (6.0, 5.0)
"""How far (across, down) a label may be from its place in the definition."""
MIN_LABEL_LIKENESS: Final = 0.65
MIN_LABELS: Final = 2
MIN_LEAD: Final = 0.1
"""How much better, in labels, the best definition must fit than the next one."""
FIELD_REACH_MM: Final = 2.2
_ASCII: Final = "".join(chr(c) for c in range(32, 127))
_LETTERS: Final = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_DIGITS: Final = "0123456789"
_MONTHS: Final = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
_PRINTED_DATE: Final = re.compile(r"(\d{1,2}) ?([A-Za-z]{3}) ?(\d{4})")

type Box = tuple[int, int, int, int]
"""Left, top, right, bottom in pixels of the straightened card."""


@dataclass(frozen=True, slots=True)
class CardValue:
    value: str | None = field(repr=False)
    """As a person would key it (dates ``ddmmyyyy``). None: nothing usable was read."""
    confidence: float
    """Not calibrated."""


@dataclass(frozen=True, slots=True)
class CardFront:
    definition: FormDefinition
    homography: Matrix
    """Card millimetres → scan pixels, the right way up."""
    labels: int
    """How many of the definition's labels were found."""
    values: dict[str, CardValue]


@dataclass(frozen=True, slots=True)
class _Line:
    box: Box
    text: str


@dataclass(frozen=True, slots=True)
class _Label:
    place: Rect
    dx: float
    dy: float
    """Where the label is, relative to its place in the definition (mm)."""


@dataclass(frozen=True, slots=True)
class _Match:
    score: float
    definition: FormDefinition
    labels: tuple[_Label, ...]
    lines: tuple[_Line, ...]
    image: Gray = field(repr=False)
    homography: Matrix = field(repr=False)


def _px(mm: float) -> float:
    return mm * CARD_DPI / 25.4


def _mm(px: float) -> float:
    return px * 25.4 / CARD_DPI


def straighten(page: Gray, card_to_page: Matrix, page_def: PageDef, dpi: float = CARD_DPI) -> Gray:
    size = (round(page_def.size_mm.width * dpi / 25.4), round(page_def.size_mm.height * dpi / 25.4))
    scale = np.diag([25.4 / dpi, 25.4 / dpi, 1.0])
    return np.asarray(warp(Image.fromarray(page), card_to_page @ scale, size), dtype=np.uint8)


def half_turn(card_to_page: Matrix, page_def: PageDef) -> Matrix:
    width, height = page_def.size_mm.width, page_def.size_mm.height
    turned: Matrix = card_to_page @ np.array([[-1.0, 0, width], [0, -1.0, height], [0, 0, 1.0]])
    return turned


def print_lines(image: Gray, level: int) -> list[Box]:
    """Boxes around the lines of print on a straightened card."""
    dark = image < level
    near = count_around(dark, round(_px(0.17))) > 0
    reach = round(_px(JOIN_MM / 2))
    total = np.pad(near.astype(np.int32), ((0, 0), (reach + 1, reach))).cumsum(axis=1)
    joined = total[:, 2 * reach + 1 :] - total[:, : -2 * reach - 1] > 0
    found = []
    for blob in blobs(joined):
        marks = blob[dark[blob[:, 1], blob[:, 0]]]
        if len(marks) < 30:
            continue
        (left, top), (right, bottom) = marks.min(axis=0).tolist(), (marks.max(axis=0) + 1).tolist()
        if (
            LINE_HEIGHT_MM[0] <= _mm(bottom - top) <= LINE_HEIGHT_MM[1]
            and _mm(right - left) >= MIN_LINE_WIDTH_MM
        ):
            found.append((left, top, right, bottom))
    return found


def _read(image: Gray, box: Box, reader: LineReader, allowed: str) -> tuple[str, float]:
    left, top, right, bottom = box
    pad = 4
    line = image[max(0, top - pad) : bottom + pad, max(0, left - pad) : right + pad]
    text, confidence = reader.read(line, allowed, uppercase=False).text()
    return text.strip(), confidence


def _likeness(text: str, label: str) -> float:
    a, b = (re.sub(r"[^a-z]", "", t.lower()) for t in (text[: len(label) + 1], label))
    return difflib.SequenceMatcher(None, a, b).ratio()


def _labels(page_def: PageDef, lines: Sequence[_Line]) -> tuple[float, tuple[_Label, ...]]:
    """The definition's labels among ``lines``, and how well they fit (at most 1 per label)."""
    score, labels = 0.0, []
    for anchor in page_def.anchors:
        if anchor.text is None:
            continue
        place = anchor.region
        best: tuple[float, _Label] | None = None
        for line in lines:
            dx, dy = _mm(line.box[0]) - place.x, _mm(line.box[1]) - place.y
            likeness = _likeness(line.text, anchor.text)
            if (
                abs(dx) > LABEL_REACH_MM[0]
                or abs(dy) > LABEL_REACH_MM[1]
                or likeness < MIN_LABEL_LIKENESS
            ):
                continue
            fit = likeness - 0.03 * (abs(dx) + abs(dy))
            if best is None or fit > best[0]:
                best = (fit, _Label(place, dx, dy))
        if best is not None:
            score += best[0]
            labels.append(best[1])
    return score, tuple(labels)


def _field_boxes(match: _Match, f: FieldDef) -> list[Box]:
    """The print of a field: the line nearest to its place, seen from the nearest label. Two boxes
    if faint print makes the line longer."""
    middle = f.region.y + f.region.height / 2

    def distance(label: _Label) -> float:
        across = abs(label.place.x - f.region.x)
        return abs(label.place.y + label.place.height / 2 - middle) + 0.05 * across

    label = min(match.labels, key=distance)
    left, right = f.region.x + label.dx - 0.5, f.region.right + label.dx
    middle += label.dy

    def off(box: Box) -> float:
        return abs(_mm(box[1] + box[3]) / 2 - middle)

    near = [
        line.box
        for line in match.lines
        if _mm(line.box[2]) > left + 1
        and _mm(line.box[0]) < right
        and off(line.box) < FIELD_REACH_MM
    ]
    if not near:
        return []
    # A line can be found in pieces, or together with its label: cut to the field's width.
    closest = min(near, key=off)
    top, bottom = max(0, closest[1] - 3), closest[3] + 3
    x0, x1 = max(0, round(_px(left))), round(_px(right))
    boxes: list[Box] = []
    for level in PRINT_LEVELS:
        columns = np.flatnonzero((match.image[top:bottom, x0:x1] < level).sum(axis=0) > 1)
        if columns.size:
            box = (x0 + int(columns[0]), top, x0 + int(columns[-1]) + 1, bottom)
            boxes += [box] if box not in boxes else []
    return boxes


def _printed_date(text: str) -> str | None:
    """``07 Mar 1985`` as ``07031985``."""
    match = _PRINTED_DATE.fullmatch(text)
    if match is None or match[2].lower() not in _MONTHS:
        return None
    return f"{int(match[1]):02d}{_MONTHS.index(match[2].lower()) + 1:02d}{match[3]}"


def _value(match: _Match, f: FieldDef, reader: LineReader) -> CardValue:
    """The surest usable reading of the field."""
    readings = [_read_field(match.image, box, f, reader) for box in _field_boxes(match, f)]
    usable = [r for r in readings if r.value is not None]
    return max(usable, key=lambda r: r.confidence, default=CardValue(None, 0.0))


def _read_field(image: Gray, box: Box, f: FieldDef, reader: LineReader) -> CardValue:
    if isinstance(f.spec, DateSpec):
        text, confidence = _read(image, box, reader, _DIGITS + _LETTERS + " ")
        value = _printed_date(text)
    else:
        pattern = keying_rules(f).pattern or ".*"
        allowed = "".join(c for c in _ASCII if c == " " or re.fullmatch(pattern, c))
        text, confidence = _read(image, box, reader, allowed)
        value = text.replace(" ", "") if f.charset is Charset.DIGITS else text
    try:
        written = prepare(f, value).written if value else None
    except KeyingError:
        written = None  # e.g. 31 February: a person reads it
    return CardValue(written if isinstance(written, str) else None, round(confidence, 4))


def _readable(f: FieldDef) -> bool:
    return (
        f.page == FRONT and f.script is Script.LATIN and isinstance(f.spec, TextLineSpec | DateSpec)
    )


def _matches(
    page: Gray, card: FoundCard, definitions: Sequence[FormDefinition], reader: LineReader
) -> list[_Match]:
    """Every definition whose labels are on the card, for both ways up and both darknesses. Stops
    once a definition has all its labels."""
    matches: list[_Match] = []
    page_def = definitions[0].page(FRONT)
    for level in PRINT_LEVELS:
        for homography in (card.homography, half_turn(card.homography, page_def)):
            image = straighten(page, homography, page_def)
            lines = tuple(
                _Line(box, _read(image, box, reader, _ASCII)[0])
                for box in print_lines(image, level)
            )
            complete = False
            for definition in definitions:
                front = definition.page(FRONT)
                score, labels = _labels(front, lines)
                if len(labels) >= MIN_LABELS:
                    matches.append(_Match(score, definition, labels, lines, image, homography))
                    complete |= len(labels) == sum(a.text is not None for a in front.anchors)
            if complete:
                return matches
    return matches


def read_front(
    page: Gray,
    card: FoundCard,
    definitions: Sequence[FormDefinition],
    reader: LineReader,
    today: date,
) -> CardFront | None:
    """Which card this is and what its front says. None: a back, another card, or unreadable.

    ``definitions`` are cards of one size, the size ``card`` was found with."""
    matches = _matches(page, card, definitions, reader)
    best: dict[str, _Match] = {}
    for match in matches:
        key = match.definition.key
        if key not in best or match.score > best[key].score:
            best[key] = match
    if not best:
        return None
    ranked = sorted(best.values(), key=lambda m: -m.score)
    fronts = [_front(m, reader) for m in ranked if ranked[0].score - m.score < MIN_LEAD]
    if len(fronts) > 1:
        # Labels alone don't decide: the card whose own rules its values pass.
        fronts = [front for front in fronts if _passes(front, today)]
    return fronts[0] if len(fronts) == 1 else None


def _front(match: _Match, reader: LineReader) -> CardFront:
    values = {f.name: _value(match, f, reader) for f in match.definition.fields if _readable(f)}
    return CardFront(match.definition, match.homography, len(match.labels), values)


def _passes(front: CardFront, today: date) -> bool:
    for name, read in front.values.items():
        f = front.definition.field(name)
        if read.value is None:
            return False
        if warnings(f, normalize(f, prepare(f, read.value).base), Context(today)):
            return False
    return True
