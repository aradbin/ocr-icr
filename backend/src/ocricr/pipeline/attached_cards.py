"""Identity cards copied behind a form, matched to its fields (docs/plans/nid-cards.md, step 5).

1. **Read** every card on the document's attachment pages: the print on the front, the barcode on
   the back.
2. **Holders.** Sides with the same number, or the same name and date of birth, are one card. A
   date alone proves nothing: 1 January is many people's recorded birthday.
3. **Whose card?** A form may ask for several people, such as an applicant and a nominee. Fields of
   one ``group`` are one person. With one person and one card there is nothing to decide; otherwise
   the handwriting on the form decides, and if it doesn't clearly, nobody's card is guessed.
4. **Per field:** print and barcode must agree, and the value must follow the card's own rules.

The result is a proposal for the person who keys the field, or a reason why there is none. Nothing
here is final, and card values never reach a log (``repr`` hides them).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Final

import numpy as np
from PIL import Image

from ocricr.core.schemas.common import PageSize, Rect
from ocricr.core.schemas.formdef import FieldDef, FormDefinition
from ocricr.pipeline.card_barcode import read_barcode
from ocricr.pipeline.card_text import CARD_DPI, FRONT, CardFront, read_front
from ocricr.pipeline.cards import find_cards
from ocricr.pipeline.cropping import warp
from ocricr.pipeline.quality import Gray
from ocricr.pipeline.registration import Matrix
from ocricr.recognition.api import LineReader
from ocricr.validation.api import (
    Context,
    KeyingError,
    cross_field_warnings,
    nid_forms,
    normalize,
    prepare,
    warnings,
)

STRIP_MARGIN_MM: Final = 2.5
"""Shown around a field of the card: its print may sit a little off."""
MIN_LIKENESS: Final = 0.6
"""How alike a card and the handwriting must be to belong together (unrelated ones: about 0.2)."""
MIN_LEAD: Final = 0.2
NUMBER, NAME, BIRTH = "nid_number", "name_en", "date_of_birth"
"""What every card definition calls these fields."""


class CardState(StrEnum):
    READ = "read"
    CONFLICT = "conflict"
    """Print and barcode disagree, or the number doesn't fit the date of birth."""
    UNREADABLE = "unreadable"
    """This person's card is there, but not this value."""
    UNMATCHED = "unmatched"
    """There are cards, but it isn't clear whose."""
    NOT_FOUND = "not_found"
    """The form has attachments, but no card on them could be read."""


class CardSource(StrEnum):
    PRINT = "print"
    BARCODE = "barcode"
    BOTH = "both"


@dataclass(frozen=True, slots=True)
class CardPage:
    image: Gray = field(repr=False)
    """The normalized page."""
    dpi: float


@dataclass(frozen=True, slots=True)
class CardReading:
    field_name: str
    """The form's field."""
    state: CardState
    source: CardSource | None = None
    values: tuple[str, ...] = field(default=(), repr=False)
    """Every way the card states the value, as a person would key it; the first one is offered.
    Empty unless ``state`` is ``read``."""
    confidence: float | None = None
    card: FormDefinition | None = None
    page: int | None = None
    """Index of the page the strip is from."""
    strip: Gray | None = field(default=None, repr=False)
    """The part of the card with this value, for the person who checks it; never its photo."""
    region: tuple[float, ...] = ()
    """The strip's homography (strip pixels to page pixels), row by row."""


@dataclass(frozen=True, slots=True)
class _Value:
    text: str = field(repr=False)
    normalized: str = field(repr=False)
    source: CardSource
    confidence: float


@dataclass(slots=True)
class _Holder:
    definition: FormDefinition
    values: dict[str, list[_Value]] = field(repr=False)
    front: tuple[int, CardFront] | None = field(default=None, repr=False)


def _loose(text: str) -> str:
    """Case, spaces and punctuation don't make two values different."""
    return "".join(c for c in text.casefold() if c.isalnum())


def same_value(a: str, b: str) -> bool:
    return _loose(a) == _loose(b)


def likeness(a: str, b: str) -> float:
    """1 minus the share of characters to change (Levenshtein)."""
    a, b = _loose(a), _loose(b)
    if not a or not b:
        return 0.0
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        diagonal, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            diagonal, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, diagonal + (x != y))
    return 1 - row[-1] / max(len(a), len(b))


def _checked(
    definition: FormDefinition, name: str, text: str, today: Context
) -> tuple[str, str] | None:
    """(as keyed, normalized), or None if the value breaks the card's own rules."""
    known = next((f for f in definition.fields if f.name == name), None)
    if known is None:  # only in the barcode, e.g. the old number; ``parse`` was strict
        return text, text
    try:
        normalized = normalize(known, prepare(known, text).base)
    except KeyingError:
        return None
    if not isinstance(normalized, str) or not normalized or warnings(known, normalized, today):
        return None
    return text, normalized


def _sides(
    pages: Sequence[CardPage],
    definitions: Sequence[FormDefinition],
    reader: LineReader | None,
    today: Context,
) -> list[_Holder]:
    sides = []
    for index, page in enumerate(pages):
        for card in find_cards(page.image, page.dpi):
            if not card.accepted:
                continue
            values: dict[str, list[_Value]] = defaultdict(list)
            barcode = read_barcode(page.image, card, definitions, today)
            if barcode is not None:
                for name, text in barcode.values.items():
                    if checked := _checked(barcode.definition, name, text, today):
                        values[name].append(_Value(*checked, CardSource.BARCODE, 1.0))
                sides.append(_Holder(barcode.definition, values))
                continue
            if reader is None:
                continue
            front = read_front(page.image, card, definitions, reader, today.today)
            if front is None:
                continue
            for name, value in front.values.items():
                if value.value is None:
                    continue
                if checked := _checked(front.definition, name, value.value, today):
                    values[name].append(_Value(*checked, CardSource.PRINT, value.confidence))
            sides.append(_Holder(front.definition, values, (index, front)))
    return sides


def _same_holder(a: _Holder, b: _Holder) -> bool:
    def same(name: str) -> bool:
        return bool({_loose(w) for w in _ways(a, name)} & {_loose(w) for w in _ways(b, name)})

    return a.definition.key == b.definition.key and (same(NUMBER) or (same(NAME) and same(BIRTH)))


def _holders(sides: Sequence[_Holder]) -> list[_Holder]:
    holders: list[_Holder] = []
    for side in sides:
        known = next((h for h in holders if _same_holder(h, side)), None)
        if known is None:
            holders.append(side)
            continue
        for name, values in side.values.items():
            known.values.setdefault(name, []).extend(values)
        known.front = known.front or side.front
    return holders


def _ways(holder: _Holder, name: str) -> tuple[str, ...]:
    """Every way the card's value ``name`` may be written, the card's own way first."""
    texts: list[str] = []
    born = next((v.normalized for v in holder.values.get(BIRTH, ())), None)
    for value in holder.values.get(name, ()):
        ways = nid_forms(value.text, born) if value.text.isdigit() else (value.text,)
        texts += [w for w in ways if w not in texts]
    return tuple(texts)


def _score(holder: _Holder, fields: Sequence[FieldDef], written: Mapping[str, str]) -> float:
    """How well the handwriting in ``fields`` fits this card, 0 to 1."""
    scores = []
    for f in fields:
        ways = [w for name in f.card_fields for w in _ways(holder, name)]
        if ways and written.get(f.name):
            scores.append(max(likeness(w, written[f.name]) for w in ways))
    return sum(scores) / len(scores) if scores else 0.0


def _assign(
    holders: Sequence[_Holder],
    people: Mapping[str, Sequence[FieldDef]],
    written: Mapping[str, str],
) -> dict[str, _Holder]:
    """Whose card is whose, where that is clear."""
    if len(holders) == 1 and len(people) == 1:
        return dict.fromkeys(people, holders[0])
    scores = {(p, i): _score(h, people[p], written) for p in people for i, h in enumerate(holders)}
    assigned = {}
    for (person, index), score in scores.items():
        rivals = [s for (p, i), s in scores.items() if (p == person) != (i == index)]
        if score >= MIN_LIKENESS and score - max(rivals, default=0.0) >= MIN_LEAD:
            assigned[person] = holders[index]
    return assigned


def _strip(
    pages: Sequence[CardPage], holder: _Holder, name: str
) -> tuple[int, Gray, tuple[float, ...]] | None:
    """The part of the card's front that states ``name``."""
    if holder.front is None:
        return None
    known = next((f for f in holder.definition.fields if f.name == name), None)
    if known is None or known.page != FRONT:
        return None
    index, front = holder.front
    place = _around(known.region, holder.definition.page(FRONT).size_mm)
    scale = CARD_DPI / 25.4
    size = (round(place.width * scale), round(place.height * scale))
    to_card = np.array([[1 / scale, 0, place.x], [0, 1 / scale, place.y], [0, 0, 1.0]])
    homography: Matrix = front.homography @ to_card
    image = warp(Image.fromarray(pages[index].image), homography, size)
    return index, np.asarray(image, dtype=np.uint8), tuple(float(v) for v in homography.ravel())


def _around(region: Rect, size: PageSize) -> Rect:
    left, top = max(0.0, region.x - STRIP_MARGIN_MM), max(0.0, region.y - STRIP_MARGIN_MM)
    right = min(size.width, region.x + region.width + STRIP_MARGIN_MM)
    bottom = min(size.height, region.y + region.height + STRIP_MARGIN_MM)
    return Rect(x=left, y=top, width=right - left, height=bottom - top)


def _conflicts(holder: _Holder, today: Context) -> set[str]:
    """The card fields whose values can't all be right."""
    born = next((v.normalized for v in holder.values.get(BIRTH, ())), None)
    conflicts = set()
    for name, values in holder.values.items():
        first = nid_forms(values[0].normalized, born)
        if any(not any(same_value(v.normalized, w) for w in first) for v in values[1:]):
            conflicts.add(name)
    normalized = {name: values[0].normalized for name, values in holder.values.items() if values}
    failed = cross_field_warnings(holder.definition, normalized, today)
    for rule in holder.definition.cross_field_rules:
        if rule.id in failed:
            conflicts |= set(rule.fields)
    return conflicts


def _reading(
    pages: Sequence[CardPage], holder: _Holder, conflicts: set[str], form_field: FieldDef
) -> CardReading:
    read = [name for name in form_field.card_fields if holder.values.get(name)]
    name = read[0] if read else form_field.card_fields[0]
    strip = _strip(pages, holder, name)
    page, image, region = (None, None, ()) if strip is None else strip
    shown = {"card": holder.definition, "page": page, "strip": image, "region": region}
    if not read:
        return CardReading(form_field.name, CardState.UNREADABLE, **shown)  # type: ignore[arg-type]
    if conflicts & set(read):
        return CardReading(form_field.name, CardState.CONFLICT, **shown)  # type: ignore[arg-type]
    values = holder.values[name]
    sources = {v.source for v in values}
    ways: list[str] = []
    for other in read:
        ways += [w for w in _ways(holder, other) if w not in ways]
    return CardReading(
        form_field.name,
        CardState.READ,
        source=sources.pop() if len(sources) == 1 else CardSource.BOTH,
        values=tuple(ways),
        confidence=max(v.confidence for v in values),
        **shown,  # type: ignore[arg-type]
    )


def read_attached_cards(
    pages: Sequence[CardPage],
    form: FormDefinition,
    definitions: Sequence[FormDefinition],
    reader: LineReader | None,
    written: Mapping[str, str],
    today: date,
) -> list[CardReading]:
    """One result for every form field that a card may state; none without attachments.

    ``written`` is what the machine read of the handwriting, by field. It is only used to tell
    whose card is whose."""
    linked = [f for f in form.fields if f.card_fields]
    if not linked or not pages or not definitions:
        return []
    context = Context(today)
    holders = _holders(_sides(pages, definitions, reader, context))
    people: dict[str, list[FieldDef]] = defaultdict(list)
    for f in linked:
        people[f.group or f.name].append(f)
    assigned = _assign(holders, people, written)
    without = CardState.NOT_FOUND
    if len(assigned) < len(holders):
        without = CardState.UNMATCHED
    readings = []
    for person, fields in people.items():
        holder = assigned.get(person)
        if holder is None:
            readings += [CardReading(f.name, without) for f in fields]
            continue
        conflicts = _conflicts(holder, context)
        readings += [_reading(pages, holder, conflicts, f) for f in fields]
    return readings
